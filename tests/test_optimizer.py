from __future__ import annotations

import pytest

from dependabot_maintainer.config import ConfigError, dump_config, entry_directories, load_config
from dependabot_maintainer.ecosystems import detect_manifests
from dependabot_maintainer.optimizer import optimize, optimize_text
from dependabot_maintainer.policy import Policy


def run(text: str | None, files: list[str], **policy_kwargs):
    policy = Policy(**policy_kwargs)
    result, new_text, _ = optimize_text(text, detect_manifests(files), policy)
    return result, new_text


def codes(result) -> set[str]:
    return {f.code for f in result.findings}


def assert_idempotent(new_text: str, files: list[str], **policy_kwargs):
    again, second_text = run(new_text, files, **policy_kwargs)
    assert again.changes == [], [c.code for c in again.changes]
    assert second_text == new_text


# ------------------------------------------------------------------ new configs
def test_missing_config_generates_full_recommended_config():
    files = ["package.json", ".github/workflows/ci.yml", "services/api/Dockerfile"]
    result, text = run(None, files)
    assert result.created is True
    assert "MISSING_CONFIG" in codes(result)
    assert "MISSING_ECOSYSTEM" in codes(result)

    doc = load_config(text)
    assert doc["version"] == 2
    by_eco = {entry["package-ecosystem"]: entry for entry in doc["updates"]}
    assert set(by_eco) == {"github-actions", "docker", "npm"}

    for eco, entry in by_eco.items():
        assert entry["schedule"]["interval"] == "weekly"
        assert entry["open-pull-requests-limit"] == 5
        assert entry["groups"]["minor-and-patch"]["update-types"] == ["minor", "patch"]
        assert entry["commit-message"] == {"prefix": "chore", "include": "scope"}
        assert entry["cooldown"]["default-days"] == 7
    # semver cooldown only for ecosystems that support it
    assert by_eco["npm"]["cooldown"]["semver-major-days"] == 30
    assert "semver-major-days" not in by_eco["docker"]["cooldown"]
    assert by_eco["github-actions"]["directory"] == "/"
    assert by_eco["docker"]["directory"] == "/services/api"
    assert text.startswith("# Dependabot configuration")
    assert_idempotent(text, files)


def test_new_config_has_no_cooldown_when_disabled():
    _, text = run(None, ["package.json"], cooldown=False)
    doc = load_config(text)
    assert "cooldown" not in doc["updates"][0]


def test_no_manifests_no_config_yields_no_document():
    result, text = run(None, ["README.md"])
    assert result.data is None and text == ""
    assert "NO_MANIFESTS" in codes(result)
    assert result.changes == []


def test_multiple_directories_for_same_ecosystem_become_one_entry():
    files = ["web/package.json", "admin/package.json", "api/package.json"]
    result, text = run(None, files)
    doc = load_config(text)
    assert len(doc["updates"]) == 1
    entry = doc["updates"][0]
    assert entry["directories"] == ["/admin", "/api", "/web"]
    assert entry["groups"]["minor-and-patch"]["group-by"] == "dependency-name"
    assert_idempotent(text, files)


# ------------------------------------------------------------- existing configs
MINIMAL = """version: 2
updates:
  - package-ecosystem: npm
    directory: /
    schedule:
      interval: daily
"""


def test_existing_config_is_completed_and_keeps_user_choices():
    files = ["package.json"]
    result, text = run(MINIMAL, files)
    doc = load_config(text)
    entry = doc["updates"][0]
    assert entry["schedule"]["interval"] == "daily"  # not forced -> kept
    assert entry["open-pull-requests-limit"] == 5
    assert entry["groups"]["minor-and-patch"]["patterns"] == ["*"]
    assert entry["cooldown"]["default-days"] == 7
    assert entry["commit-message"] == {"prefix": "chore", "include": "scope"}
    found = codes(result)
    assert {"MISSING_PR_LIMIT", "MISSING_GROUPS", "NO_COOLDOWN", "MISSING_COMMIT_PREFIX"} <= found
    assert_idempotent(text, files)


def test_explicit_options_override_existing_values():
    policy = Policy(
        interval="weekly",
        open_pr_limit=3,
        cooldown_days=10,
        schedule_day="monday",
        commit_prefix="deps",
        overrides=frozenset({"interval", "open_pr_limit", "cooldown_days", "schedule_day", "commit_prefix"}),
    )
    result, text, _ = optimize_text(MINIMAL, detect_manifests(["package.json"]), policy)
    doc = load_config(text)
    entry = doc["updates"][0]
    assert entry["schedule"] == {"interval": "weekly", "day": "monday"}
    assert entry["open-pull-requests-limit"] == 3
    assert entry["cooldown"]["default-days"] == 10
    assert entry["commit-message"]["prefix"] == "deps"
    assert {"SCHEDULE_INTERVAL", "SCHEDULE_DAY", "MISSING_PR_LIMIT", "NO_COOLDOWN", "MISSING_COMMIT_PREFIX"} <= codes(result)
    assert_idempotent(text, ["package.json"], interval="weekly", open_pr_limit=3, cooldown_days=10, schedule_day="monday", commit_prefix="deps", overrides=frozenset({"interval", "open_pr_limit", "cooldown_days", "schedule_day", "commit_prefix"}))


def test_existing_custom_groups_are_preserved_and_force_group_adds_minor_patch():
    text_in = """version: 2
updates:
  - package-ecosystem: npm
    directory: /
    schedule:
      interval: weekly
    groups:
      react:
        patterns: ["react", "react-dom"]
"""
    result, text = run(text_in, ["package.json"])
    groups = load_config(text)["updates"][0]["groups"]
    assert list(groups) == ["react"]
    assert "MISSING_GROUPS" not in codes(result)

    result2, text2 = run(text_in, ["package.json"], force_group=True)
    groups2 = load_config(text2)["updates"][0]["groups"]
    assert set(groups2) == {"react", "minor-and-patch"}
    assert "MISSING_MINOR_PATCH_GROUP" in codes(result2)
    assert_idempotent(text2, ["package.json"], force_group=True)


def test_group_majors_adds_major_group():
    _, text = run(None, ["package.json"], group_majors=True)
    groups = load_config(text)["updates"][0]["groups"]
    assert set(groups) == {"minor-and-patch", "major"}
    assert groups["major"]["update-types"] == ["major"]
    assert_idempotent(text, ["package.json"], group_majors=True)


def test_pr_limit_is_capped_but_zero_is_respected():
    text_in = """version: 2
updates:
  - package-ecosystem: npm
    directory: /
    schedule:
      interval: weekly
    open-pull-requests-limit: 50
  - package-ecosystem: pip
    directory: /
    schedule:
      interval: weekly
    open-pull-requests-limit: 0
"""
    result, text = run(text_in, ["package.json", "requirements.txt"])
    entries = {e["package-ecosystem"]: e for e in load_config(text)["updates"]}
    assert entries["npm"]["open-pull-requests-limit"] == 5
    assert entries["pip"]["open-pull-requests-limit"] == 0
    assert "HIGH_PR_LIMIT" in codes(result)


def test_existing_cooldown_and_commit_message_are_kept():
    text_in = """version: 2
updates:
  - package-ecosystem: npm
    directory: /
    schedule:
      interval: weekly
    cooldown:
      default-days: 14
    commit-message:
      prefix: "build"
"""
    result, text = run(text_in, ["package.json"])
    entry = load_config(text)["updates"][0]
    assert entry["cooldown"] == {"default-days": 14}
    assert entry["commit-message"]["prefix"] == "build"
    assert "NO_COOLDOWN" not in codes(result)
    assert "MISSING_COMMIT_PREFIX" not in codes(result)


def test_missing_ecosystem_and_directories_are_added():
    text_in = """version: 2
updates:
  - package-ecosystem: npm
    directory: /
    schedule:
      interval: weekly
"""
    files = ["package.json", "api/requirements.txt", "web/Dockerfile", ".github/workflows/ci.yml"]
    result, text = run(text_in, files)
    doc = load_config(text)
    by_eco = {e["package-ecosystem"]: e for e in doc["updates"]}
    assert set(by_eco) == {"npm", "pip", "docker", "github-actions"}
    assert by_eco["pip"]["directory"] == "/api"
    assert by_eco["docker"]["directory"] == "/web"
    assert "MISSING_ECOSYSTEM" in codes(result)
    assert_idempotent(text, files)


def test_unused_ecosystem_and_directory_are_noted():
    text_in = """version: 2
updates:
  - package-ecosystem: npm
    directory: /
    schedule:
      interval: weekly
  - package-ecosystem: pip
    directory: /backend
    schedule:
      interval: weekly
"""
    result, text = run(text_in, ["package.json", "services/api/requirements.txt"])
    found = codes(result)
    assert "MISSING_ECOSYSTEM" in found  # pip manifest at /services/api is not monitored
    assert any(f.code == "MISSING_ECOSYSTEM" and f.ecosystem == "pip" for f in result.findings)
    assert "UNUSED_DIRECTORY" in found  # /backend is not a pip manifest dir
    assert load_config(text)["updates"][1]["directories"] == ["/backend", "/services/api"]
    assert_idempotent(text, ["package.json", "services/api/requirements.txt"])


def test_wholly_unused_ecosystem_is_noted():
    text_in = """version: 2
updates:
  - package-ecosystem: npm
    directory: /
    schedule:
      interval: weekly
  - package-ecosystem: bundler
    directory: /
    schedule:
      interval: weekly
"""
    result, text = run(text_in, ["package.json"])
    assert "UNUSED_ECOSYSTEM" in codes(result)
    assert_idempotent(text, ["package.json"])


def test_glob_directory_covers_manifests():
    text_in = """version: 2
updates:
  - package-ecosystem: npm
    directories:
      - "/packages/*"
    schedule:
      interval: weekly
"""
    result, text = run(text_in, ["packages/a/package.json", "packages/b/package.json"])
    assert not any(f.code == "MISSING_ECOSYSTEM" for f in result.findings)
    assert not any(f.code == "UNUSED_DIRECTORY" for f in result.findings)
    assert load_config(text)["updates"][0]["directories"] == ["/packages/*"]


def test_duplicate_entries_are_merged():
    text_in = """version: 2
updates:
  - package-ecosystem: npm
    directory: /
    schedule:
      interval: weekly
    open-pull-requests-limit: 5
  - package-ecosystem: npm
    directory: /
    schedule:
      interval: weekly
    open-pull-requests-limit: 5
"""
    result, text = run(text_in, ["package.json"])
    doc = load_config(text)
    assert len(doc["updates"]) == 1
    assert "DUPLICATE_ENTRY" in codes(result)
    assert_idempotent(text, ["package.json"])


def test_mergeable_entries_differing_only_by_directory_are_merged():
    text_in = """version: 2
updates:
  - package-ecosystem: npm
    directory: /web
    schedule:
      interval: weekly
  - package-ecosystem: npm
    directory: /admin
    schedule:
      interval: weekly
"""
    result, text = run(text_in, ["web/package.json", "admin/package.json"])
    doc = load_config(text)
    assert len(doc["updates"]) == 1
    assert doc["updates"][0]["directories"] == ["/admin", "/web"]
    assert "MERGEABLE_ENTRIES" in codes(result)
    assert_idempotent(text, ["web/package.json", "admin/package.json"])


def test_entries_with_different_options_are_not_merged():
    text_in = """version: 2
updates:
  - package-ecosystem: npm
    directory: /web
    schedule:
      interval: daily
  - package-ecosystem: npm
    directory: /admin
    schedule:
      interval: weekly
"""
    result, text = run(text_in, ["web/package.json", "admin/package.json"])
    doc = load_config(text)
    assert len(doc["updates"]) == 2
    assert "MERGEABLE_ENTRIES" not in codes(result)


def test_directories_are_normalised_and_ambiguity_resolved():
    text_in = """version: 2
updates:
  - package-ecosystem: npm
    directory: "/web/"
    directories: ["web", "/admin/"]
    schedule:
      interval: weekly
"""
    result, text = run(text_in, ["web/package.json", "admin/package.json"])
    entry = load_config(text)["updates"][0]
    assert "directory" not in entry
    assert entry["directories"] == ["/admin", "/web"]
    found = codes(result)
    assert "AMBIGUOUS_DIRECTORY" in found
    assert_idempotent(text, ["web/package.json", "admin/package.json"])


def test_directory_format_fix():
    text_in = """version: 2
updates:
  - package-ecosystem: npm
    directory: "/web/"
    schedule:
      interval: weekly
"""
    result, text = run(text_in, ["web/package.json"])
    assert load_config(text)["updates"][0]["directory"] == "/web"
    assert "DIRECTORY_FORMAT" in codes(result)


def test_missing_directory_defaults_to_root():
    text_in = """version: 2
updates:
  - package-ecosystem: npm
    schedule:
      interval: weekly
"""
    result, text = run(text_in, ["package.json"])
    assert load_config(text)["updates"][0]["directory"] == "/"
    assert "MISSING_DIRECTORY" in codes(result)


def test_root_only_ecosystem_directory_is_corrected():
    text_in = """version: 2
updates:
  - package-ecosystem: github-actions
    directory: "/.github/workflows"
    schedule:
      interval: weekly
"""
    result, text = run(text_in, [".github/workflows/ci.yml"])
    assert load_config(text)["updates"][0]["directory"] == "/"
    assert "ROOT_ONLY_DIRECTORY" in codes(result)


def test_invalid_values_are_repaired():
    text_in = """version: 3
updates:
  - package-ecosystem: npm
    directory: /
    schedule:
      interval: hourly
    open-pull-requests-limit: lots
    groups: nope
"""
    result, text = run(text_in, ["package.json"])
    doc = load_config(text)
    entry = doc["updates"][0]
    assert doc["version"] == 2
    assert entry["schedule"]["interval"] == "weekly"
    assert entry["open-pull-requests-limit"] == 5
    assert isinstance(entry["groups"], dict)
    found = codes(result)
    assert {"INVALID_VERSION", "INVALID_SCHEDULE_INTERVAL", "INVALID_PR_LIMIT", "INVALID_GROUPS"} <= found


def test_unknown_keys_and_ecosystems_are_reported_not_rewritten():
    text_in = """version: 2
updates:
  - package-ecosystem: npm
    directory: /
    schedule:
      interval: weekly
    open-pull-request-limit: 5
  - package-ecosystem: not-a-real-ecosystem
    directory: /
    schedule:
      interval: weekly
"""
    result, text = run(text_in, ["package.json"])
    found = codes(result)
    assert "UNKNOWN_KEY" in found
    assert "UNKNOWN_ECOSYSTEM" in found
    entry = load_config(text)["updates"][0]
    assert entry["open-pull-request-limit"] == 5  # left for the human to fix
    # the unknown ecosystem entry is still normalised generically
    assert load_config(text)["updates"][1]["open-pull-requests-limit"] == 5


def test_invalid_entry_is_dropped():
    text_in = """version: 2
updates:
  - just-a-string
  - package-ecosystem: npm
    directory: /
    schedule:
      interval: weekly
"""
    result, text = run(text_in, ["package.json"])
    assert len(load_config(text)["updates"]) == 1
    assert "INVALID_ENTRY" in codes(result)


def test_structured_comments_survive_optimisation():
    text_in = """# Our Dependabot setup
version: 2
updates:
  # Keep npm current
  - package-ecosystem: npm
    directory: /
    # weekly is enough for us
    schedule:
      interval: weekly
"""
    result, text = run(text_in, ["package.json"])
    assert "# Our Dependabot setup" in text
    assert "# Keep npm current" in text
    assert "# weekly is enough for us" in text
    assert "MISSING_GROUPS" in codes(result)


def test_comment_between_sequence_items_stays_with_next_entry():
    text_in = """version: 2
updates:
  - package-ecosystem: npm
    directory: /
    schedule:
      interval: weekly
    ignore:
      - dependency-name: "left-pad"
        update-types: ["version-update:semver-major"]

  # Keep the SHA-pinned action references current.
  - package-ecosystem: pip
    directory: /api
    schedule:
      interval: weekly
"""
    result, text = run(text_in, ["package.json", "api/requirements.txt"])
    next_entry_line = next(i for i, line in enumerate(text.splitlines()) if "- package-ecosystem: pip" in line)
    comment_line = next(i for i, line in enumerate(text.splitlines()) if "# Keep the SHA-pinned action references current." in line)
    assert comment_line == next_entry_line - 1
    npm_block = text.split("# Keep the SHA-pinned")[0]
    assert "groups:" in npm_block and "cooldown:" in npm_block
    assert npm_block.index("groups:") < npm_block.index("ignore:")
    assert_idempotent(text, ["package.json", "api/requirements.txt"])


def test_no_manifests_with_existing_config_is_informational():
    result, text = run(MINIMAL, ["README.md"])
    assert "NO_MANIFESTS" in codes(result)
    assert "UNUSED_ECOSYSTEM" in codes(result)
    assert result.changes == [] or all(c.code not in ("MISSING_ECOSYSTEM",) for c in result.changes)


# ------------------------------------------------------------ optional features
def test_ignore_majors_adds_rule_once():
    result, text = run(MINIMAL, ["package.json"], ignore_majors=True)
    entry = load_config(text)["updates"][0]
    assert entry["ignore"] == [{"dependency-name": "*", "update-types": ["version-update:semver-major"]}]
    assert "MISSING_IGNORE_MAJOR" in codes(result)
    assert_idempotent(text, ["package.json"], ignore_majors=True)

    _, generated = run(None, ["package.json"], ignore_majors=True)
    assert load_config(generated)["updates"][0]["ignore"] == [{"dependency-name": "*", "update-types": ["version-update:semver-major"]}]
    assert_idempotent(generated, ["package.json"], ignore_majors=True)


def test_labels_assignees_reviewers_are_added_and_merged():
    policy = Policy(labels=("dependencies", "frontend"), assignees=("alice",), reviewers=("bob",))
    result, text, _ = optimize_text(None, detect_manifests(["package.json"]), policy)
    entry = load_config(text)["updates"][0]
    assert entry["labels"] == ["dependencies", "frontend"]
    assert entry["assignees"] == ["alice"]
    assert entry["reviewers"] == ["bob"]

    text_in = MINIMAL + "    labels: [dependencies]\n"
    forced = frozenset({"labels"})
    result2, text2 = run(text_in, ["package.json"], labels=("dependencies", "frontend"), overrides=forced)
    assert load_config(text2)["updates"][0]["labels"] == ["dependencies", "frontend"]
    assert "LABELS_MERGED" in codes(result2)
    assert_idempotent(text2, ["package.json"], labels=("dependencies", "frontend"), overrides=forced)


def test_versioning_strategy_and_target_branch():
    result, text = run(MINIMAL, ["package.json"], versioning_strategy="increase", target_branch="develop")
    entry = load_config(text)["updates"][0]
    assert entry["versioning-strategy"] == "increase"
    assert entry["target-branch"] == "develop"
    assert {"MISSING_VERSIONING_STRATEGY", "MISSING_TARGET_BRANCH"} <= codes(result)
    assert_idempotent(text, ["package.json"], versioning_strategy="increase", target_branch="develop")

    _, generated = run(None, ["package.json"], versioning_strategy="increase", target_branch="develop")
    entry2 = load_config(generated)["updates"][0]
    assert entry2["versioning-strategy"] == "increase"
    assert entry2["target-branch"] == "develop"
    assert_idempotent(generated, ["package.json"], versioning_strategy="increase", target_branch="develop")


def test_multi_ecosystem_group_new_config():
    result, text = run(None, ["package.json", "requirements.txt"], multi_ecosystem_group="all")
    doc = load_config(text)
    assert doc["multi-ecosystem-groups"]["all"]["schedule"]["interval"] == "weekly"
    for entry in doc["updates"]:
        assert entry["multi-ecosystem-group"] == "all"
        assert entry["patterns"] == ["*"]
        assert "schedule" not in entry
    assert "MISSING_ECOSYSTEM" in codes(result)
    assert_idempotent(text, ["package.json", "requirements.txt"], multi_ecosystem_group="all")


def test_multi_ecosystem_group_existing_config():
    text_in = """version: 2
updates:
  - package-ecosystem: npm
    directory: /
    schedule:
      interval: weekly
"""
    result, text = run(text_in, ["package.json"], multi_ecosystem_group="all")
    doc = load_config(text)
    assert doc["multi-ecosystem-groups"]["all"]["schedule"]["interval"] == "weekly"
    assert doc["updates"][0]["multi-ecosystem-group"] == "all"
    assert doc["updates"][0]["patterns"] == ["*"]
    assert {"MISSING_MULTI_ECOSYSTEM_GROUP", "MULTI_ECOSYSTEM_GROUP_ASSIGN", "MISSING_MULTI_GROUP_PATTERNS"} <= codes(result)
    assert_idempotent(text, ["package.json"], multi_ecosystem_group="all")


def test_large_directory_set_collapses_automatically():
    files = [f"svc{i}/package.json" for i in range(7)]
    result, text = run(None, files)
    entry = load_config(text)["updates"][0]
    assert entry["directories"] == ["/**"]
    assert entry["groups"]["minor-and-patch"]["group-by"] == "dependency-name"
    finding = next(f for f in result.findings if f.code == "MISSING_ECOSYSTEM")
    assert "7 manifest directories" in finding.message
    assert "directories: ['/**']" in finding.message
    assert_idempotent(text, files)


def test_small_directory_set_lists_directories_with_preview():
    files = [f"svc{i}/package.json" for i in range(5)]
    result, _ = run(None, files)
    finding = next(f for f in result.findings if f.code == "MISSING_ECOSYSTEM")
    assert "(+1 more)" in finding.message
    assert "/svc0" in finding.message


def test_existing_ecosystem_is_widened_instead_of_adding_an_overlapping_entry():
    text_in = """version: 2
updates:
  - package-ecosystem: npm
    directory: /
    schedule:
      interval: weekly
    groups:
      custom:
        update-types: [minor, patch]
"""
    files = ["package.json"] + [f"fixtures/p{i}/package.json" for i in range(6)]
    result, text = run(text_in, files)
    doc = load_config(text)
    npm_entries = [e for e in doc["updates"] if e["package-ecosystem"] == "npm"]
    assert len(npm_entries) == 1
    assert npm_entries[0]["directories"] == ["/**"]
    assert npm_entries[0]["groups"]["custom"]["group-by"] == "dependency-name"
    assert "WIDENED_ECOSYSTEM" in codes(result)
    assert "MISSING_ECOSYSTEM" not in codes(result)
    assert_idempotent(text, files)


def test_existing_ecosystem_small_gap_is_merged_not_overlapped():
    text_in = """version: 2
updates:
  - package-ecosystem: npm
    directory: /
    schedule:
      interval: weekly
"""
    files = ["package.json", "web/package.json"]
    result, text = run(text_in, files)
    npm_entries = [e for e in load_config(text)["updates"] if e["package-ecosystem"] == "npm"]
    assert len(npm_entries) == 1
    assert npm_entries[0]["directories"] == ["/", "/web"]
    assert_idempotent(text, files)


def test_generated_wildcards_use_double_quotes_for_prettier():
    _, text = run(None, ["package.json"], ignore_majors=True, multi_ecosystem_group="all")
    assert '- "*"' in text
    assert "- '*'" not in text
    assert 'dependency-name: "*"' in text


def test_commit_prefix_with_builtin_scope_is_not_given_include_scope():
    text_in = """version: 2
updates:
  - package-ecosystem: npm
    directory: /
    schedule:
      interval: weekly
    commit-message:
      prefix: "deps(npm)"
"""
    result, text = run(text_in, ["package.json"])
    entry = load_config(text)["updates"][0]
    assert entry["commit-message"] == {"prefix": "deps(npm)"}
    assert "COMMIT_INCLUDE_SCOPE" not in codes(result)


def test_collapse_dirs_replaces_long_directory_lists():
    files = [f"svc{i}/package.json" for i in range(4)]
    result, text = run(None, files, collapse_dirs=True)
    entry = load_config(text)["updates"][0]
    assert entry["directories"] == ["/**"]
    assert entry["groups"]["minor-and-patch"]["group-by"] == "dependency-name"
    assert "COLLAPSED_DIRECTORIES" in codes(result)
    again, second = run(text, files, collapse_dirs=True)
    assert again.changes == []
    assert second == text


# ------------------------------------------------------------------- edge cases
def test_invalid_yaml_raises_config_error():
    with pytest.raises(ConfigError):
        run("version: [unclosed", ["package.json"])


def test_non_mapping_config_raises_config_error():
    with pytest.raises(ConfigError):
        run("- version: 2\n", ["package.json"])


def test_empty_config_file_is_treated_as_missing():
    result, text = run("   \n", ["package.json"])
    assert result.created is True
    assert load_config(text)["version"] == 2


def test_optimize_mutates_and_returns_document():
    data = load_config(MINIMAL)
    result = optimize(data, detect_manifests(["package.json"]), Policy())
    assert result.data is data
    assert result.data["updates"][0]["open-pull-requests-limit"] == 5


def test_dump_and_load_roundtrip_quote_style():
    doc = load_config('version: 2\nupdates:\n  - package-ecosystem: "npm"\n    directory: "/"\n    schedule:\n      interval: "weekly"\n')
    out = dump_config(doc)
    assert '"npm"' in out and '"weekly"' in out
