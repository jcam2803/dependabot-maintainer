"""Terminal, JSON and Markdown reporting."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field

from .policy import SEVERITIES, SEVERITY_RANK, Change, Finding

SEVERITY_COLORS = {
    "critical": "\033[1;31m",
    "high": "\033[31m",
    "medium": "\033[33m",
    "low": "\033[36m",
    "info": "\033[90m",
}
RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[90m"
GREEN = "\033[32m"
CYAN = "\033[36m"

STATUS_LABELS = {
    "clean": "clean",
    "issues": "issues found",
    "fixed": "fixed",
    "would-fix": "fixable",
    "pr-created": "PR created",
    "pr-updated": "PR updated",
    "error": "error",
}

#: Human-readable descriptions used by the ``rules`` command.
RULES: dict[str, tuple[str, str]] = {
    "MISSING_CONFIG": ("high", "Repository has dependency manifests but no .github/dependabot.yml."),
    "INVALID_VERSION": ("high", "`version` must be 2."),
    "MISSING_UPDATES": ("high", "`updates` must contain at least the monitored ecosystems."),
    "INVALID_UPDATES": ("high", "`updates` must be a list."),
    "INVALID_ENTRY": ("high", "Update entry is not a mapping with a `package-ecosystem`."),
    "UNKNOWN_KEY": ("medium", "Unrecognised key (likely a typo; GitHub silently ignores it)."),
    "UNKNOWN_ECOSYSTEM": ("high", "`package-ecosystem` is not a supported Dependabot ecosystem."),
    "MISSING_ECOSYSTEM": ("high", "A manifest exists that no update entry monitors."),
    "WIDENED_ECOSYSTEM": ("medium", "Existing ecosystem entry widened to `directories: ['/**']` so it covers newly found manifests without adding an overlapping entry."),
    "UNUSED_ECOSYSTEM": ("info", "Configured ecosystem has no manifest in the repository."),
    "UNUSED_DIRECTORY": ("info", "Configured directory has no manifest for that ecosystem."),
    "MISSING_DIRECTORY": ("high", "Entry has neither `directory` nor `directories`."),
    "AMBIGUOUS_DIRECTORY": ("high", "Entry sets both `directory` and `directories`."),
    "DIRECTORY_FORMAT": ("low", "Directory path is not normalised (leading slash, no trailing slash)."),
    "ROOT_ONLY_DIRECTORY": ("medium", "github-actions and devcontainers entries must use `directory: /`."),
    "MISSING_SCHEDULE": ("medium", "Entry has no `schedule`."),
    "INVALID_SCHEDULE": ("high", "`schedule` must be a mapping."),
    "INVALID_SCHEDULE_INTERVAL": ("high", "`schedule.interval` is not a supported interval."),
    "MISSING_CRONJOB": ("high", "`interval: cron` requires `cronjob`."),
    "SCHEDULE_INTERVAL": ("low", "Interval differs from the explicit --interval policy."),
    "INVALID_SCHEDULE_DAY": ("medium", "`schedule.day` is not a valid weekday."),
    "SCHEDULE_DAY": ("low", "Weekly schedule day set to the --schedule-day policy."),
    "SCHEDULE_DAY_IGNORED": ("low", "`schedule.day` only applies to weekly intervals."),
    "SCHEDULE_TIME": ("low", "`schedule.time` set from the --schedule-time policy."),
    "SCHEDULE_TIMEZONE": ("low", "`schedule.timezone` set from the --timezone policy."),
    "MISSING_PR_LIMIT": ("medium", "No `open-pull-requests-limit`; defaults to 5 but explicit caps are clearer."),
    "INVALID_PR_LIMIT": ("medium", "`open-pull-requests-limit` is not a non-negative integer."),
    "HIGH_PR_LIMIT": ("medium", "`open-pull-requests-limit` is higher than the allowed maximum."),
    "PR_LIMIT": ("low", "`open-pull-requests-limit` differs from the explicit --pr-limit policy."),
    "MISSING_GROUPS": ("medium", "No `groups`; every minor/patch bump gets its own PR."),
    "MISSING_MINOR_PATCH_GROUP": ("low", "No group covering minor+patch updates (with --force-group)."),
    "MISSING_MAJOR_GROUP": ("low", "No group covering major updates (with --group-majors)."),
    "INVALID_GROUPS": ("high", "`groups` must be a mapping."),
    "INVALID_GROUP": ("medium", "Group definition must be a mapping."),
    "NO_COOLDOWN": ("medium", "No `cooldown`; very fresh releases are picked up immediately."),
    "INVALID_COOLDOWN": ("medium", "`cooldown` must be a mapping."),
    "COOLDOWN_DAYS": ("low", "`cooldown.default-days` differs from the explicit --cooldown-days policy."),
    "MISSING_COMMIT_PREFIX": ("low", "No `commit-message` prefix; PR titles are inconsistent."),
    "INVALID_COMMIT_MESSAGE": ("medium", "`commit-message` must be a mapping."),
    "COMMIT_PREFIX": ("low", "`commit-message.prefix` differs from the explicit --commit-prefix policy."),
    "COMMIT_INCLUDE_SCOPE": ("low", "`commit-message.include: scope` is missing."),
    "MISSING_LABELS": ("low", "`labels` not set (requested via --label)."),
    "MISSING_ASSIGNEES": ("low", "`assignees` not set (requested via --assignee)."),
    "MISSING_REVIEWERS": ("low", "`reviewers` not set (requested via --reviewer)."),
    "LABELS_MERGED": ("low", "Requested labels added to existing labels."),
    "ASSIGNEES_MERGED": ("low", "Requested assignees added to existing assignees."),
    "REVIEWERS_MERGED": ("low", "Requested reviewers added to existing reviewers."),
    "MISSING_IGNORE_MAJOR": ("low", "Major updates are not ignored (requested via --ignore-majors)."),
    "INVALID_IGNORE": ("medium", "`ignore` must be a list."),
    "MISSING_VERSIONING_STRATEGY": ("low", "`versioning-strategy` not set (requested via --versioning-strategy)."),
    "INVALID_VERSIONING_STRATEGY": ("medium", "`versioning-strategy` value is not supported."),
    "VERSIONING_STRATEGY": ("low", "`versioning-strategy` differs from the explicit policy."),
    "MISSING_TARGET_BRANCH": ("low", "`target-branch` not set (requested via --target-branch)."),
    "TARGET_BRANCH": ("low", "`target-branch` differs from the explicit policy."),
    "DUPLICATE_ENTRY": ("medium", "Two entries configure the same ecosystem and directory."),
    "MERGEABLE_ENTRIES": ("low", "Entries differ only by directory and can be merged with `directories`."),
    "COLLAPSED_DIRECTORIES": ("low", "Many directories replaced with `directories: ['/**']`."),
    "MISSING_MULTI_ECOSYSTEM_GROUP": ("medium", "Top-level multi-ecosystem group is missing."),
    "INVALID_MULTI_GROUP": ("high", "`multi-ecosystem-groups` must be a mapping."),
    "MULTI_ECOSYSTEM_GROUP_ASSIGN": ("medium", "Entry is not assigned to the requested multi-ecosystem group."),
    "MISSING_MULTI_GROUP_PATTERNS": ("high", "`patterns` is required on entries in a multi-ecosystem group."),
    "NO_MANIFESTS": ("info", "No recognised dependency manifests were found."),
    "BOTH_CONFIG_FILES": ("low", "Both .github/dependabot.yml and .github/dependabot.yaml exist."),
}


@dataclass
class RepoResult:
    label: str
    kind: str  # "local" | "github"
    findings: list[Finding] = field(default_factory=list)
    changes: list[Change] = field(default_factory=list)
    status: str = "clean"
    error: str | None = None
    diff: str | None = None
    new_text: str | None = None
    pr_url: str | None = None
    config_path: str | None = None
    tree_truncated: bool = False

    @property
    def highest(self) -> str | None:
        if not self.findings:
            return None
        return max(self.findings, key=lambda f: SEVERITY_RANK[f.severity]).severity

    def to_dict(self, include_diff: bool = True, include_text: bool = False) -> dict:
        data = {
            "repo": self.label,
            "kind": self.kind,
            "status": self.status,
            "config_path": self.config_path,
            "error": self.error,
            "pr_url": self.pr_url,
            "tree_truncated": self.tree_truncated,
            "findings": [f.to_dict() for f in self.findings],
            "changes": [c.to_dict() for c in self.changes],
        }
        if include_diff and self.diff:
            data["diff"] = self.diff
        if include_text and self.new_text is not None:
            data["optimized_config"] = self.new_text
        return data


def color_enabled(stream=None) -> bool:
    stream = stream or sys.stdout
    if os.environ.get("NO_COLOR"):
        return False
    return bool(getattr(stream, "isatty", lambda: False)())


def _paint(text: str, color: str, enabled: bool) -> str:
    return f"{color}{text}{RESET}" if enabled else text


def summary_counts(results: list[RepoResult], fail_on: str | None = None) -> dict:
    by_severity = {name: 0 for name in SEVERITIES}
    for result in results:
        for finding in result.findings:
            by_severity[finding.severity] += 1
    threshold = None
    if fail_on and fail_on != "none":
        threshold = SEVERITY_RANK.get(fail_on, SEVERITY_RANK["medium"])
    issues = 0
    for result in results:
        if result.status == "error" or threshold is None:
            continue
        if any(f.rank >= threshold for f in result.findings):
            issues += 1
    return {
        "repos": len(results),
        "clean": sum(1 for r in results if r.status in ("clean", "fixed", "pr-created", "pr-updated") and not r.findings),
        "with_findings": sum(1 for r in results if r.findings),
        "failing": issues,
        "errors": sum(1 for r in results if r.status == "error"),
        "prs": sum(1 for r in results if r.pr_url),
        "by_severity": by_severity,
    }


def render_text(results: list[RepoResult], *, mode: str, fail_on: str | None = None, show_diff: bool = True) -> str:
    use_color = color_enabled()
    lines: list[str] = []
    for result in results:
        if result.status == "error":
            header = f"{_paint('✖', SEVERITY_COLORS['high'], use_color)} {_paint(result.label, BOLD, use_color)} — {_paint('error', SEVERITY_COLORS['high'], use_color)}"
            lines.append(header)
            lines.append(f"  {result.error}")
            lines.append("")
            continue

        status = STATUS_LABELS.get(result.status, result.status)
        is_clean = result.status == "clean"
        if is_clean:
            header = f"{_paint('✔', GREEN, use_color)} {_paint(result.label, BOLD, use_color)} — {status}"
        else:
            header = f"{_paint('●', SEVERITY_COLORS.get(result.highest or 'info', CYAN), use_color)} {_paint(result.label, BOLD, use_color)} — {status}"
        if result.config_path:
            header += f" {_paint('(' + result.config_path + ')', DIM, use_color)}"
        if result.pr_url:
            header += f" {_paint(result.pr_url, CYAN, use_color)}"
        lines.append(header)
        for finding in sorted(result.findings, key=lambda f: -f.rank):
            color = SEVERITY_COLORS.get(finding.severity, "")
            tag = _paint(f"{finding.severity:8}", color, use_color)
            scope = ""
            if finding.ecosystem:
                scope = f" [{finding.ecosystem}{' ' + finding.directory if finding.directory else ''}]"
            marker = "fix" if finding.fixable and mode == "check" else ("fixed" if finding.fixable else "note")
            lines.append(f"  {tag} {finding.code}{scope} — {finding.message} {_paint('(' + marker + ')', DIM, use_color)}")
            if finding.hint and finding.severity in ("high", "critical"):
                lines.append(f"           {_paint('hint: ' + finding.hint, DIM, use_color)}")
        if result.tree_truncated:
            lines.append(f"  {_paint('note: repository tree was truncated by GitHub; results may be incomplete', DIM, use_color)}")
        if show_diff and result.diff:
            lines.append("")
            lines.append(result.diff.rstrip("\n"))
        lines.append("")

    counts = summary_counts(results, fail_on)
    summary = (
        f"{counts['repos']} repositor{'y' if counts['repos'] == 1 else 'ies'}: "
        f"{counts['clean']} clean, {counts['with_findings']} with findings, "
        f"{counts['failing']} failing (>= {fail_on or 'medium'}), {counts['errors']} errors"
    )
    if counts["prs"]:
        summary += f", {counts['prs']} PR(s)"
    lines.append(_paint(summary, BOLD if counts["failing"] or counts["errors"] else GREEN, use_color))
    return "\n".join(lines).rstrip() + "\n"


def render_json(results: list[RepoResult], *, mode: str, fail_on: str | None = None, include_text: bool = False) -> str:
    payload = {
        "mode": mode,
        "summary": summary_counts(results, fail_on),
        "results": [r.to_dict(include_text=include_text) for r in results],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def pr_body(result: RepoResult, *, tool_version: str, mode_note: str | None = None) -> str:
    lines = [
        "## Dependabot configuration maintenance",
        "",
        f"This PR was generated by `dependabot-maintainer` v{tool_version}. It updates `{result.config_path or '.github/dependabot.yml'}` to reduce update noise and cover every detected manifest.",
        "",
    ]
    if result.changes:
        lines.append("### Changes")
        lines.append("")
        for change in result.changes:
            scope = f" (`{change.ecosystem}`{', `' + change.directory + '`' if change.directory else ''})" if change.ecosystem else ""
            lines.append(f"- **{change.code}**{scope}: {change.message}")
        lines.append("")
    if result.diff:
        lines.append("<details>")
        lines.append("<summary>Diff</summary>")
        lines.append("")
        lines.append("```diff")
        lines.append(result.diff.rstrip("\n"))
        lines.append("```")
        lines.append("")
        lines.append("</details>")
        lines.append("")
    if mode_note:
        lines.append(mode_note)
        lines.append("")
    lines.append("---")
    lines.append("Merge when CI is green. The next scheduled run will keep the config in this state; if you push manual changes, the tool re-applies only its recommended settings.")
    return "\n".join(lines)


def _md(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def render_markdown(results: list[RepoResult], *, fail_on: str = "medium") -> str:
    counts = summary_counts(results, fail_on)
    lines = [
        "## Dependabot configuration audit",
        "",
        f"**{counts['repos']}** repositor{'y' if counts['repos'] == 1 else 'ies'} · "
        f"**{counts['with_findings']}** with findings · **{counts['failing']}** failing (>= {fail_on}) · "
        f"**{counts['errors']}** errors",
        "",
    ]
    rows = [r for r in results if r.findings or r.status == "error"]
    if not rows:
        lines.append("All Dependabot configurations are clean.")
        return "\n".join(lines) + "\n"
    lines.extend(["| Repository | Status | Severity | Code | Message |", "|---|---|---|---|---|"])
    for result in results:
        if result.status == "error":
            lines.append(f"| `{_md(result.label)}` | error | — | — | {_md(result.error or '')} |")
            continue
        for finding in sorted(result.findings, key=lambda f: -f.rank):
            lines.append(
                f"| `{_md(result.label)}` | {result.status} | {finding.severity} | `{finding.code}` | {_md(finding.message)} |"
            )
    return "\n".join(lines) + "\n"


def render_rules() -> str:
    lines = []
    for code in sorted(RULES):
        severity, description = RULES[code]
        lines.append(f"{severity:8} {code:32} {description}")
    return "\n".join(lines) + "\n"
