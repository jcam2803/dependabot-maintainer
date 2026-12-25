"""Command line interface for dependabot-maintainer."""

from __future__ import annotations

import argparse
import difflib
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import __version__
from . import config as cfg
from . import github
from .ecosystems import IGNORED_DIRS, detect_manifests
from .optimizer import optimize_text
from .policy import (
    SEVERITY_RANK,
    VALID_DAYS,
    VALID_INTERVALS,
    VALID_VERSIONING_STRATEGIES,
    Finding,
    Policy,
)
from .reporting import RepoResult, pr_body, render_json, render_markdown, render_rules, render_text

PROG = "dependabot-maintainer"
DEFAULT_BRANCH = "dependabot-maintainer/optimize-config"
DEFAULT_PR_TITLE = "chore(deps): optimize Dependabot configuration"


# --------------------------------------------------------------------------- args
def _add_policy_args(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("optimization policy")
    group.add_argument("--interval", choices=VALID_INTERVALS, help="schedule interval to enforce (default: fill gaps with weekly; pass explicitly to force)")
    group.add_argument("--schedule-day", choices=VALID_DAYS, help="weekly schedule day to set")
    group.add_argument("--schedule-time", metavar="HH:MM", help="schedule time to set (UTC unless --timezone)")
    group.add_argument("--timezone", metavar="IANA_TZ", help="schedule timezone, e.g. Australia/Sydney")
    group.add_argument("--pr-limit", type=int, metavar="N", help="open-pull-requests-limit to set (default 5; pass explicitly to force)")
    group.add_argument("--max-pr-limit", type=int, default=10, metavar="N", help="lower limits above this value (default 10)")
    group.add_argument("--cooldown-days", type=int, metavar="N", help="cooldown default-days (default 7; 0 disables)")
    group.add_argument("--no-cooldown", action="store_true", help="do not require a cooldown block")
    group.add_argument("--no-groups", action="store_true", help="do not require dependency groups")
    group.add_argument("--group-majors", action="store_true", help="also batch major updates into a `major` group")
    group.add_argument("--force-group", action="store_true", help="add minor/patch grouping even when custom groups exist")
    group.add_argument("--commit-prefix", metavar="PREFIX", help="commit-message prefix to set (default: chore with include: scope)")
    group.add_argument("--no-commit-prefix", action="store_true", help="do not set a commit-message prefix")
    group.add_argument("--no-commit-scope", action="store_true", help="omit `include: scope` from commit-message")
    group.add_argument("--label", action="append", default=[], metavar="LABEL", help="label to add to update PRs (repeatable)")
    group.add_argument("--assignee", action="append", default=[], metavar="USER", help="assignee to add (repeatable)")
    group.add_argument("--reviewer", action="append", default=[], metavar="USER", help="reviewer to add (repeatable)")
    group.add_argument("--ignore-majors", action="store_true", help="add an ignore rule for major version updates")
    group.add_argument("--versioning-strategy", choices=VALID_VERSIONING_STRATEGIES, help="versioning-strategy to set")
    group.add_argument("--multi-ecosystem-group", metavar="NAME", help="assign every ecosystem to a top-level multi-ecosystem group")
    group.add_argument("--target-branch", metavar="BRANCH", help="target-branch to set")
    group.add_argument("--collapse-dirs", action="store_true", help="collapse long directory lists into `directories: ['/**']`")


def _add_target_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("paths", nargs="*", help="local repository paths (default: current directory when no GitHub target is given)")
    remote = parser.add_argument_group("GitHub targets (via gh CLI)")
    remote.add_argument("--repo", action="append", default=[], metavar="OWNER/REPO", help="repository to process (repeatable)")
    remote.add_argument("--org", action="append", default=[], metavar="ORG", help="process all repositories of a GitHub organization (repeatable)")
    remote.add_argument("--user", action="append", default=[], metavar="LOGIN", help="process all repositories of a GitHub user (repeatable)")
    remote.add_argument("--include-forks", action="store_true", help="include forked repositories in --org/--user listings")
    remote.add_argument("--include-archived", action="store_true", help="include archived repositories")
    remote.add_argument("--limit", type=int, default=1000, metavar="N", help="maximum repositories per owner (default 1000)")
    remote.add_argument("--jobs", type=int, default=6, metavar="N", help="parallel workers for GitHub repositories (default 6)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Audit, optimize and maintain GitHub Dependabot configurations (check locally or across GitHub repositories).",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    check = sub.add_parser("check", help="report issues without changing anything (exit 1 at/above --fail-on)")
    _add_target_args(check)
    _add_policy_args(check)
    check.add_argument("--fail-on", choices=(*SEVERITY_RANK, "none"), default="medium", help="minimum severity that fails the check (default: medium)")
    check.add_argument("--format", choices=("text", "json", "markdown"), default="text", help="output format (default: text)")
    check.add_argument("--no-diff", action="store_true", help="omit diffs from the text/JSON output")

    fix = sub.add_parser("fix", help="write the optimized config locally, or open PRs on GitHub with --pr")
    _add_target_args(fix)
    _add_policy_args(fix)
    fix.add_argument("--write", action="store_true", help="write changes to local paths (default: preview diff only)")
    fix.add_argument("--pr", action="store_true", help="open or update a pull request for each changed GitHub repository")
    fix.add_argument("--branch", default=DEFAULT_BRANCH, metavar="NAME", help=f"PR branch name (default: {DEFAULT_BRANCH})")
    fix.add_argument("--pr-title", default=DEFAULT_PR_TITLE, metavar="TEXT", help="pull request title")
    fix.add_argument("--format", choices=("text", "json", "markdown"), default="text", help="output format (default: text)")
    fix.add_argument("--no-diff", action="store_true", help="omit diffs from the text/JSON output")

    sub.add_parser("rules", help="list every rule code with its severity and description")

    workflow = sub.add_parser("install-workflow", help="write a GitHub Actions workflow that runs this tool")
    workflow.add_argument("path", nargs="?", default=".", help="repository root (default: .)")
    workflow.add_argument("--mode", choices=("repo", "org"), default="repo", help="repo = check PRs + weekly PR on this repo; org = scheduled maintenance across an organization")
    workflow.add_argument("--source", default="OWNER/dependabot-maintainer", metavar="OWNER/REPO", help="where the tool lives, for pip install (default: OWNER/dependabot-maintainer)")
    workflow.add_argument("--org", metavar="ORG", help="organization for --mode org")
    workflow.add_argument("--force", action="store_true", help="overwrite an existing workflow file")

    return parser


def policy_from_args(args: argparse.Namespace, parser: argparse.ArgumentParser) -> Policy:
    overrides: set[str] = set()
    if args.interval is not None:
        overrides.add("interval")
    if args.schedule_day is not None:
        overrides.add("schedule_day")
    if args.schedule_time is not None:
        overrides.add("schedule_time")
    if args.timezone is not None:
        overrides.add("timezone")
    if args.pr_limit is not None:
        overrides.add("open_pr_limit")
    if args.cooldown_days is not None:
        overrides.add("cooldown_days")
    if args.commit_prefix is not None:
        overrides.add("commit_prefix")
    for name in ("label", "assignee", "reviewer"):
        if getattr(args, name):
            overrides.add(f"{name}s")
    if args.versioning_strategy is not None:
        overrides.add("versioning_strategy")
    if args.target_branch is not None:
        overrides.add("target_branch")
    if args.multi_ecosystem_group is not None:
        overrides.add("multi_ecosystem_group")

    interval = args.interval or "weekly"
    if args.schedule_day and interval != "weekly":
        parser.error("--schedule-day only applies to a weekly interval")
    if args.schedule_time:
        parts = args.schedule_time.split(":")
        if len(parts) != 2 or not all(p.isdigit() for p in parts) or not (0 <= int(parts[0]) <= 23 and 0 <= int(parts[1]) <= 59):
            parser.error("--schedule-time must be HH:MM (24h)")
    if args.pr_limit is not None and args.pr_limit < 0:
        parser.error("--pr-limit must be >= 0")
    if args.max_pr_limit < 1:
        parser.error("--max-pr-limit must be >= 1")
    cooldown_days = 7 if args.cooldown_days is None else args.cooldown_days
    if cooldown_days < 0 or cooldown_days > 90:
        parser.error("--cooldown-days must be between 0 and 90")

    cooldown = not args.no_cooldown and cooldown_days > 0
    group_minor_patch = not args.no_groups
    commit_prefix = None if args.no_commit_prefix else (args.commit_prefix or "chore")

    return Policy(
        interval=interval,
        schedule_day=args.schedule_day,
        schedule_time=args.schedule_time,
        timezone=args.timezone,
        open_pr_limit=5 if args.pr_limit is None else args.pr_limit,
        max_pr_limit=args.max_pr_limit,
        cooldown=cooldown,
        cooldown_days=cooldown_days,
        group_minor_patch=group_minor_patch,
        group_majors=args.group_majors,
        force_group=args.force_group,
        commit_prefix=commit_prefix,
        commit_include_scope=not args.no_commit_scope,
        labels=tuple(args.label),
        assignees=tuple(args.assignee),
        reviewers=tuple(args.reviewer),
        ignore_majors=args.ignore_majors,
        versioning_strategy=args.versioning_strategy,
        multi_ecosystem_group=args.multi_ecosystem_group,
        target_branch=args.target_branch,
        collapse_dirs=args.collapse_dirs,
        overrides=frozenset(overrides),
    )


# ------------------------------------------------------------------------ local
def collect_local_files(root: Path) -> list[str]:
    if (root / ".git").exists():
        proc = subprocess.run(
            # tracked + untracked-but-not-ignored, so new manifests count before they are committed
            ["git", "-C", str(root), "-c", "core.quotepath=false", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            capture_output=True,
        )
        if proc.returncode == 0:
            return sorted({item for item in proc.stdout.decode("utf-8", "replace").split("\0") if item})
    files: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in IGNORED_DIRS and d != ".git"]
        for filename in filenames:
            rel = os.path.relpath(os.path.join(dirpath, filename), root).replace("\\", "/")
            files.append(rel)
    return files


def read_local_configs(root: Path) -> dict[str, str]:
    configs: dict[str, str] = {}
    for path in cfg.CONFIG_PATHS:
        candidate = root / path
        if candidate.is_file():
            configs[path] = candidate.read_text(encoding="utf-8")
    return configs


def process_local(root: Path, policy: Policy, *, mode: str, write: bool) -> RepoResult:
    """mode: 'check' | 'fix'.  write only applies to fix."""
    label = str(root.resolve()) if root.exists() else str(root)
    result = RepoResult(label=label, kind="local")
    if not root.is_dir():
        result.status = "error"
        result.error = "not a directory"
        return result

    files = collect_local_files(root)
    manifests = detect_manifests(files)
    configs = read_local_configs(root)
    if cfg.PRIMARY_CONFIG_PATH in configs:
        config_path: str | None = cfg.PRIMARY_CONFIG_PATH
    elif configs:
        config_path = next(iter(configs))
    else:
        config_path = None
    result.config_path = config_path or cfg.PRIMARY_CONFIG_PATH
    text = configs.get(config_path) if config_path else None

    try:
        optimized, new_text, original = optimize_text(text, manifests, policy)
    except cfg.ConfigError as exc:
        result.status = "error"
        result.error = f"{result.config_path}: {exc}"
        return result

    result.findings = list(optimized.findings)
    result.changes = list(optimized.changes)
    if len(configs) > 1:
        result.findings.append(
            Finding("BOTH_CONFIG_FILES", "low", "Both .github/dependabot.yml and .github/dependabot.yaml exist; GitHub uses dependabot.yml.", fixable=False)
        )
    result.new_text = new_text if optimized.data is not None else None
    changed = new_text != original

    if changed:
        result.diff = diff_text(original, new_text, result.config_path)
        if mode == "fix" and write:
            target = root / result.config_path
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(new_text)
            result.status = "fixed"
            return result
        result.status = "would-fix" if mode == "fix" else "issues"
        return result

    actionable = any(f.rank > SEVERITY_RANK["info"] for f in result.findings)
    result.status = "issues" if actionable else "clean"
    return result


def diff_text(old: str, new: str, path: str) -> str:
    diff = difflib.unified_diff(
        old.splitlines(keepends=True),
        new.splitlines(keepends=True),
        fromfile=f"a/{path}",
        tofile=f"b/{path}",
    )
    return "".join(diff)


# ----------------------------------------------------------------------- remote
def resolve_remote_targets(args: argparse.Namespace) -> list[github.RepoInfo]:
    github.ensure_auth()
    repos: dict[str, github.RepoInfo] = {}
    for nwo in args.repo:
        if "/" not in nwo:
            raise github.GhError(f"--repo expects OWNER/REPO, got {nwo!r}")
        info = github.get_repo(nwo)
        repos[info.name_with_owner] = info
    for owner in [*args.org, *args.user]:
        for info in github.list_repos(
            owner,
            include_forks=args.include_forks,
            include_archived=args.include_archived,
            limit=args.limit,
        ):
            repos.setdefault(info.name_with_owner, info)
    return list(repos.values())


def _parallel(items: list, fn, jobs: int) -> list:
    if not items:
        return []
    with ThreadPoolExecutor(max_workers=max(1, min(jobs, len(items)))) as pool:
        futures = [pool.submit(fn, item) for item in items]
        return [future.result() for future in futures]


def _process_remote_scan(scan: github.RepoScan, policy: Policy, *, mode: str, args: argparse.Namespace) -> RepoResult:
    repo = scan.repo
    result = RepoResult(label=repo.name_with_owner, kind="github", tree_truncated=scan.tree_truncated)
    if scan.error:
        result.status = "error"
        result.error = scan.error
        return result

    manifests = detect_manifests(scan.paths)
    if cfg.PRIMARY_CONFIG_PATH in scan.configs:
        config_path: str | None = cfg.PRIMARY_CONFIG_PATH
    elif scan.configs:
        config_path = next(iter(scan.configs))
    else:
        config_path = None
    result.config_path = config_path or cfg.PRIMARY_CONFIG_PATH
    text = scan.configs.get(config_path) if config_path else None

    try:
        optimized, new_text, original = optimize_text(text, manifests, policy)
    except cfg.ConfigError as exc:
        result.status = "error"
        result.error = f"{result.config_path}: {exc}"
        return result

    result.findings = list(optimized.findings)
    result.changes = list(optimized.changes)
    if len(scan.configs) > 1:
        result.findings.append(
            Finding("BOTH_CONFIG_FILES", "low", "Both .github/dependabot.yml and .github/dependabot.yaml exist; GitHub uses dependabot.yml.", fixable=False)
        )
    result.new_text = new_text if optimized.data is not None else None
    changed = new_text != original

    if not changed:
        actionable = any(f.rank > SEVERITY_RANK["info"] for f in result.findings)
        result.status = "issues" if actionable else "clean"
        return result

    result.diff = diff_text(original, new_text, result.config_path)

    if getattr(args, "pr", False):
        title = getattr(args, "pr_title", DEFAULT_PR_TITLE)
        branch = getattr(args, "branch", DEFAULT_BRANCH)
        body = pr_body(result, tool_version=__version__)
        try:
            pr = github.open_pr(
                repo.name_with_owner,
                base_branch=repo.default_branch,
                branch=branch,
                config_path=result.config_path,
                content=new_text,
                title=title,
                body=body,
                commit_message=title,
            )
        except github.GhError as exc:
            result.status = "error"
            result.error = str(exc)
            return result
        result.pr_url = pr.url
        result.status = "pr-created" if pr.created else "pr-updated"
        return result

    result.status = "would-fix" if mode == "fix" else "issues"
    return result


def run_remote(targets: list[github.RepoInfo], policy: Policy, *, mode: str, args: argparse.Namespace) -> list[RepoResult]:
    scans = _parallel(targets, github.scan_repo, args.jobs)
    pr_mode = bool(getattr(args, "pr", False))

    def handle(scan: github.RepoScan) -> RepoResult:
        return _process_remote_scan(scan, policy, mode=mode, args=args)

    return _parallel(scans, handle, min(args.jobs, 4) if pr_mode else args.jobs)


# ------------------------------------------------------------------------- output
def failing_results(results: list[RepoResult], fail_on: str) -> list[RepoResult]:
    if fail_on == "none":
        return []
    threshold = SEVERITY_RANK[fail_on]
    return [r for r in results if any(f.rank >= threshold for f in r.findings)]


def emit(results: list[RepoResult], args: argparse.Namespace, *, mode: str, fail_on: str | None = None) -> None:
    show_diff = not getattr(args, "no_diff", False)
    fmt = getattr(args, "format", "text")
    if fmt == "json":
        text = render_json(results, mode=mode, fail_on=fail_on, include_text=False)
    elif fmt == "markdown":
        text = render_markdown(results, fail_on=fail_on or "medium")
    else:
        text = render_text(results, mode="check" if mode == "check" else "fix", fail_on=fail_on, show_diff=show_diff)
    stream = sys.stdout
    stream.write(text)
    stream.flush()


# ---------------------------------------------------------------------- commands
def cmd_check(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    policy = policy_from_args(args, parser)
    results: list[RepoResult] = []
    local_paths = [Path(p) for p in args.paths]
    has_remote = bool(args.repo or args.org or args.user)
    if not local_paths and not has_remote:
        local_paths = [Path(".")]

    for path in local_paths:
        results.append(process_local(path, policy, mode="check", write=False))

    if has_remote:
        try:
            targets = resolve_remote_targets(args)
            if not targets:
                print(f"{PROG}: no repositories matched the given targets", file=sys.stderr)
                return 2
            results.extend(run_remote(targets, policy, mode="check", args=args))
        except github.GhError as exc:
            print(f"{PROG}: {exc}", file=sys.stderr)
            return 2

    emit(results, args, mode="check", fail_on=args.fail_on)
    failing = failing_results(results, args.fail_on)
    if any(r.status == "error" for r in results):
        return 1 if failing else 2
    return 1 if failing else 0


def cmd_fix(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    policy = policy_from_args(args, parser)
    results: list[RepoResult] = []
    local_paths = [Path(p) for p in args.paths]
    has_remote = bool(args.repo or args.org or args.user)
    if not local_paths and not has_remote:
        local_paths = [Path(".")]

    if local_paths and args.pr:
        print(f"{PROG}: --pr applies to GitHub targets only; local paths are previewed/written with --write", file=sys.stderr)

    for path in local_paths:
        results.append(process_local(path, policy, mode="fix", write=args.write))

    if has_remote:
        try:
            targets = resolve_remote_targets(args)
            if not targets:
                print(f"{PROG}: no repositories matched the given targets", file=sys.stderr)
                return 2
            results.extend(run_remote(targets, policy, mode="fix", args=args))
        except github.GhError as exc:
            print(f"{PROG}: {exc}", file=sys.stderr)
            return 2

    emit(results, args, mode="fix")
    return 2 if any(r.status == "error" for r in results) else 0


def cmd_rules() -> int:
    sys.stdout.write(render_rules())
    return 0


def cmd_install_workflow(args: argparse.Namespace) -> int:
    template_name = "workflow-org.yml" if args.mode == "org" else "workflow-repo.yml"
    template = Path(__file__).parent / "templates" / template_name
    if not template.is_file():
        print(f"{PROG}: template missing: {template}", file=sys.stderr)
        return 2
    if args.mode == "org" and not args.org:
        print(f"{PROG}: --org is required with --mode org", file=sys.stderr)
        return 2
    text = template.read_text(encoding="utf-8").replace("__SOURCE__", args.source).replace("__ORG__", args.org or "YOUR_ORG")
    root = Path(args.path).resolve()
    dest = root / ".github" / "workflows" / "dependabot-maintainer.yml"
    if dest.exists() and not args.force:
        print(f"{PROG}: {dest} already exists (use --force to overwrite)", file=sys.stderr)
        return 1
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    print(f"Wrote {dest}")
    if args.mode == "org":
        print("Next: add a repository secret DEPENDABOT_MAINTAINER_TOKEN (fine-grained PAT or GitHub App token with")
        print("      contents:write and pull-requests:write on the target repositories).")
    else:
        print("Next: commit the workflow. It checks dependabot config changes on PRs and opens a weekly maintenance PR.")
        print("      The weekly PR needs: Settings > Actions > General > Workflow permissions >")
        print("      'Allow GitHub Actions to create and approve pull requests' (or:")
        print("      gh api -X PUT repos/OWNER/REPO/actions/permissions/workflow \\")
        print("        -f default_workflow_permissions=read -F can_approve_pull_request_reviews=true)")
    return 0


# -------------------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "check":
        return cmd_check(args, parser)
    if args.command == "fix":
        return cmd_fix(args, parser)
    if args.command == "rules":
        return cmd_rules()
    if args.command == "install-workflow":
        return cmd_install_workflow(args)
    parser.print_help()
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
