"""Loading, normalising, validating and serialising ``dependabot.yml`` files."""

from __future__ import annotations

import io
from fnmatch import fnmatchcase
from functools import lru_cache
from pathlib import PurePosixPath

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.error import YAMLError

CONFIG_PATHS: tuple[str, str] = (".github/dependabot.yml", ".github/dependabot.yaml")
PRIMARY_CONFIG_PATH = CONFIG_PATHS[0]

TOP_LEVEL_KEYS = frozenset({"version", "updates", "registries", "multi-ecosystem-groups", "enable-beta-ecosystems"})

UPDATE_KEYS = frozenset(
    {
        "package-ecosystem",
        "directory",
        "directories",
        "schedule",
        "allow",
        "assignees",
        "reviewers",
        "labels",
        "milestone",
        "commit-message",
        "groups",
        "ignore",
        "open-pull-requests-limit",
        "registries",
        "vendor",
        "target-branch",
        "versioning-strategy",
        "pull-request-branch-name",
        "cooldown",
        "multi-ecosystem-group",
        "patterns",
        "exclude-paths",
        "insecure-external-code-execution",
        "rebase-strategy",
        "enable-beta-ecosystems",
    }
)

SCHEDULE_KEYS = frozenset({"interval", "day", "time", "timezone", "cronjob"})
COOLDOWN_KEYS = frozenset({"default-days", "semver-major-days", "semver-minor-days", "semver-patch-days", "include", "exclude"})
GROUP_KEYS = frozenset({"applies-to", "dependency-type", "exclude-patterns", "group-by", "patterns", "update-types"})
COMMIT_MESSAGE_KEYS = frozenset({"prefix", "prefix-development", "include"})
IGNORE_KEYS = frozenset({"dependency-name", "versions", "update-types"})
MULTI_ECOSYSTEM_GROUP_KEYS = frozenset({"schedule", "assignees", "reviewers", "labels", "milestone", "commit-message", "groups"})


class ConfigError(ValueError):
    """Raised when a dependabot config cannot be parsed or is structurally invalid."""


def make_yaml() -> YAML:
    yaml = YAML(typ="rt")
    yaml.preserve_quotes = True
    yaml.width = 4096
    yaml.allow_unicode = True
    yaml.indent(mapping=2, sequence=4, offset=2)
    return yaml


def load_config(text: str | None) -> CommentedMap | None:
    """Parse YAML text into a round-trip CommentedMap (``None`` when empty)."""
    if text is None or not text.strip():
        return None
    yaml = make_yaml()
    try:
        data = yaml.load(text)
    except YAMLError as exc:  # pragma: no cover - message quality matters
        raise ConfigError(f"invalid YAML: {exc}") from exc
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ConfigError("top level of dependabot.yml must be a mapping")
    return data


def dump_config(data: dict | None, header: str | None = None) -> str:
    if data is None:
        return ""
    yaml = make_yaml()
    stream = io.StringIO()
    yaml.dump(data, stream)
    text = stream.getvalue()
    if header:
        text = header.rstrip("\n") + "\n" + text
    return text


def cmap(value: dict | None = None) -> CommentedMap:
    out = CommentedMap()
    if value:
        for key, val in value.items():
            out[key] = val
    return out


def cseq(values=()) -> CommentedSeq:
    return CommentedSeq(values)


def normalize_directory(value: str) -> str:
    value = str(value or "").strip().replace("\\", "/")
    if value in ("", ".", "/"):
        return "/"
    value = "/" + value.strip("/")
    return value or "/"


def entry_directories(entry: dict) -> list[str]:
    """Return the normalised directories configured on an update entry."""
    dirs: list[str] = []
    if "directory" in entry and isinstance(entry["directory"], str):
        dirs.append(normalize_directory(entry["directory"]))
    if "directories" in entry and isinstance(entry["directories"], (list, tuple, CommentedSeq)):
        for item in entry["directories"]:
            if isinstance(item, str):
                candidate = normalize_directory(item)
                if candidate not in dirs:
                    dirs.append(candidate)
    return dirs


def is_glob(pattern: str) -> bool:
    return any(ch in pattern for ch in "*?[")


def _split_dir(path: str) -> tuple[str, ...]:
    return tuple(seg for seg in normalize_directory(path).split("/") if seg)


@lru_cache(maxsize=4096)
def _glob_match(pattern: tuple[str, ...], target: tuple[str, ...]) -> bool:
    if not pattern:
        return not target
    head, rest = pattern[0], pattern[1:]
    if head == "**":
        if _glob_match(rest, target):
            return True
        return bool(target) and _glob_match(pattern, target[1:])
    if not target:
        return False
    if fnmatchcase(target[0], head):
        return _glob_match(rest, target[1:])
    return False


def dir_matches(pattern: str, directory: str) -> bool:
    """True when ``directory`` is covered by a configured directory/glob."""
    pat = normalize_directory(pattern)
    directory = normalize_directory(directory)
    if pat == directory:
        return True
    if not is_glob(pat):
        return False
    return _glob_match(_split_dir(pat), _split_dir(directory))


def entry_covers(entry: dict, ecosystem: str, directory: str) -> bool:
    if entry.get("package-ecosystem") != ecosystem:
        return False
    for pattern in entry_directories(entry):
        if is_glob(pattern):
            if dir_matches(pattern, directory):
                return True
        elif normalize_directory(pattern) == normalize_directory(directory):
            return True
    return False


def find_unknown_keys(entry: dict, allowed: frozenset[str]) -> list[str]:
    return sorted(str(key) for key in entry.keys() if str(key) not in allowed)


def file_posix(path: PurePosixPath) -> str:
    return path.as_posix()
