from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from dependabot_maintainer import github
from dependabot_maintainer.github import GhError, RepoInfo, RepoScan


def completed(stdout: str = "", stderr: str = "", code: int = 0):
    return subprocess.CompletedProcess(["gh"], code, stdout, stderr)


# --------------------------------------------------------------------- listing
def test_list_repos_filters_and_uses_source_flag(monkeypatch):
    captured = {}

    def fake_gh_json(args):
        captured["args"] = list(args)
        return [
            {"nameWithOwner": "acme/live", "defaultBranchRef": {"name": "main"}, "isArchived": False, "isFork": False, "isPrivate": False, "isEmpty": False},
            {"nameWithOwner": "acme/old", "defaultBranchRef": {"name": "main"}, "isArchived": True, "isFork": False, "isPrivate": False, "isEmpty": False},
            {"nameWithOwner": "acme/empty", "defaultBranchRef": {"name": "main"}, "isArchived": False, "isFork": False, "isPrivate": True, "isEmpty": True},
        ]

    monkeypatch.setattr(github, "gh_json", fake_gh_json)
    repos = github.list_repos("acme", limit=50)
    assert [r.name_with_owner for r in repos] == ["acme/live"]
    assert "--source" in captured["args"]
    assert "50" in captured["args"]

    repos = github.list_repos("acme", include_forks=True, include_archived=True)
    assert {r.name_with_owner for r in repos} == {"acme/live", "acme/old"}
    assert "--source" not in captured["args"]


def test_ensure_auth_reports_logins(monkeypatch):
    monkeypatch.setattr(
        github,
        "_run",
        lambda args, **kwargs: completed(
            "github.com\n  ✓ Logged in to github.com account alice (keyring)\n"
        ),
    )
    assert github.ensure_auth() == ["alice"]


def test_ensure_auth_failure_raises(monkeypatch):
    monkeypatch.setattr(github, "_run", lambda args, **kwargs: completed("", "not logged in", 1))
    with pytest.raises(GhError):
        github.ensure_auth()


# --------------------------------------------------------------------- fetching
def test_fetch_tree_returns_blob_paths(monkeypatch):
    payload = {
        "sha": "abc",
        "truncated": False,
        "tree": [
            {"path": "package.json", "type": "blob"},
            {"path": "web", "type": "tree"},
            {"path": "web/package.json", "type": "blob"},
        ],
    }
    monkeypatch.setattr(github, "gh_json", lambda args: payload)
    paths, truncated = github.fetch_tree("acme/app", "main")
    assert paths == ["package.json", "web/package.json"]
    assert truncated is False


def test_fetch_configs_prefers_existing_and_skips_404(monkeypatch):
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        if args[-1].startswith("repos/acme/app/contents/.github/dependabot.yml?"):
            return completed("version: 2\nupdates: []\n")
        return completed("", "gh: Not Found (HTTP 404)", 1)

    monkeypatch.setattr(github, "_run", fake_run)
    configs = github.fetch_configs("acme/app", "main")
    assert configs == {".github/dependabot.yml": "version: 2\nupdates: []\n"}
    assert len(calls) == 2


def test_fetch_configs_raises_on_other_errors(monkeypatch):
    monkeypatch.setattr(github, "_run", lambda args, **kwargs: completed("", "gh: HTTP 500", 1))
    with pytest.raises(GhError):
        github.fetch_configs("acme/app", "main")


def test_scan_repo_captures_errors(monkeypatch):
    monkeypatch.setattr(github, "fetch_tree", lambda nwo, ref: (["package.json"], False))
    monkeypatch.setattr(github, "fetch_configs", lambda nwo, ref: (_ for _ in ()).throw(GhError("boom")))
    scan = github.scan_repo(RepoInfo("acme/app", "main"))
    assert scan.error == "boom"


def test_scan_repo_fills_missing_branch(monkeypatch):
    monkeypatch.setattr(github, "get_repo", lambda nwo: RepoInfo(nwo, "trunk"))
    monkeypatch.setattr(github, "fetch_tree", lambda nwo, ref: ([f"file-{ref}"], False))
    monkeypatch.setattr(github, "fetch_configs", lambda nwo, ref: {})
    scan = github.scan_repo(RepoInfo("acme/app", ""))
    assert scan.repo.default_branch == "trunk"
    assert scan.paths == ["file-trunk"]


# -------------------------------------------------------------------- open_pr
class FakeGh:
    def __init__(self, existing_pr=None, push_fails=False, no_changes=False):
        self.existing_pr = existing_pr
        self.push_fails = push_fails
        self.no_changes = no_changes
        self.calls: list[tuple[str, list]] = []

    def run(self, args, **kwargs):
        self.calls.append(("gh", list(args)))
        if args[:2] == ["pr", "list"]:
            return completed(json.dumps(self.existing_pr or []))
        if args[:2] == ["repo", "clone"]:
            target = Path(args[3])
            (target / ".git").mkdir(parents=True, exist_ok=True)
            return completed()
        if args[:2] == ["pr", "create"]:
            return completed("https://github.com/acme/app/pull/7\n")
        return completed()

    def git(self, args, cwd, **kwargs):
        self.calls.append(("git", list(args)))
        if args[0] == "status":
            return completed("" if self.no_changes else " M .github/dependabot.yml\n")
        if args[0] == "push" and self.push_fails:
            raise GhError("`git push` failed: Authentication failed (run `gh auth setup-git` so git can use your gh credentials)")
        return completed()

    def gh_json(self, args):
        self.calls.append(("gh_json", list(args)))
        if args[:1] == ["pr"] and args[1] == "view":
            return {"url": "https://github.com/acme/app/pull/7", "state": "OPEN", "headRefName": "dependabot-maintainer/optimize-config", "number": 7}
        return self.existing_pr or []


def patch_fake(monkeypatch, fake: FakeGh):
    monkeypatch.setattr(github, "_run", fake.run)
    monkeypatch.setattr(github, "_git", fake.git)
    monkeypatch.setattr(github, "gh_json", fake.gh_json)


def test_open_pr_creates_branch_commit_and_pr(monkeypatch, tmp_path):
    fake = FakeGh()
    patch_fake(monkeypatch, fake)
    result = github.open_pr(
        "acme/app",
        base_branch="main",
        branch="dependabot-maintainer/optimize-config",
        config_path=".github/dependabot.yml",
        content="version: 2\nupdates: []\n",
        title="chore(deps): optimize Dependabot configuration",
        body="body",
        commit_message="chore(deps): optimize Dependabot configuration",
    )
    assert result.created is True
    assert result.url == "https://github.com/acme/app/pull/7"
    assert result.number == 7

    git_calls = [args for kind, args in fake.calls if kind == "git"]
    assert ["checkout", "-b", "dependabot-maintainer/optimize-config"] in git_calls
    assert any("commit" in args for args in git_calls)
    assert any(args[0] == "push" for args in git_calls)
    gh_calls = [args for kind, args in fake.calls if kind == "gh"]
    assert any(args[:2] == ["pr", "create"] for args in gh_calls)
    # cloned the base branch because no PR existed yet
    clone = next(args for args in gh_calls if args[:2] == ["repo", "clone"])
    assert clone[clone.index("--branch") + 1] == "main"


def test_open_pr_updates_existing_pr(monkeypatch):
    fake = FakeGh(existing_pr=[{"number": 7, "url": "https://github.com/acme/app/pull/7"}])
    patch_fake(monkeypatch, fake)
    result = github.open_pr(
        "acme/app",
        base_branch="main",
        branch="dependabot-maintainer/optimize-config",
        config_path=".github/dependabot.yml",
        content="version: 2\nupdates: []\n",
        title="t",
        body="b",
        commit_message="m",
    )
    assert result.created is False
    assert result.url == "https://github.com/acme/app/pull/7"
    gh_calls = [args for kind, args in fake.calls if kind == "gh"]
    clone = next(args for args in gh_calls if args[:2] == ["repo", "clone"])
    assert clone[clone.index("--branch") + 1] == "dependabot-maintainer/optimize-config"
    assert not any(args[:2] == ["pr", "create"] for args in gh_calls)
    git_calls = [args for kind, args in fake.calls if kind == "git"]
    assert ["checkout", "-b", "dependabot-maintainer/optimize-config"] not in git_calls
    assert any(args[0] == "push" for args in git_calls)


def test_open_pr_no_changes_raises_without_existing_pr(monkeypatch):
    fake = FakeGh(no_changes=True)
    patch_fake(monkeypatch, fake)
    with pytest.raises(GhError, match="No changes to commit"):
        github.open_pr(
            "acme/app",
            base_branch="main",
            branch="b",
            config_path=".github/dependabot.yml",
            content="x",
            title="t",
            body="b",
            commit_message="m",
        )


def test_open_pr_no_changes_with_existing_pr_returns_url(monkeypatch):
    fake = FakeGh(existing_pr=[{"number": 7, "url": "https://github.com/acme/app/pull/7"}], no_changes=True)
    patch_fake(monkeypatch, fake)
    result = github.open_pr(
        "acme/app",
        base_branch="main",
        branch="b",
        config_path=".github/dependabot.yml",
        content="x",
        title="t",
        body="b",
        commit_message="m",
    )
    assert result.created is False and result.number == 7


def test_open_pr_push_auth_failure_hints_setup_git(monkeypatch):
    fake = FakeGh(push_fails=True)
    patch_fake(monkeypatch, fake)
    with pytest.raises(GhError, match="gh auth setup-git"):
        github.open_pr(
            "acme/app",
            base_branch="main",
            branch="b",
            config_path=".github/dependabot.yml",
            content="x",
            title="t",
            body="b",
            commit_message="m",
        )


def test_git_push_auth_failure_adds_hint(monkeypatch):
    def fake_run(*args, **kwargs):
        return completed("", "fatal: Authentication failed for 'https://github.com/acme/app'", 1)

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(GhError, match="gh auth setup-git"):
        github._git(["push"], Path("."))


def test_gh_error_when_gh_missing(monkeypatch):
    def boom(*args, **kwargs):
        raise FileNotFoundError("gh")

    monkeypatch.setattr(subprocess, "run", boom)
    with pytest.raises(GhError, match="not found"):
        github._run(["api", "user"])
