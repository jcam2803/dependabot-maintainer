from __future__ import annotations

import json

from dependabot_maintainer.policy import Change, Finding
from dependabot_maintainer.reporting import (
    RepoResult,
    pr_body,
    render_json,
    render_markdown,
    render_rules,
    render_text,
    summary_counts,
)


def make_result(**kwargs) -> RepoResult:
    defaults = dict(
        label="acme/app",
        kind="github",
        findings=[
            Finding("MISSING_GROUPS", "medium", "Add a group", ecosystem="npm", directory="/", fixable=True),
            Finding("UNUSED_ECOSYSTEM", "info", "No manifest", ecosystem="bundler", directory="/"),
        ],
        changes=[Change("MISSING_GROUPS", "Add a group", ecosystem="npm", directory="/", severity="medium")],
        status="issues",
        config_path=".github/dependabot.yml",
        diff="--- a/.github/dependabot.yml\n+++ b/.github/dependabot.yml\n",
        new_text="version: 2\nupdates: []\n",
    )
    defaults.update(kwargs)
    return RepoResult(**defaults)


def test_render_text_contains_findings_status_and_summary():
    result = make_result()
    text = render_text([result], mode="check", fail_on="medium")
    assert "acme/app" in text
    assert "MISSING_GROUPS" in text
    assert "(fix)" in text
    assert "UNUSED_ECOSYSTEM" in text
    assert "failing (>= medium)" in text
    assert "1 repository" in text


def test_render_text_clean_and_error():
    clean = RepoResult(label="acme/clean", kind="github", status="clean")
    error = RepoResult(label="acme/broken", kind="github", status="error", error="HTTP 500")
    text = render_text([clean, error], mode="check")
    assert "acme/clean" in text and "clean" in text
    assert "HTTP 500" in text
    assert "1 errors" in text


def test_summary_counts():
    counts = summary_counts([make_result()], "medium")
    assert counts["repos"] == 1
    assert counts["failing"] == 1
    assert counts["with_findings"] == 1
    assert counts["by_severity"]["medium"] == 1
    assert counts["by_severity"]["info"] == 1
    assert summary_counts([make_result()], "high")["failing"] == 0
    assert summary_counts([make_result()], "none")["failing"] == 0


def test_render_json_structure():
    payload = json.loads(render_json([make_result()], mode="check", fail_on="medium"))
    assert payload["mode"] == "check"
    assert payload["summary"]["repos"] == 1
    result = payload["results"][0]
    assert result["repo"] == "acme/app"
    assert result["findings"][0]["code"] == "MISSING_GROUPS"
    assert "diff" in result
    assert "optimized_config" not in result


def test_render_markdown():
    md = render_markdown([make_result()], fail_on="medium")
    assert "Dependabot configuration audit" in md
    assert "| `acme/app` | issues | medium | `MISSING_GROUPS` |" in md
    assert "1** failing" in md


def test_pr_body_lists_changes_and_diff():
    body = pr_body(make_result(), tool_version="0.1.0")
    assert "dependabot-maintainer" in body
    assert "MISSING_GROUPS" in body
    assert "```diff" in body
    assert ".github/dependabot.yml" in body


def test_render_rules_lists_codes():
    rules = render_rules()
    assert "MISSING_CONFIG" in rules
    assert "NO_COOLDOWN" in rules
