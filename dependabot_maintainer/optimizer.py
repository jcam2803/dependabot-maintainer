"""The rules engine: audit a config and optionally rewrite it to the recommended state."""

from __future__ import annotations

from typing import Callable

from ruamel.yaml.scalarstring import DoubleQuotedScalarString

from . import config as cfg
from .ecosystems import COOLDOWN_SEMVER_ECOSYSTEMS, ROOT_ONLY_ECOSYSTEMS, SUPPORTED_ECOSYSTEMS
from .policy import (
    COOLDOWN_DEFAULTS,
    VALID_DAYS,
    VALID_INTERVALS,
    VALID_VERSIONING_STRATEGIES,
    Change,
    Finding,
    OptimizeResult,
    Policy,
)

GROUP_MINOR_PATCH = "minor-and-patch"
GROUP_MAJOR = "major"
IGNORE_MAJOR_TYPES = ("version-update:semver-major",)
DIR_KEYS = ("directory", "directories")


def _dq_star() -> DoubleQuotedScalarString:
    """Double-quoted wildcard, matching Prettier's default YAML quote style."""
    return DoubleQuotedScalarString("*")


def _default_schedule(policy: Policy) -> cfg.CommentedMap:
    schedule = cfg.cmap()
    schedule["interval"] = policy.interval
    if policy.interval == "weekly" and policy.schedule_day:
        schedule["day"] = policy.schedule_day
    if policy.schedule_time:
        schedule["time"] = policy.schedule_time
    if policy.timezone:
        schedule["timezone"] = policy.timezone
    return schedule


def _default_cooldown(ecosystem: str, policy: Policy) -> cfg.CommentedMap:
    cooldown = cfg.cmap()
    cooldown["default-days"] = policy.cooldown_days
    if ecosystem in COOLDOWN_SEMVER_ECOSYSTEMS:
        cooldown["semver-major-days"] = COOLDOWN_DEFAULTS["semver-major-days"]
        cooldown["semver-minor-days"] = COOLDOWN_DEFAULTS["semver-minor-days"]
        cooldown["semver-patch-days"] = COOLDOWN_DEFAULTS["semver-patch-days"]
    return cooldown


def _default_groups(policy: Policy, *, group_by: bool) -> cfg.CommentedMap:
    groups = cfg.cmap()
    if policy.group_minor_patch:
        group = cfg.cmap()
        group["patterns"] = cfg.cseq([_dq_star()])
        group["update-types"] = cfg.cseq(["minor", "patch"])
        if group_by:
            group["group-by"] = "dependency-name"
        groups[GROUP_MINOR_PATCH] = group
    if policy.group_majors:
        group = cfg.cmap()
        group["patterns"] = cfg.cseq([_dq_star()])
        group["update-types"] = cfg.cseq(["major"])
        if group_by:
            group["group-by"] = "dependency-name"
        groups[GROUP_MAJOR] = group
    return groups


def _default_commit_message(policy: Policy) -> cfg.CommentedMap:
    commit = cfg.cmap()
    commit["prefix"] = policy.commit_prefix
    if policy.commit_include_scope:
        commit["include"] = "scope"
    return commit


def _group_covers(groups: object, update_types: tuple[str, ...]) -> bool:
    if not isinstance(groups, dict) or not groups:
        return False
    wanted = set(update_types)
    for spec in groups.values():
        if not isinstance(spec, dict):
            continue
        patterns = spec.get("patterns")
        if patterns is not None and "*" not in [str(item) for item in patterns]:
            continue
        update = spec.get("update-types")
        if update is None:
            return True
        if isinstance(update, (list, tuple)) and wanted.issubset({str(item) for item in update}):
            return True
    return False


def _has_glob_dirs(entry: dict) -> bool:
    return any(cfg.is_glob(d) for d in cfg.entry_directories(entry))


def _assign_directories(entry: cfg.CommentedMap, directories: list[str], *, force_list: bool = False) -> None:
    """Replace directory/directories on ``entry`` in place, keeping key order and comments."""
    options = cfg.cmap()
    if len(directories) == 1 and not force_list:
        options["directory"] = directories[0]
    elif directories:
        options["directories"] = cfg.cseq(list(directories))
    else:
        options["directory"] = "/"

    keys = list(entry.keys())
    dir_positions = [index for index, key in enumerate(keys) if key in DIR_KEYS]
    first_dir = dir_positions[0] if dir_positions else len(keys)
    keys_before = [key for key in keys[:first_dir] if key not in DIR_KEYS]

    saved_comment = None
    for key in DIR_KEYS:
        if key in entry:
            if key in entry.ca.items and saved_comment is None:
                saved_comment = entry.ca.items[key]
            del entry[key]

    insert_at = len(keys_before)
    for offset, (opt_key, opt_value) in enumerate(options.items()):
        entry.insert(insert_at + offset, opt_key, opt_value)
    if saved_comment is not None:
        first_key = next(iter(options.keys()))
        entry.ca.items[first_key] = saved_comment


def _value_has_comment(value, depth: int = 0) -> bool:
    if depth > 6:
        return False
    ca = getattr(value, "ca", None)
    if ca is not None:
        if getattr(ca, "comment", None):
            return True
        end = getattr(ca, "end", None)
        if end and any(end):
            return True
        items = getattr(ca, "items", None)
        if items:
            for entry_value in items.values():
                if isinstance(entry_value, (list, tuple)) and any(entry_value):
                    return True
    if isinstance(value, dict):
        return any(_value_has_comment(v, depth + 1) for v in value.values())
    if isinstance(value, list):
        return any(_value_has_comment(v, depth + 1) for v in value)
    return False


def _has_trailing_comment(entry: cfg.CommentedMap) -> bool:
    if not entry:
        return False
    last = entry[list(entry.keys())[-1]]
    return _value_has_comment(last)


def _put(entry: cfg.CommentedMap, key: str, value) -> None:
    """Set ``key`` on an entry, keeping any trailing comment at the very end.

    ruamel attaches the comment that introduces the *next* list item to the
    last value of the current item.  Appending a new key after that value would
    strand the comment above the new keys, so new keys are inserted just
    before the last existing key when the tail carries a comment.
    """
    if key in entry:
        entry[key] = value
        return
    if len(entry) >= 2 and _has_trailing_comment(entry):
        entry.insert(len(entry) - 1, key, value)
    else:
        entry[key] = value


class _Ctx:
    def __init__(self, policy: Policy, findings: list[Finding], changes: list[Change]):
        self.policy = policy
        self.findings = findings
        self.changes = changes

    def fix(
        self,
        code: str,
        severity: str,
        message: str,
        *,
        ecosystem: str | None = None,
        directory: str | None = None,
        hint: str | None = None,
    ) -> None:
        self.findings.append(Finding(code, severity, message, ecosystem, directory, True, hint))
        self.changes.append(Change(code, message, ecosystem, directory, severity))

    def note(
        self,
        code: str,
        severity: str,
        message: str,
        *,
        ecosystem: str | None = None,
        directory: str | None = None,
        hint: str | None = None,
    ) -> None:
        self.findings.append(Finding(code, severity, message, ecosystem, directory, False, hint))


class _QuietCtx(_Ctx):
    """Context for freshly generated entries: settings are applied silently."""

    def fix(self, *args, **kwargs) -> None:  # type: ignore[override]
        return None

    def note(self, *args, **kwargs) -> None:  # type: ignore[override]
        return None


AUTO_COLLAPSE_MIN_DIRS = 6


def _preview_dirs(directories: list[str], limit: int = 4) -> str:
    if len(directories) <= limit:
        return ", ".join(directories)
    return ", ".join(directories[:limit]) + f" (+{len(directories) - limit} more)"


def optimize(data: dict | None, manifests: dict[str, set[str]], policy: Policy) -> OptimizeResult:
    """Audit ``data`` against the manifest map and return the optimized document.

    ``data`` is mutated in place when provided; pass a fresh parse per call.
    """
    findings: list[Finding] = []
    changes: list[Change] = []
    ctx = _Ctx(policy, findings, changes)
    created = False
    multi_group = policy.multi_ecosystem_group

    # ------------------------------------------------------------------ new config
    if data is None:
        if not manifests:
            ctx.note("NO_MANIFESTS", "info", "No dependency manifests found; nothing to configure.")
            return OptimizeResult(None, findings, changes, created=False)
        ctx.fix(
            "MISSING_CONFIG",
            "high",
            "No .github/dependabot.yml found; a recommended configuration was generated.",
            hint="Run `dependabot-maintainer fix` to write it.",
        )
        doc: cfg.CommentedMap = cfg.cmap()
        doc["version"] = 2
        if multi_group:
            doc["multi-ecosystem-groups"] = _build_multi_groups(policy)
        doc["updates"] = cfg.cseq()
        created = True
    else:
        doc = data

    # ------------------------------------------------------------ top-level shape
    if doc.get("version") != 2:
        ctx.fix("INVALID_VERSION", "high", f"`version` must be 2 (found {doc.get('version')!r}).")
        if "version" in doc:
            doc["version"] = 2
        else:
            rebuilt = cfg.cmap()
            rebuilt["version"] = 2
            for key, value in doc.items():
                rebuilt[key] = value
            doc.clear()
            doc.update(rebuilt)

    for key in cfg.find_unknown_keys(doc, cfg.TOP_LEVEL_KEYS):
        ctx.note("UNKNOWN_KEY", "medium", f"Unknown top-level key `{key}`.", hint="GitHub ignores unknown keys; check spelling.")

    raw_updates = doc.get("updates")
    if not isinstance(raw_updates, list):
        if raw_updates is not None:
            ctx.fix("INVALID_UPDATES", "high", "`updates` must be a list of package ecosystem entries.")
        else:
            ctx.fix("MISSING_UPDATES", "high", "`updates` is missing; an empty list was added.")
        raw_updates = cfg.cseq()
        doc["updates"] = raw_updates
    updates = raw_updates

    # Drop structurally invalid entries (reported, not auto-repairable).
    for entry in list(updates):
        if not isinstance(entry, dict) or not str(entry.get("package-ecosystem") or "").strip():
            ctx.note(
                "INVALID_ENTRY",
                "high",
                "Update entry is not a mapping with a `package-ecosystem`; it was removed from the optimized config.",
                hint="Every entry needs `package-ecosystem` and `directory`/`directories`.",
            )
            updates.remove(entry)

    # ------------------------------------------------------- multi-ecosystem group
    if multi_group:
        meg = doc.get("multi-ecosystem-groups")
        if not isinstance(meg, dict):
            if meg is not None:
                ctx.fix("INVALID_MULTI_GROUP", "high", "`multi-ecosystem-groups` must be a mapping.")
            meg = cfg.cmap()
            _insert_top_level(doc, "multi-ecosystem-groups", meg)
        if multi_group not in meg:
            group = cfg.cmap()
            group["schedule"] = _default_schedule(policy)
            if policy.commit_prefix:
                group["commit-message"] = _default_commit_message(policy)
            if policy.labels:
                group["labels"] = cfg.cseq(list(policy.labels))
            if policy.assignees:
                group["assignees"] = cfg.cseq(list(policy.assignees))
            if policy.reviewers:
                group["reviewers"] = cfg.cseq(list(policy.reviewers))
            meg[multi_group] = group
            ctx.fix(
                "MISSING_MULTI_ECOSYSTEM_GROUP",
                "medium",
                f"Add multi-ecosystem group `{multi_group}` so all ecosystems share a single update PR.",
            )

    # ------------------------------------------------------------- per-entry rules
    for entry in list(updates):
        _normalize_entry(ctx, entry, multi_group)

    # ---------------------------------------------------------- directory coverage
    uncovered: dict[str, set[str]] = {}
    for eco, dirs in sorted(manifests.items()):
        for directory in sorted(dirs):
            if not any(cfg.entry_covers(entry, eco, directory) for entry in updates):
                uncovered.setdefault(eco, set()).add(directory)

    for eco, dirs in uncovered.items():
        if eco not in SUPPORTED_ECOSYSTEMS:
            continue
        dir_list = sorted(dirs)
        existing = [entry for entry in updates if str(entry.get("package-ecosystem")) == eco]
        if eco not in ROOT_ONLY_ECOSYSTEMS and len(dir_list) >= AUTO_COLLAPSE_MIN_DIRS and len(existing) == 1:
            # Widen the existing entry rather than adding a second entry with /**,
            # which would overlap it and produce duplicate update PRs.
            target = existing[0]
            _assign_directories(target, ["/**"], force_list=True)
            groups = target.get("groups")
            if isinstance(groups, dict):
                for spec in groups.values():
                    if isinstance(spec, dict):
                        spec.setdefault("group-by", "dependency-name")
            ctx.fix(
                "WIDENED_ECOSYSTEM",
                "medium",
                f"Widen the existing `{eco}` update entry to `directories: ['/**']` so it also covers "
                f"{len(dir_list)} additional manifest directories.",
                ecosystem=eco,
                directory="/**",
            )
            continue
        auto_collapse = len(dir_list) >= AUTO_COLLAPSE_MIN_DIRS and eco not in ROOT_ONLY_ECOSYSTEMS and not existing
        if auto_collapse:
            entry = _build_new_entry(eco, ["/**"], force_list=True)
            message = (
                f"Add a `{eco}` update entry with `directories: ['/**']` covering {len(dir_list)} manifest directories "
                "(grouped across directories)."
            )
        else:
            entry = _build_new_entry(eco, dir_list)
            message = (
                f"Add a `{eco}` update entry covering {_preview_dirs(dir_list)} "
                "with the recommended schedule, cooldown, grouping and PR limit."
            )
        updates.append(entry)
        ctx.fix(
            "MISSING_ECOSYSTEM",
            "high",
            message,
            ecosystem=eco,
            directory=dir_list[0] if dir_list else "/",
        )
        _normalize_entry(_QuietCtx(policy, findings, changes), entry, multi_group)

    # ------------------------------------------------------- merge duplicate entries
    _merge_entries(ctx, updates)

    # -------------------------------------------------------- collapse directories
    if policy.collapse_dirs:
        _collapse_directories(ctx, updates)

    # ------------------------------------------------------------- unused entries
    for entry in updates:
        eco = str(entry.get("package-ecosystem") or "")
        if eco not in SUPPORTED_ECOSYSTEMS:
            continue
        glob_dirs = [d for d in cfg.entry_directories(entry) if cfg.is_glob(d)]
        non_glob = [d for d in cfg.entry_directories(entry) if not cfg.is_glob(d)]
        known_dirs = manifests.get(eco, set())
        if not non_glob:
            continue
        if eco not in manifests:
            ctx.note(
                "UNUSED_ECOSYSTEM",
                "info",
                f"No `{eco}` manifest found for {', '.join(non_glob)}; the entry may be stale or target another branch.",
                ecosystem=eco,
                directory=non_glob[0],
            )
            continue
        for directory in non_glob:
            if directory not in known_dirs:
                ctx.note(
                    "UNUSED_DIRECTORY",
                    "info",
                    f"No `{eco}` manifest found at `{directory}`.",
                    ecosystem=eco,
                    directory=directory,
                )

    if not manifests and data is not None and updates:
        ctx.note("NO_MANIFESTS", "info", "No dependency manifests found in this repository; update entries may be unnecessary.")

    return OptimizeResult(doc, findings, changes, created=created)


def _insert_top_level(doc: cfg.CommentedMap, key: str, value: object) -> None:
    """Insert a top-level key in GitHub's documented order (before `updates`)."""
    rebuilt = cfg.cmap()
    if "version" in doc:
        rebuilt["version"] = doc["version"]
    if key == "multi-ecosystem-groups":
        rebuilt[key] = value
        for existing_key, existing_value in doc.items():
            if existing_key in ("version", key):
                continue
            rebuilt[existing_key] = existing_value
    else:
        for existing_key, existing_value in doc.items():
            rebuilt[existing_key] = existing_value
        rebuilt[key] = value
    if doc.ca.comment:
        rebuilt.ca.comment = doc.ca.comment
    if doc.ca.end:
        rebuilt.ca.end = doc.ca.end
    doc.clear()
    doc.update(rebuilt)


def _build_multi_groups(policy: Policy) -> cfg.CommentedMap:
    meg = cfg.cmap()
    group = cfg.cmap()
    group["schedule"] = _default_schedule(policy)
    if policy.commit_prefix:
        group["commit-message"] = _default_commit_message(policy)
    if policy.labels:
        group["labels"] = cfg.cseq(list(policy.labels))
    if policy.assignees:
        group["assignees"] = cfg.cseq(list(policy.assignees))
    if policy.reviewers:
        group["reviewers"] = cfg.cseq(list(policy.reviewers))
    meg[policy.multi_ecosystem_group] = group
    return meg


def _build_new_entry(ecosystem: str, directories: list[str], *, force_list: bool = False) -> cfg.CommentedMap:
    """Create a minimal entry; _normalize_entry fills in the recommended settings."""
    entry = cfg.cmap()
    entry["package-ecosystem"] = ecosystem
    if len(directories) == 1 and not force_list:
        entry["directory"] = directories[0]
    elif directories:
        entry["directories"] = cfg.cseq(list(directories))
    else:
        entry["directory"] = "/"
    return entry


def _normalize_entry(ctx: _Ctx, entry: cfg.CommentedMap, multi_group: str | None) -> None:
    policy = ctx.policy
    eco = str(entry.get("package-ecosystem") or "").strip()
    known_eco = eco in SUPPORTED_ECOSYSTEMS

    if not known_eco:
        ctx.note(
            "UNKNOWN_ECOSYSTEM",
            "high",
            f"Unknown package-ecosystem `{eco}`; Dependabot will reject this entry.",
            ecosystem=eco or None,
            hint="See the supported package managers list in GitHub's dependabot.yml reference.",
        )
    entry["package-ecosystem"] = eco

    unknown = cfg.find_unknown_keys(entry, cfg.UPDATE_KEYS)
    if "multi-ecosystem-group" in entry:
        unknown = [k for k in unknown if k != "patterns"]
    for key in unknown:
        ctx.note("UNKNOWN_KEY", "medium", f"Unknown key `{key}` in the `{eco}` entry.", ecosystem=eco)

    # --- directories --------------------------------------------------------
    has_directory = "directory" in entry
    has_directories = "directories" in entry
    raw_dirs: list[str] = []
    if isinstance(entry.get("directory"), str):
        raw_dirs.append(entry["directory"])
    if isinstance(entry.get("directories"), (list, tuple)):
        raw_dirs.extend(str(item) for item in entry["directories"] if isinstance(item, str))
    normalized: list[str] = []
    for directory in raw_dirs:
        candidate = cfg.normalize_directory(directory)
        if candidate not in normalized:
            normalized.append(candidate)

    root_only_fix = known_eco and eco in ROOT_ONLY_ECOSYSTEMS and (normalized != ["/"] or raw_dirs != ["/"])
    needs_assign = False
    if not normalized:
        ctx.fix(
            "MISSING_DIRECTORY",
            "high",
            f"The `{eco}` entry has no directory; set to `/`.",
            ecosystem=eco,
        )
        normalized = ["/"]
        needs_assign = True
    elif root_only_fix:
        ctx.fix(
            "ROOT_ONLY_DIRECTORY",
            "medium",
            f"`{eco}` is scanned from the repository root; set `directory: /` instead of {raw_dirs}.",
            ecosystem=eco,
        )
        normalized = ["/"]
        needs_assign = True
    elif has_directory and has_directories:
        ctx.fix(
            "AMBIGUOUS_DIRECTORY",
            "high",
            f"The `{eco}` entry sets both `directory` and `directories`; merged into `directories`.",
            ecosystem=eco,
        )
        normalized = sorted(normalized)
        needs_assign = True
    elif normalized != raw_dirs:
        ctx.fix(
            "DIRECTORY_FORMAT",
            "low",
            f"Normalise directories on the `{eco}` entry to {', '.join(normalized)}.",
            ecosystem=eco,
        )
        needs_assign = True

    if needs_assign:
        _assign_directories(entry, normalized)

    in_multi_group = bool(multi_group) or bool(entry.get("multi-ecosystem-group"))
    if multi_group and entry.get("multi-ecosystem-group") != multi_group:
        _put(entry, "multi-ecosystem-group", multi_group)
        ctx.fix(
            "MULTI_ECOSYSTEM_GROUP_ASSIGN",
            "medium",
            f"Assign `{eco}` to multi-ecosystem group `{multi_group}`.",
            ecosystem=eco,
        )
        in_multi_group = True
    if entry.get("multi-ecosystem-group") and "patterns" not in entry:
        _put(entry, "patterns", cfg.cseq([_dq_star()]))
        ctx.fix(
            "MISSING_MULTI_GROUP_PATTERNS",
            "high",
            f"`patterns` is required when using multi-ecosystem-group; set to `['*']` for `{eco}`.",
            ecosystem=eco,
        )
        in_multi_group = True

    # --- schedule -----------------------------------------------------------
    schedule = entry.get("schedule")
    if not isinstance(schedule, dict):
        if schedule is not None:
            ctx.fix("INVALID_SCHEDULE", "high", f"`schedule` on `{eco}` must be a mapping.", ecosystem=eco)
        if not in_multi_group:
            _put(entry, "schedule", _default_schedule(policy))
            ctx.fix(
                "MISSING_SCHEDULE",
                "medium",
                f"Add a `{policy.interval}` schedule to the `{eco}` entry.",
                ecosystem=eco,
            )
    else:
        for key in cfg.find_unknown_keys(schedule, cfg.SCHEDULE_KEYS):
            ctx.note("UNKNOWN_KEY", "medium", f"Unknown schedule key `{key}` in the `{eco}` entry.", ecosystem=eco)
        interval = schedule.get("interval")
        if interval not in VALID_INTERVALS:
            ctx.fix(
                "INVALID_SCHEDULE_INTERVAL",
                "high",
                f"Invalid schedule interval {interval!r} on `{eco}`; set to `{policy.interval}`.",
                ecosystem=eco,
            )
            schedule["interval"] = policy.interval
            interval = policy.interval
        elif interval == "cron" and not schedule.get("cronjob"):
            ctx.fix(
                "MISSING_CRONJOB",
                "high",
                f"`interval: cron` on `{eco}` requires `cronjob`; switched to `{policy.interval}`.",
                ecosystem=eco,
            )
            schedule["interval"] = policy.interval
            interval = policy.interval
        elif policy.forced("interval") and interval != policy.interval:
            ctx.fix(
                "SCHEDULE_INTERVAL",
                "low",
                f"Change the `{eco}` schedule interval from `{interval}` to `{policy.interval}`.",
                ecosystem=eco,
            )
            schedule["interval"] = policy.interval
            interval = policy.interval

        if "day" in schedule and str(schedule.get("day")).lower() not in VALID_DAYS:
            ctx.fix(
                "INVALID_SCHEDULE_DAY",
                "medium",
                f"Invalid schedule day {schedule.get('day')!r} on `{eco}`; set to `monday`.",
                ecosystem=eco,
            )
            schedule["day"] = "monday"

        if interval == "weekly":
            if policy.schedule_day and (policy.forced("schedule_day") or "day" not in schedule):
                if schedule.get("day") != policy.schedule_day:
                    schedule["day"] = policy.schedule_day
                    ctx.fix(
                        "SCHEDULE_DAY",
                        "low",
                        f"Run the `{eco}` weekly check on {policy.schedule_day.capitalize()}.",
                        ecosystem=eco,
                    )
        elif "day" in schedule and interval != "weekly":
            ctx.note(
                "SCHEDULE_DAY_IGNORED",
                "low",
                f"`schedule.day` on `{eco}` only applies to weekly intervals.",
                ecosystem=eco,
            )

        if policy.schedule_time and (policy.forced("schedule_time") or "time" not in schedule):
            schedule["time"] = policy.schedule_time
            ctx.fix("SCHEDULE_TIME", "low", f"Set the `{eco}` schedule time to {policy.schedule_time}.")
        if policy.timezone and (policy.forced("timezone") or "timezone" not in schedule):
            schedule["timezone"] = policy.timezone
            ctx.fix("SCHEDULE_TIMEZONE", "low", f"Set the `{eco}` schedule timezone to {policy.timezone}.")

    # --- open-pull-requests-limit ------------------------------------------
    limit = entry.get("open-pull-requests-limit")
    if limit is None:
        _put(entry, "open-pull-requests-limit", policy.open_pr_limit)
        ctx.fix(
            "MISSING_PR_LIMIT",
            "medium",
            f"Set `open-pull-requests-limit: {policy.open_pr_limit}` on `{eco}` to cap update PR noise.",
            ecosystem=eco,
        )
    elif isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        _put(entry, "open-pull-requests-limit", policy.open_pr_limit)
        ctx.fix(
            "INVALID_PR_LIMIT",
            "medium",
            f"Invalid `open-pull-requests-limit` {limit!r} on `{eco}`; set to {policy.open_pr_limit}.",
            ecosystem=eco,
        )
    elif limit > policy.max_pr_limit:
        ctx.fix(
            "HIGH_PR_LIMIT",
            "medium",
            f"Lower `open-pull-requests-limit` on `{eco}` from {limit} to {policy.open_pr_limit}.",
            ecosystem=eco,
        )
        _put(entry, "open-pull-requests-limit", policy.open_pr_limit)
    elif policy.forced("open_pr_limit") and limit not in (0, policy.open_pr_limit):
        ctx.fix(
            "PR_LIMIT",
            "low",
            f"Set `open-pull-requests-limit` on `{eco}` to {policy.open_pr_limit} (was {limit}).",
            ecosystem=eco,
        )
        _put(entry, "open-pull-requests-limit", policy.open_pr_limit)

    # --- groups -------------------------------------------------------------
    groups = entry.get("groups")
    if groups is not None and not isinstance(groups, dict):
        ctx.fix("INVALID_GROUPS", "high", f"`groups` on `{eco}` must be a mapping; reset.", ecosystem=eco)
        _put(entry, "groups", cfg.cmap())
        groups = entry["groups"]
    multiple_dirs = len(cfg.entry_directories(entry)) > 1 or any(cfg.is_glob(d) for d in cfg.entry_directories(entry))
    if policy.group_minor_patch:
        if not groups:
            _put(entry, "groups", _default_groups(policy, group_by=multiple_dirs))
            groups = entry["groups"]
            ctx.fix(
                "MISSING_GROUPS",
                "medium",
                f"Add a `{GROUP_MINOR_PATCH}` group on `{eco}` so minor and patch updates land in one PR.",
                ecosystem=eco,
            )
        elif policy.force_group and not _group_covers(groups, ("minor", "patch")):
            group = cfg.cmap()
            group["patterns"] = cfg.cseq([_dq_star()])
            group["update-types"] = cfg.cseq(["minor", "patch"])
            if multiple_dirs:
                group["group-by"] = "dependency-name"
            groups[GROUP_MINOR_PATCH] = group
            ctx.fix(
                "MISSING_MINOR_PATCH_GROUP",
                "low",
                f"Add a `{GROUP_MINOR_PATCH}` group on `{eco}` alongside the existing custom groups.",
                ecosystem=eco,
            )
    if policy.group_majors and isinstance(entry.get("groups"), dict) and not _group_covers(entry["groups"], ("major",)):
        group = cfg.cmap()
        group["patterns"] = cfg.cseq([_dq_star()])
        group["update-types"] = cfg.cseq(["major"])
        if multiple_dirs:
            group["group-by"] = "dependency-name"
        entry["groups"][GROUP_MAJOR] = group
        ctx.fix(
            "MISSING_MAJOR_GROUP",
            "low",
            f"Add a `{GROUP_MAJOR}` group on `{eco}` so breaking bumps are batched into one PR.",
            ecosystem=eco,
        )
    if policy.group_majors and entry.get("groups") is None and not policy.group_minor_patch:
        _put(entry, "groups", _default_groups(policy, group_by=multiple_dirs))
        ctx.fix("MISSING_MAJOR_GROUP", "low", f"Add a `{GROUP_MAJOR}` group on `{eco}`.", ecosystem=eco)

    if isinstance(entry.get("groups"), dict):
        for name, spec in entry["groups"].items():
            if not isinstance(spec, dict):
                ctx.note("INVALID_GROUP", "medium", f"Group `{name}` on `{eco}` must be a mapping.", ecosystem=eco)
                continue
            for key in cfg.find_unknown_keys(spec, cfg.GROUP_KEYS):
                ctx.note("UNKNOWN_KEY", "medium", f"Unknown group key `{key}` in group `{name}` on `{eco}`.", ecosystem=eco)

    # --- cooldown -----------------------------------------------------------
    if policy.cooldown and policy.cooldown_days > 0:
        cooldown = entry.get("cooldown")
        if not isinstance(cooldown, dict) or not cooldown:
            if cooldown is not None and not isinstance(cooldown, dict):
                ctx.fix("INVALID_COOLDOWN", "medium", f"`cooldown` on `{eco}` must be a mapping.", ecosystem=eco)
            _put(entry, "cooldown", _default_cooldown(eco if known_eco else "", policy))
            ctx.fix(
                "NO_COOLDOWN",
                "medium",
                f"Add a cooldown on `{eco}` (default {policy.cooldown_days} days; majors 30) to avoid fresh-release churn.",
                ecosystem=eco,
            )
        else:
            for key in cfg.find_unknown_keys(cooldown, cfg.COOLDOWN_KEYS):
                ctx.note("UNKNOWN_KEY", "medium", f"Unknown cooldown key `{key}` in the `{eco}` entry.", ecosystem=eco)
            if policy.forced("cooldown_days") and cooldown.get("default-days") != policy.cooldown_days:
                ctx.fix(
                    "COOLDOWN_DAYS",
                    "low",
                    f"Set `cooldown.default-days` on `{eco}` to {policy.cooldown_days} (was {cooldown.get('default-days')}).",
                    ecosystem=eco,
                )
                cooldown["default-days"] = policy.cooldown_days

    # --- commit message -----------------------------------------------------
    if policy.commit_prefix:
        commit = entry.get("commit-message")
        if commit is None:
            _put(entry, "commit-message", _default_commit_message(policy))
            ctx.fix(
                "MISSING_COMMIT_PREFIX",
                "low",
                f"Set `commit-message` on `{eco}` to `{policy.commit_prefix}`"
                + (" with `include: scope`" if policy.commit_include_scope else "")
                + " for consistent, conventional PR titles.",
                ecosystem=eco,
            )
        elif not isinstance(commit, dict):
            ctx.fix("INVALID_COMMIT_MESSAGE", "medium", f"`commit-message` on `{eco}` must be a mapping; reset.", ecosystem=eco)
            _put(entry, "commit-message", _default_commit_message(policy))
        else:
            for key in cfg.find_unknown_keys(commit, cfg.COMMIT_MESSAGE_KEYS):
                ctx.note("UNKNOWN_KEY", "medium", f"Unknown commit-message key `{key}` in the `{eco}` entry.", ecosystem=eco)
            if policy.forced("commit_prefix") and commit.get("prefix") != policy.commit_prefix:
                commit["prefix"] = policy.commit_prefix
                ctx.fix("COMMIT_PREFIX", "low", f"Set `commit-message.prefix` on `{eco}` to `{policy.commit_prefix}`.", ecosystem=eco)
            prefix_text = str(commit.get("prefix") or "")
            scope_ok = "(" in prefix_text  # prefix already carries its own scope, e.g. deps(docker)
            if policy.commit_include_scope and not scope_ok and (policy.forced("commit_prefix") or "include" not in commit):
                if commit.get("include") != "scope":
                    commit["include"] = "scope"
                    ctx.fix("COMMIT_INCLUDE_SCOPE", "low", f"Add `include: scope` to `commit-message` on `{eco}`.", ecosystem=eco)

    # --- labels / reviewers / assignees ------------------------------------
    for key, values in (("labels", policy.labels), ("assignees", policy.assignees), ("reviewers", policy.reviewers)):
        if not values:
            continue
        existing = entry.get(key)
        if existing is None:
            _put(entry, key, cfg.cseq(list(values)))
            ctx.fix(f"MISSING_{key.upper()}", "low", f"Add {key} {list(values)} to the `{eco}` entry.", ecosystem=eco)
        elif policy.forced(key) and isinstance(existing, (list, tuple)):
            current = [str(item) for item in existing]
            merged = current + [v for v in values if v not in current]
            if merged != current:
                entry[key] = cfg.cseq(merged)
                ctx.fix(f"{key.upper()}_MERGED", "low", f"Add {list(values)} to {key} on `{eco}`.", ecosystem=eco)

    # --- ignore majors ------------------------------------------------------
    if policy.ignore_majors:
        ignore = entry.get("ignore")
        if ignore is None:
            rule = cfg.cmap()
            rule["dependency-name"] = _dq_star()
            rule["update-types"] = cfg.cseq(list(IGNORE_MAJOR_TYPES))
            _put(entry, "ignore", cfg.cseq([rule]))
            ctx.fix(
                "MISSING_IGNORE_MAJOR",
                "low",
                f"Ignore major version updates on `{eco}` until they are handled deliberately.",
                ecosystem=eco,
            )
        elif isinstance(ignore, list):
            covered = False
            for rule in ignore:
                if not isinstance(rule, dict):
                    continue
                types = rule.get("update-types") or []
                if str(rule.get("dependency-name")) == "*" and "version-update:semver-major" in [str(t) for t in types]:
                    covered = True
                    break
            if not covered:
                rule = cfg.cmap()
                rule["dependency-name"] = _dq_star()
                rule["update-types"] = cfg.cseq(list(IGNORE_MAJOR_TYPES))
                ignore.append(rule)
                ctx.fix("MISSING_IGNORE_MAJOR", "low", f"Ignore major version updates on `{eco}`.", ecosystem=eco)
        elif ignore is not None:
            ctx.note("INVALID_IGNORE", "medium", f"`ignore` on `{eco}` must be a list.", ecosystem=eco)

    # --- versioning strategy ------------------------------------------------
    if policy.versioning_strategy:
        current = entry.get("versioning-strategy")
        if current is None:
            _put(entry, "versioning-strategy", policy.versioning_strategy)
            ctx.fix(
                "MISSING_VERSIONING_STRATEGY",
                "low",
                f"Set `versioning-strategy: {policy.versioning_strategy}` on `{eco}`.",
                ecosystem=eco,
            )
        elif current not in VALID_VERSIONING_STRATEGIES:
            ctx.fix(
                "INVALID_VERSIONING_STRATEGY",
                "medium",
                f"Invalid versioning-strategy {current!r} on `{eco}`; set to `{policy.versioning_strategy}`.",
                ecosystem=eco,
            )
            _put(entry, "versioning-strategy", policy.versioning_strategy)
        elif policy.forced("versioning_strategy") and current != policy.versioning_strategy:
            _put(entry, "versioning-strategy", policy.versioning_strategy)
            ctx.fix("VERSIONING_STRATEGY", "low", f"Set `versioning-strategy` on `{eco}` to `{policy.versioning_strategy}`.", ecosystem=eco)

    # --- target branch ------------------------------------------------------
    if policy.target_branch:
        current = entry.get("target-branch")
        if current is None:
            _put(entry, "target-branch", policy.target_branch)
            ctx.fix("MISSING_TARGET_BRANCH", "low", f"Set `target-branch: {policy.target_branch}` on `{eco}`.", ecosystem=eco)
        elif policy.forced("target_branch") and current != policy.target_branch:
            _put(entry, "target-branch", policy.target_branch)
            ctx.fix("TARGET_BRANCH", "low", f"Set `target-branch` on `{eco}` to `{policy.target_branch}`.", ecosystem=eco)


def _merge_entries(ctx: _Ctx, updates: list) -> None:
    """Merge entries that differ only by directory (same ecosystem + options)."""
    buckets: dict[tuple[str, str], list[cfg.CommentedMap]] = {}
    for entry in updates:
        eco = str(entry.get("package-ecosystem") or "")
        signature = cfg.dump_config(
            cfg.cmap({k: v for k, v in entry.items() if k not in ("package-ecosystem", *DIR_KEYS)})
        )
        buckets.setdefault((eco, signature), []).append(entry)

    for (eco, _), entries in buckets.items():
        if len(entries) < 2:
            continue
        if any(_has_glob_dirs(entry) for entry in entries):
            continue
        merged_dirs: list[str] = []
        for entry in entries:
            for directory in cfg.entry_directories(entry):
                if directory not in merged_dirs:
                    merged_dirs.append(directory)
        first = entries[0]
        exact_duplicate = len({tuple(cfg.entry_directories(e)) for e in entries}) == 1
        for entry in entries[1:]:
            updates.remove(entry)
        _assign_directories(first, sorted(merged_dirs))
        if len(merged_dirs) > 1 and isinstance(first.get("groups"), dict):
            for spec in first["groups"].values():
                if isinstance(spec, dict):
                    spec.setdefault("group-by", "dependency-name")
        code = "DUPLICATE_ENTRY" if exact_duplicate else "MERGEABLE_ENTRIES"
        severity = "medium" if exact_duplicate else "low"
        ctx.fix(
            code,
            severity,
            f"Merge {len(entries)} identical `{eco}` entries into one entry with directories: {', '.join(sorted(merged_dirs))}.",
            ecosystem=eco,
            directory=sorted(merged_dirs)[0],
        )


def _collapse_directories(ctx: _Ctx, updates: list) -> None:
    """Replace long directory lists with a single recursive glob."""
    policy = ctx.policy
    for entry in updates:
        dirs = cfg.entry_directories(entry)
        if any(cfg.is_glob(d) for d in dirs) or len(dirs) < policy.collapse_threshold:
            continue
        eco = str(entry.get("package-ecosystem") or "")
        if eco in ROOT_ONLY_ECOSYSTEMS:
            continue
        _assign_directories(entry, ["/**"], force_list=True)
        groups = entry.get("groups")
        if isinstance(groups, dict):
            for spec in groups.values():
                if isinstance(spec, dict) and "group-by" not in spec:
                    spec["group-by"] = "dependency-name"
        ctx.fix(
            "COLLAPSED_DIRECTORIES",
            "low",
            f"Collapse {len(dirs)} `{eco}` directories into `directories: ['/**']` (with `group-by: dependency-name`).",
            ecosystem=eco,
            directory="/**",
        )


def optimize_text(
    text: str | None,
    manifests: dict[str, set[str]],
    policy: Policy,
) -> tuple[OptimizeResult, str, str | None]:
    """Convenience wrapper: parse text, optimize, and serialise.

    Returns ``(result, new_text, original_text)``.  When the input text cannot
    be parsed a ``ConfigError`` is raised.
    """
    original = text if text is not None else ""
    data = cfg.load_config(text)
    result = optimize(data, manifests, policy)
    header = None
    if result.created:
        header = (
            "# Dependabot configuration — generated by dependabot-maintainer\n"
            "# Docs: https://docs.github.com/code-security/dependabot/dependabot-options-reference"
        )
    new_text = cfg.dump_config(result.data, header=header) if result.data is not None else ""
    return result, new_text, original
