"""Policy, finding and change records shared by the optimizer and reporters."""

from __future__ import annotations

from dataclasses import dataclass, field

SEVERITIES = ("info", "low", "medium", "high", "critical")
SEVERITY_RANK = {name: rank for rank, name in enumerate(SEVERITIES)}

#: Recommended cooldown values (mirrors GitHub's own documentation example).
COOLDOWN_DEFAULTS = {
    "default-days": 7,
    "semver-major-days": 30,
    "semver-minor-days": 7,
    "semver-patch-days": 3,
}

VALID_INTERVALS = ("daily", "weekly", "monthly", "quarterly", "semiannually", "yearly", "cron")
VALID_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
VALID_VERSIONING_STRATEGIES = ("auto", "locked", "increase", "increase-if-necessary", "widen")


@dataclass(frozen=True)
class Policy:
    """Desired-state knobs for the optimizer.

    Defaults only fill gaps (or repair invalid values).  Fields named in
    ``overrides`` were chosen explicitly by the user and are enforced even
    when a config already sets a different value.
    """

    interval: str = "weekly"
    schedule_day: str | None = None
    schedule_time: str | None = None
    timezone: str | None = None
    open_pr_limit: int = 5
    max_pr_limit: int = 10
    cooldown: bool = True
    cooldown_days: int = 7
    group_minor_patch: bool = True
    group_majors: bool = False
    force_group: bool = False
    commit_prefix: str | None = "chore"
    commit_include_scope: bool = True
    labels: tuple[str, ...] = ()
    assignees: tuple[str, ...] = ()
    reviewers: tuple[str, ...] = ()
    ignore_majors: bool = False
    versioning_strategy: str | None = None
    multi_ecosystem_group: str | None = None
    target_branch: str | None = None
    collapse_dirs: bool = False
    collapse_threshold: int = 3
    overrides: frozenset[str] = field(default_factory=frozenset)

    def forced(self, name: str) -> bool:
        return name in self.overrides

    def to_dict(self) -> dict:
        data = {k: (sorted(v) if isinstance(v, tuple) else v) for k, v in self.__dict__.items()}
        data["overrides"] = sorted(self.overrides)
        return data


@dataclass
class Finding:
    code: str
    severity: str
    message: str
    ecosystem: str | None = None
    directory: str | None = None
    fixable: bool = False
    hint: str | None = None

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "ecosystem": self.ecosystem,
            "directory": self.directory,
            "fixable": self.fixable,
            "hint": self.hint,
        }

    @property
    def rank(self) -> int:
        return SEVERITY_RANK[self.severity]

    def __str__(self) -> str:  # pragma: no cover - convenience only
        scope = ""
        if self.ecosystem:
            scope = f" [{self.ecosystem}{' ' + self.directory if self.directory else ''}]"
        return f"{self.severity.upper():8} {self.code}{scope}: {self.message}"


@dataclass
class Change:
    code: str
    message: str
    ecosystem: str | None = None
    directory: str | None = None
    severity: str = "medium"

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "ecosystem": self.ecosystem,
            "directory": self.directory,
        }


@dataclass
class OptimizeResult:
    data: dict | None
    findings: list[Finding]
    changes: list[Change]
    created: bool = False

    @property
    def highest_severity(self) -> str | None:
        if not self.findings:
            return None
        return max(self.findings, key=lambda f: f.rank).severity

    def count_by_severity(self) -> dict[str, int]:
        counts = {name: 0 for name in SEVERITIES}
        for finding in self.findings:
            counts[finding.severity] += 1
        return counts
