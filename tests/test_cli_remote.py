from __future__ import annotations

import json
from pathlib import Path

from dependabot_maintainer import cli, github
from dependabot_maintainer.cli import main
from dependabot_maintainer.github import GhError, PrResult, RepoInfo, RepoScan


def make_scan(nwo="acme/app", paths=None, configs=None, error=None):
    scan = RepoScan(repo=RepoInfo(nwo, "main"), paths=paths or ["package.json"], configs=configs or {}, error=error)
    return scan


def test_remote_check_via_user_listing(monkeypatch, capsys):
    scans = {
        "acme/app": make_scan("acme/app"),
        "acme/lib": make_scan("acme/lib", paths=["README.md"]),
    }
    monkeypatch.setattr(cli.github, "ensure_auth", lambda: ["alice"])
    monkeypatch.setattr(cli.github, "list_repos", lambda owner, **kwargs: [s.repo for s in scans.values()])
    monkeypatch.setattr(cli.github, "scan_repo", lambda repo: scans[repo.name_with_owner])

    code = main(["check", "--user", "acme", "--format", "json", "--jobs", "2"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 1
    assert payload["summary"]["repos"] == 2
    by_repo = {r["repo"]: r for r in payload["results"]}
    assert any(f["code"] == "MISSING_CONFIG" for f in by_repo["acme/app"]["findings"])
    assert by_repo["acme/lib"]["status"] == "clean"


def test_remote_check_auth_failure_exits_2(monkeypatch, capsys):
    def boom():
        raise GhError("Not signed in to GitHub.")

    monkeypatch.setattr(cli.github, "ensure_auth", boom)
    code = main(["check", "--user", "acme"])
    assert code == 2
    assert "Not signed in" in capsys.readouterr().err


def test_remote_repo_requires_owner_slash_name(monkeypatch, capsys):
    monkeypatch.setattr(cli.github, "ensure_auth", lambda: ["alice"])
    code = main(["check", "--repo", "just-a-name"])
    assert code == 2
    assert "OWNER/REPO" in capsys.readouterr().err


def test_remote_scan_error_is_reported(monkeypatch, capsys):
    scan = make_scan("acme/app", error="HTTP 500")
    monkeypatch.setattr(cli.github, "ensure_auth", lambda: ["alice"])
    monkeypatch.setattr(cli.github, "get_repo", lambda nwo: scan.repo)
    monkeypatch.setattr(cli.github, "scan_repo", lambda repo: scan)
    code = main(["check", "--repo", "acme/app", "--format", "json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 2
    assert payload["results"][0]["status"] == "error"
    assert "HTTP 500" in payload["results"][0]["error"]


def test_remote_fix_with_pr_opens_pull_request(monkeypatch, capsys):
    scan = make_scan("acme/app")
    calls = {}

    def fake_open_pr(nwo, **kwargs):
        calls["nwo"] = nwo
        calls.update(kwargs)
        return PrResult(url="https://github.com/acme/app/pull/9", created=True, branch=kwargs["branch"], number=9)

    monkeypatch.setattr(cli.github, "ensure_auth", lambda: ["alice"])
    monkeypatch.setattr(cli.github, "get_repo", lambda nwo: scan.repo)
    monkeypatch.setattr(cli.github, "scan_repo", lambda repo: scan)
    monkeypatch.setattr(cli.github, "open_pr", fake_open_pr)

    code = main(["fix", "--repo", "acme/app", "--pr", "--format", "json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    result = payload["results"][0]
    assert result["status"] == "pr-created"
    assert result["pr_url"] == "https://github.com/acme/app/pull/9"
    assert calls["nwo"] == "acme/app"
    assert calls["base_branch"] == "main"
    assert calls["config_path"] == ".github/dependabot.yml"
    assert calls["branch"] == "dependabot-maintainer/optimize-config"
    assert "MISSING_CONFIG" in calls["body"]
    assert "version: 2" in calls["content"]


def test_remote_fix_with_pr_reports_pr_errors(monkeypatch, capsys):
    scan = make_scan("acme/app")

    def failing_open_pr(*args, **kwargs):
        raise GhError("push rejected")

    monkeypatch.setattr(cli.github, "ensure_auth", lambda: ["alice"])
    monkeypatch.setattr(cli.github, "get_repo", lambda nwo: scan.repo)
    monkeypatch.setattr(cli.github, "scan_repo", lambda repo: scan)
    monkeypatch.setattr(cli.github, "open_pr", failing_open_pr)

    code = main(["fix", "--repo", "acme/app", "--pr"])
    out = capsys.readouterr().out
    assert code == 2
    assert "push rejected" in out


def test_remote_fix_without_pr_is_preview_only(monkeypatch, capsys):
    scan = make_scan("acme/app")

    def unexpected(*args, **kwargs):
        raise AssertionError("open_pr must not be called without --pr")

    monkeypatch.setattr(cli.github, "ensure_auth", lambda: ["alice"])
    monkeypatch.setattr(cli.github, "get_repo", lambda nwo: scan.repo)
    monkeypatch.setattr(cli.github, "scan_repo", lambda repo: scan)
    monkeypatch.setattr(cli.github, "open_pr", unexpected)

    code = main(["fix", "--repo", "acme/app", "--no-diff"])
    out = capsys.readouterr().out
    assert code == 0
    assert "fixable" in out


def test_remote_unchanged_repo_is_clean(monkeypatch, capsys):
    optimized = """version: 2
updates:
  - package-ecosystem: npm
    directory: /
    schedule:
      interval: weekly
    open-pull-requests-limit: 5
    groups:
      minor-and-patch:
        patterns:
          - '*'
        update-types:
          - minor
          - patch
    cooldown:
      default-days: 7
      semver-major-days: 30
      semver-minor-days: 7
      semver-patch-days: 3
    commit-message:
      prefix: chore
      include: scope
"""
    scan = make_scan("acme/app", configs={".github/dependabot.yml": optimized})
    monkeypatch.setattr(cli.github, "ensure_auth", lambda: ["alice"])
    monkeypatch.setattr(cli.github, "get_repo", lambda nwo: scan.repo)
    monkeypatch.setattr(cli.github, "scan_repo", lambda repo: scan)
    code = main(["check", "--repo", "acme/app", "--format", "json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["results"][0]["status"] == "clean"
