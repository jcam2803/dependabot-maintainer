from __future__ import annotations

import json
from pathlib import Path

import pytest

from dependabot_maintainer.cli import main
from dependabot_maintainer.config import load_config

MINIMAL_CONFIG = """version: 2
updates:
  - package-ecosystem: npm
    directory: /
    schedule:
      interval: weekly
"""


def write(repo, files: dict[str, str]) -> Path:
    return repo(files)


def test_check_reports_issues_and_fails(tmp_path, repo, capsys):
    write(repo, {"package.json": "{}", ".github/dependabot.yml": MINIMAL_CONFIG})
    code = main(["check", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 1
    assert "MISSING_GROUPS" in out
    assert "issues found" in out
    assert "1 repository" in out


def test_check_fail_on_none_always_zero(tmp_path, repo, capsys):
    write(repo, {"package.json": "{}"})
    assert main(["check", str(tmp_path), "--fail-on", "none"]) == 0
    assert "MISSING_CONFIG" in capsys.readouterr().out


def test_check_fail_on_high_ignores_medium(tmp_path, repo, capsys):
    write(repo, {"package.json": "{}", ".github/dependabot.yml": MINIMAL_CONFIG})
    code = main(["check", str(tmp_path), "--fail-on", "high"])
    assert code == 0
    assert "MISSING_GROUPS" in capsys.readouterr().out


def test_check_clean_repo_exits_zero(tmp_path, repo, capsys):
    write(repo, {"package.json": "{}"})
    assert main(["fix", str(tmp_path), "--write"]) == 0
    capsys.readouterr()
    assert main(["check", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "clean" in out


def test_check_no_manifests_is_clean(tmp_path, repo, capsys):
    write(repo, {"README.md": "# nothing here"})
    code = main(["check", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 0
    assert "NO_MANIFESTS" in out


def test_fix_preview_does_not_modify(tmp_path, repo, capsys):
    write(repo, {"package.json": "{}", ".github/dependabot.yml": MINIMAL_CONFIG})
    code = main(["fix", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 0
    assert (tmp_path / ".github" / "dependabot.yml").read_text(encoding="utf-8") == MINIMAL_CONFIG
    assert "fixable" in out
    assert "--- a/.github/dependabot.yml" in out
    assert "MISSING_GROUPS" in out


def test_fix_write_updates_and_is_idempotent(tmp_path, repo, capsys):
    write(repo, {"package.json": "{}", ".github/dependabot.yml": MINIMAL_CONFIG})
    assert main(["fix", str(tmp_path), "--write"]) == 0
    capsys.readouterr()
    text = (tmp_path / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    doc = load_config(text)
    entry = doc["updates"][0]
    assert entry["open-pull-requests-limit"] == 5
    assert entry["groups"]["minor-and-patch"]["update-types"] == ["minor", "patch"]

    assert main(["fix", str(tmp_path), "--write"]) == 0
    out2 = capsys.readouterr().out
    assert "clean" in out2
    assert "--- a/" not in out2
    assert (tmp_path / ".github" / "dependabot.yml").read_text(encoding="utf-8") == text
    assert main(["check", str(tmp_path)]) == 0


def test_fix_write_creates_missing_config(tmp_path, repo, capsys):
    write(repo, {"package.json": "{}", "requirements.txt": ""})
    assert main(["fix", str(tmp_path), "--write"]) == 0
    capsys.readouterr()
    target = tmp_path / ".github" / "dependabot.yml"
    assert target.is_file()
    text = target.read_text(encoding="utf-8")
    assert text.startswith("# Dependabot configuration")
    doc = load_config(text)
    assert {e["package-ecosystem"] for e in doc["updates"]} == {"npm", "pip"}


def test_check_json_output(tmp_path, repo, capsys):
    write(repo, {"package.json": "{}"})
    code = main(["check", str(tmp_path), "--format", "json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 1
    assert payload["mode"] == "check"
    assert payload["summary"]["repos"] == 1
    assert payload["summary"]["failing"] == 1
    result = payload["results"][0]
    assert result["status"] == "issues"
    assert result["config_path"] == ".github/dependabot.yml"
    assert any(f["code"] == "MISSING_CONFIG" for f in result["findings"])
    assert "diff" in result


def test_check_markdown_output(tmp_path, repo, capsys):
    write(repo, {"package.json": "{}"})
    main(["check", str(tmp_path), "--format", "markdown"])
    out = capsys.readouterr().out
    assert out.startswith("## Dependabot configuration audit")
    assert "| Repository | Status | Severity | Code | Message |" in out
    assert "MISSING_CONFIG" in out


def test_check_missing_path_reports_error(tmp_path, capsys):
    code = main(["check", str(tmp_path / "does-not-exist")])
    out = capsys.readouterr().out
    assert code == 2
    assert "error" in out


def test_check_invalid_yaml_reports_error(tmp_path, repo, capsys):
    write(repo, {"package.json": "{}", ".github/dependabot.yml": "version: [unclosed\n"})
    code = main(["check", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 2
    assert "invalid YAML" in out


def test_both_config_files_are_flagged(tmp_path, repo, capsys):
    write(
        repo,
        {
            "package.json": "{}",
            ".github/dependabot.yml": MINIMAL_CONFIG,
            ".github/dependabot.yaml": MINIMAL_CONFIG,
        },
    )
    main(["check", str(tmp_path), "--format", "json"])
    payload = json.loads(capsys.readouterr().out)
    codes = {f["code"] for f in payload["results"][0]["findings"]}
    assert "BOTH_CONFIG_FILES" in codes
    assert payload["results"][0]["config_path"] == ".github/dependabot.yml"


def test_policy_flags_build_requested_config(tmp_path, repo, capsys):
    write(repo, {"package.json": "{}", "web/package.json": "{}"})
    code = main(
        [
            "fix",
            str(tmp_path),
            "--write",
            "--no-groups",
            "--no-cooldown",
            "--no-commit-prefix",
            "--pr-limit",
            "3",
            "--label",
            "deps",
            "--assignee",
            "alice",
            "--reviewer",
            "bob",
            "--ignore-majors",
            "--versioning-strategy",
            "increase",
            "--interval",
            "weekly",
            "--schedule-day",
            "monday",
            "--schedule-time",
            "09:30",
            "--timezone",
            "Australia/Sydney",
        ]
    )
    assert code == 0
    capsys.readouterr()
    doc = load_config((tmp_path / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    entry = doc["updates"][0]
    assert "groups" not in entry
    assert "cooldown" not in entry
    assert "commit-message" not in entry
    assert entry["open-pull-requests-limit"] == 3
    assert entry["labels"] == ["deps"]
    assert entry["assignees"] == ["alice"]
    assert entry["reviewers"] == ["bob"]
    assert entry["ignore"] == [{"dependency-name": "*", "update-types": ["version-update:semver-major"]}]
    assert entry["versioning-strategy"] == "increase"
    assert entry["schedule"] == {"interval": "weekly", "day": "monday", "time": "09:30", "timezone": "Australia/Sydney"}
    assert entry["directories"] == ["/", "/web"]


def test_group_majors_and_multi_ecosystem_flags(tmp_path, repo, capsys):
    write(repo, {"package.json": "{}", "requirements.txt": ""})
    code = main(["fix", str(tmp_path), "--write", "--group-majors", "--multi-ecosystem-group", "all"])
    assert code == 0
    capsys.readouterr()
    doc = load_config((tmp_path / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    assert "all" in doc["multi-ecosystem-groups"]
    for entry in doc["updates"]:
        assert entry["multi-ecosystem-group"] == "all"
        assert set(entry["groups"]) == {"minor-and-patch", "major"}


def test_commit_prefix_flag_override(tmp_path, repo, capsys):
    write(repo, {"package.json": "{}", ".github/dependabot.yml": MINIMAL_CONFIG})
    main(["fix", str(tmp_path), "--write", "--commit-prefix", "deps", "--no-commit-scope"])
    capsys.readouterr()
    entry = load_config((tmp_path / ".github" / "dependabot.yml").read_text(encoding="utf-8"))["updates"][0]
    assert entry["commit-message"] == {"prefix": "deps"}


def test_collapse_dirs_flag(tmp_path, repo, capsys):
    files = {f"svc{i}/package.json": "{}" for i in range(4)}
    write(repo, files)
    assert main(["fix", str(tmp_path), "--write", "--collapse-dirs"]) == 0
    capsys.readouterr()
    entry = load_config((tmp_path / ".github" / "dependabot.yml").read_text(encoding="utf-8"))["updates"][0]
    assert entry["directories"] == ["/**"]


def test_no_diff_flag(tmp_path, repo, capsys):
    write(repo, {"package.json": "{}"})
    main(["check", str(tmp_path), "--no-diff"])
    out = capsys.readouterr().out
    assert "--- a/" not in out


def test_schedule_day_requires_weekly(tmp_path, repo, capsys):
    write(repo, {"package.json": "{}"})
    with pytest.raises(SystemExit) as excinfo:
        main(["check", str(tmp_path), "--interval", "daily", "--schedule-day", "monday"])
    assert excinfo.value.code == 2


def test_bad_schedule_time_is_rejected(tmp_path, repo):
    write(repo, {"package.json": "{}"})
    with pytest.raises(SystemExit) as excinfo:
        main(["check", str(tmp_path), "--schedule-time", "25:99"])
    assert excinfo.value.code == 2


def test_default_target_is_cwd(tmp_path, repo, monkeypatch, capsys):
    write(repo, {"package.json": "{}"})
    monkeypatch.chdir(tmp_path)
    code = main(["check"])
    assert code == 1
    assert "MISSING_CONFIG" in capsys.readouterr().out


def test_git_repo_includes_untracked_but_not_ignored_files(tmp_path, repo, capsys):
    import subprocess

    write(repo, {"package.json": "{}", ".gitignore": "ignored/\n"})
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "package.json", ".gitignore"], check=True)
    # untracked (not yet committed) workflow must be detected; ignored manifest must not
    write(repo, {".github/workflows/ci.yml": "on: push\n", "ignored/requirements.txt": "flask\n"})
    main(["check", str(tmp_path), "--format", "json"])
    payload = json.loads(capsys.readouterr().out)
    missing = {f["ecosystem"] for f in payload["results"][0]["findings"] if f["code"] == "MISSING_ECOSYSTEM"}
    assert missing == {"npm", "github-actions"}


def test_workflow_templates_use_same_action_versions_as_repo_workflow():
    import re

    root = Path(__file__).resolve().parents[1]
    pattern = re.compile(r"uses:\s*([\w.-]+/[\w./-]+@v\d+)")
    tracked_actions = ("actions/checkout", "actions/setup-python")

    def pins(text: str) -> set[str]:
        return {pin for pin in pattern.findall(text) if pin.split("@")[0] in tracked_actions}

    repo_workflow = (root / ".github" / "workflows" / "dependabot-maintainer.yml").read_text(encoding="utf-8")
    expected = pins(repo_workflow)
    assert "actions/checkout@v7" in expected
    for name in ("workflow-repo.yml", "workflow-org.yml"):
        template = (root / "dependabot_maintainer" / "templates" / name).read_text(encoding="utf-8")
        found = pins(template)
        assert found, name
        assert found <= expected, f"{name} pins stale action versions: {sorted(found - expected)}"


def test_rules_command(capsys):
    assert main(["rules"]) == 0
    out = capsys.readouterr().out
    assert "MISSING_CONFIG" in out
    assert "NO_COOLDOWN" in out


def test_install_workflow_repo_and_org(tmp_path, capsys):
    assert main(["install-workflow", str(tmp_path), "--source", "acme/dbm"]) == 0
    dest = tmp_path / ".github" / "workflows" / "dependabot-maintainer.yml"
    text = dest.read_text(encoding="utf-8")
    assert "acme/dbm" in text
    assert "dependabot-maintainer check . --fail-on medium" in text
    assert "dependabot-maintainer fix --repo" in text
    capsys.readouterr()

    assert main(["install-workflow", str(tmp_path)]) == 1  # exists, no --force
    assert main(["install-workflow", str(tmp_path), "--force"]) == 0
    capsys.readouterr()

    org_root = tmp_path / "org"
    assert main(["install-workflow", str(org_root), "--mode", "org"]) == 2  # --org required
    assert main(["install-workflow", str(org_root), "--mode", "org", "--org", "acme", "--source", "acme/dbm"]) == 0
    org_text = (org_root / ".github" / "workflows" / "dependabot-maintainer.yml").read_text(encoding="utf-8")
    assert "--org" in org_text
    assert "acme" in org_text
    assert "DEPENDABOT_MAINTAINER_TOKEN" in org_text
