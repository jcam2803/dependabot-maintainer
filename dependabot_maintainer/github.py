"""GitHub access through the ``gh`` CLI (repos, trees, configs, pull requests)."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence
from urllib.parse import quote

from .config import CONFIG_PATHS

GH_TIMEOUT = 180
CLONE_TIMEOUT = 900
BOT_NAME = "dependabot-maintainer"
BOT_EMAIL = "dependabot-maintainer@users.noreply.github.com"


class GhError(RuntimeError):
    """Raised when a gh/git command fails."""


@dataclass
class RepoInfo:
    name_with_owner: str
    default_branch: str = ""
    archived: bool = False
    fork: bool = False
    private: bool = False
    empty: bool = False

    @property
    def owner(self) -> str:
        return self.name_with_owner.split("/", 1)[0]

    @property
    def name(self) -> str:
        return self.name_with_owner.split("/", 1)[1]


@dataclass
class RepoScan:
    repo: RepoInfo
    paths: list[str] = field(default_factory=list)
    configs: dict[str, str] = field(default_factory=dict)
    tree_truncated: bool = False
    error: str | None = None


@dataclass
class PrResult:
    url: str
    created: bool
    branch: str
    number: int | None = None


def _run(args: Sequence[str], *, timeout: int = GH_TIMEOUT, check: bool = True) -> subprocess.CompletedProcess:
    argv = ["gh", *args]
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise GhError("`gh` CLI not found on PATH. Install it from https://cli.github.com and run `gh auth login`.") from exc
    except subprocess.TimeoutExpired as exc:
        raise GhError(f"`gh {' '.join(args[:3])}` timed out after {timeout}s") from exc
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise GhError(f"`gh {' '.join(args[:3])}` failed: {detail}", )
    return proc


def _git(args: Sequence[str], cwd: Path, *, timeout: int = GH_TIMEOUT, check: bool = True) -> subprocess.CompletedProcess:
    # Use gh's credential helper explicitly so pushes work even when the user
    # has not run `gh auth setup-git` (it is a no-op when already configured).
    argv = [
        "git",
        "-C",
        str(cwd),
        "-c",
        "credential.helper=",
        "-c",
        "credential.helper=!gh auth git-credential",
        *args,
    ]
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise GhError("`git` not found on PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise GhError(f"`git {' '.join(args[:2])}` timed out after {timeout}s") from exc
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        hint = ""
        if "Authentication failed" in detail or "could not read Username" in detail or "Permission denied" in detail:
            hint = " (run `gh auth setup-git` so git can use your gh credentials)"
        raise GhError(f"`git {' '.join(args[:2])}` failed: {detail}{hint}")
    return proc


def gh_json(args: Sequence[str]) -> object:
    proc = _run(args)
    text = proc.stdout.strip()
    return json.loads(text) if text else None


def ensure_auth() -> list[str]:
    """Return the authenticated logins, raising GhError when none are usable."""
    proc = _run(["auth", "status"], check=False)
    output = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        raise GhError("Not signed in to GitHub. Run `gh auth login` first.")
    logins = []
    for line in output.splitlines():
        line = line.strip()
        if line.startswith("✓ Logged in to github.com"):
            parts = line.split()
            for index, token in enumerate(parts):
                if token == "account" and index + 1 < len(parts):
                    logins.append(parts[index + 1])
    return logins


def authenticated_user() -> str:
    user = gh_json(["api", "user"])
    if not isinstance(user, dict) or "login" not in user:
        raise GhError("Could not determine the authenticated GitHub user.")
    return str(user["login"])


def _repo_from_json(item: dict) -> RepoInfo:
    branch = item.get("defaultBranchRef") or {}
    return RepoInfo(
        name_with_owner=str(item["nameWithOwner"]),
        default_branch=str(branch.get("name") or ""),
        archived=bool(item.get("isArchived")),
        fork=bool(item.get("isFork")),
        private=bool(item.get("isPrivate")),
        empty=bool(item.get("isEmpty")),
    )


def list_repos(owner: str, *, include_forks: bool = False, include_archived: bool = False, limit: int = 1000) -> list[RepoInfo]:
    """List repositories for a user or org via ``gh repo list``."""
    args = [
        "repo",
        "list",
        owner,
        "--limit",
        str(limit),
        "--json",
        "nameWithOwner,isArchived,isFork,isPrivate,isEmpty,defaultBranchRef",
    ]
    if not include_forks:
        args.append("--source")
    data = gh_json(args) or []
    repos = []
    for item in data:
        info = _repo_from_json(item)
        if info.archived and not include_archived:
            continue
        if info.empty:
            continue
        repos.append(info)
    return repos


def get_repo(nwo: str) -> RepoInfo:
    data = gh_json(["api", f"repos/{nwo}"])
    if not isinstance(data, dict):
        raise GhError(f"Repository {nwo} not found or not accessible.")
    branch = data.get("default_branch") or ""
    return RepoInfo(
        name_with_owner=str(data.get("full_name") or nwo),
        default_branch=str(branch),
        archived=bool(data.get("archived")),
        fork=bool(data.get("fork")),
        private=bool(data.get("private")),
        empty=bool(data.get("size") == 0),
    )


def fetch_tree(nwo: str, ref: str) -> tuple[list[str], bool]:
    """Return (blob paths, truncated) for the repository tree at ``ref``."""
    encoded = quote(ref, safe="")
    try:
        data = gh_json(["api", f"repos/{nwo}/git/trees/{encoded}?recursive=1"])
    except GhError as exc:
        if "404" in str(exc) or "409" in str(exc) or "empty" in str(exc).lower():
            return [], False
        raise
    if not isinstance(data, dict):
        return [], False
    paths = [str(entry["path"]) for entry in data.get("tree", []) if entry.get("type") == "blob"]
    return paths, bool(data.get("truncated"))


def fetch_configs(nwo: str, ref: str) -> dict[str, str]:
    """Fetch ``.github/dependabot.yml`` and ``.yaml`` (whichever exist)."""
    configs: dict[str, str] = {}
    encoded = quote(ref, safe="")
    for path in CONFIG_PATHS:
        proc = _run(
            ["api", "-H", "Accept: application/vnd.github.raw+json", f"repos/{nwo}/contents/{path}?ref={encoded}"],
            check=False,
        )
        if proc.returncode == 0:
            configs[path] = proc.stdout
            continue
        detail = (proc.stderr or proc.stdout or "").lower()
        if "404" in detail or "not found" in detail:
            continue
        raise GhError(f"Failed to fetch {path} from {nwo}: {(proc.stderr or proc.stdout).strip()}")
    return configs


def scan_repo(repo: RepoInfo) -> RepoScan:
    """Fetch the file tree and Dependabot configs for one repository."""
    scan = RepoScan(repo=repo)
    if not repo.default_branch:
        try:
            fresh = get_repo(repo.name_with_owner)
            repo.default_branch = fresh.default_branch
            repo.archived = repo.archived or fresh.archived
        except GhError as exc:
            scan.error = str(exc)
            return scan
    if not repo.default_branch:
        scan.error = "repository has no default branch"
        return scan
    try:
        scan.paths, scan.tree_truncated = fetch_tree(repo.name_with_owner, repo.default_branch)
        scan.configs = fetch_configs(repo.name_with_owner, repo.default_branch)
    except GhError as exc:
        scan.error = str(exc)
    return scan


def open_pr(
    nwo: str,
    *,
    base_branch: str,
    branch: str,
    config_path: str,
    content: str,
    title: str,
    body: str,
    commit_message: str,
) -> PrResult:
    """Create (or update) a pull request with the optimized config."""
    existing = gh_json(["pr", "list", "--repo", nwo, "--head", branch, "--state", "open", "--json", "number,url"])
    existing_pr = existing[0] if isinstance(existing, list) and existing else None

    tmp = Path(tempfile.mkdtemp(prefix="dbm-"))
    try:
        checkout_ref = branch if existing_pr else base_branch
        _run(
            ["repo", "clone", nwo, str(tmp / "repo"), "--", "--depth", "1", "--branch", checkout_ref],
            timeout=CLONE_TIMEOUT,
        )
        repo_dir = tmp / "repo"
        if not existing_pr:
            _git(["checkout", "-b", branch], repo_dir)

        target = repo_dir / config_path
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)

        _git(["add", "--", config_path], repo_dir)
        status = _git(["status", "--porcelain", "--", config_path], repo_dir).stdout.strip()
        if not status:
            if existing_pr:
                return PrResult(url=str(existing_pr["url"]), created=False, branch=branch, number=existing_pr.get("number"))
            raise GhError(f"No changes to commit for {nwo} (config already up to date).")

        _git(
            [
                "-c",
                f"user.name={BOT_NAME}",
                "-c",
                f"user.email={BOT_EMAIL}",
                "commit",
                "-m",
                commit_message,
            ],
            repo_dir,
        )
        _git(["push", "--set-upstream", "origin", branch], repo_dir, timeout=CLONE_TIMEOUT)

        created = False
        if existing_pr:
            url = str(existing_pr["url"])
        else:
            proc = _run(
                [
                    "pr",
                    "create",
                    "--repo",
                    nwo,
                    "--base",
                    base_branch,
                    "--head",
                    branch,
                    "--title",
                    title,
                    "--body",
                    body,
                ]
            )
            url = (proc.stdout or "").strip().splitlines()[-1].strip()
            created = True

        view = gh_json(["pr", "view", url, "--json", "url,state,headRefName,number"])
        if not isinstance(view, dict) or not view.get("url"):
            raise GhError(f"PR was pushed but could not be verified: {url}")
        return PrResult(url=str(view["url"]), created=created, branch=branch, number=view.get("number"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
