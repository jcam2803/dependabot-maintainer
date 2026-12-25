"""Manifest detection: map repository files to Dependabot ecosystems and directories."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Iterable

#: Ecosystems accepted in ``package-ecosystem`` (per GitHub's options reference).
SUPPORTED_ECOSYSTEMS: frozenset[str] = frozenset(
    {
        "apm",
        "bazel",
        "bun",
        "bundler",
        "cargo",
        "composer",
        "conda",
        "deno",
        "devcontainers",
        "docker",
        "docker-compose",
        "dotnet-sdk",
        "elm",
        "gitsubmodule",
        "github-actions",
        "gomod",
        "gradle",
        "helm",
        "julia",
        "maven",
        "mix",
        "nix",
        "npm",
        "nuget",
        "opentofu",
        "pip",
        "pre-commit",
        "pub",
        "rust-toolchain",
        "sbt",
        "swift",
        "terraform",
        "uv",
        "vcpkg",
    }
)

#: Ecosystems whose cooldown supports ``semver-*-days`` (per GitHub's table).
COOLDOWN_SEMVER_ECOSYSTEMS: frozenset[str] = frozenset(
    {
        "apm",
        "bun",
        "bundler",
        "cargo",
        "composer",
        "conda",
        "deno",
        "dotnet-sdk",
        "elm",
        "gomod",
        "gradle",
        "julia",
        "maven",
        "mix",
        "npm",
        "nuget",
        "pip",
        "pub",
        "rust-toolchain",
        "sbt",
        "swift",
        "uv",
    }
)

#: Ecosystems that Dependabot always scans from the repository root.
ROOT_ONLY_ECOSYSTEMS: frozenset[str] = frozenset({"github-actions", "devcontainers"})

#: Directories that never hold first-party manifests worth tracking.
IGNORED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".terraform",
        "site-packages",
        ".idea",
        ".vscode",
    }
)

#: Directory names skipped as vendored/third-party copies.
VENDORED_DIRS: frozenset[str] = frozenset({"vendor", "third_party", "third-party", "bower_components"})

_DOCKER_EXACT = {"dockerfile", "containerfile"}
_COMPOSE_PREFIXES = ("docker-compose", "compose")


def _norm_dir(path: PurePosixPath) -> str:
    parent = path.parent.as_posix()
    return "/" if parent in ("", ".") else "/" + parent.strip("/")


def _is_ignored(path: PurePosixPath) -> bool:
    dirs = path.parts[:-1]
    return any(part in IGNORED_DIRS for part in dirs)


def _is_vendored(path: PurePosixPath) -> bool:
    return any(part in VENDORED_DIRS for part in path.parts[:-1])


def _looks_like_compose(name: str) -> bool:
    if not name.endswith((".yml", ".yaml")):
        return False
    stem = name.rsplit(".", 1)[0]
    if stem in ("docker-compose", "compose"):
        return True
    return any(stem.startswith(prefix + ".") for prefix in _COMPOSE_PREFIXES) or stem in (
        "docker-compose.override",
        "compose.override",
    )


def _looks_like_requirements(name: str) -> bool:
    lower = name.lower()
    return lower.startswith("requirements") and lower.endswith(".txt")


def classify_path(path: PurePosixPath, siblings: frozenset[str] | None = None) -> str | None:
    """Return the Dependabot ecosystem for a single repo-relative file path.

    ``siblings`` is the set of file names in the same directory, used to
    disambiguate lock-file driven ecosystems (uv vs pip, bun vs npm).
    """
    if _is_ignored(path) or _is_vendored(path):
        return None

    parts = path.parts
    name = path.name
    lower = name.lower()
    siblings = siblings or frozenset()

    # --- Repository-root / workflow special cases -------------------------
    if len(parts) >= 3 and parts[0] == ".github" and parts[1] == "workflows":
        if lower.endswith((".yml", ".yaml")):
            return "github-actions"
        return None
    if len(parts) == 1 and lower in ("action.yml", "action.yaml"):
        return "github-actions"
    if lower == ".devcontainer.json":
        return "devcontainers"
    if len(parts) >= 2 and parts[0] == ".devcontainer" and lower == "devcontainer.json":
        return "devcontainers"
    if lower == ".pre-commit-config.yaml":
        return "pre-commit"

    # --- JavaScript / TypeScript -----------------------------------------
    if lower == "package.json":
        if "bun.lock" in siblings or "bun.lockb" in siblings:
            return "bun"
        return "npm"

    # --- Python ------------------------------------------------------------
    if lower == "uv.lock":
        return "uv"
    if lower == "pyproject.toml":
        if "uv.lock" in siblings:
            return "uv"
        return "pip"
    if lower in ("pipfile", "setup.py", "setup.cfg"):
        return "pip"
    if _looks_like_requirements(name):
        return "pip"
    if path.parent.name == "requirements" and lower.endswith(".txt"):
        return "pip"

    # --- Containers --------------------------------------------------------
    if lower in _DOCKER_EXACT or lower.startswith("dockerfile.") or lower.endswith(".dockerfile"):
        return "docker"
    if _looks_like_compose(name):
        return "docker-compose"

    # --- Other package managers -------------------------------------------
    simple = {
        "go.mod": "gomod",
        "cargo.toml": "cargo",
        "rust-toolchain.toml": "rust-toolchain",
        "rust-toolchain": "rust-toolchain",
        "gemfile": "bundler",
        "composer.json": "composer",
        "pom.xml": "maven",
        "build.gradle": "gradle",
        "build.gradle.kts": "gradle",
        "settings.gradle": "gradle",
        "settings.gradle.kts": "gradle",
        "directory.packages.props": "nuget",
        "packages.config": "nuget",
        "pubspec.yaml": "pub",
        "mix.exs": "mix",
        "package.swift": "swift",
        ".gitmodules": "gitsubmodule",
        "chart.yaml": "helm",
        "elm.json": "elm",
        "deno.json": "deno",
        "deno.jsonc": "deno",
        "deno.lock": "deno",
        "build.sbt": "sbt",
        "vcpkg.json": "vcpkg",
        "flake.lock": "nix",
        "module.bazel": "bazel",
        "global.json": "dotnet-sdk",
        "opentofu.lock": "opentofu",
    }
    if lower in simple:
        return simple[lower]

    if lower == "libs.versions.toml" and path.parent.name in ("gradle",):
        return "gradle"

    if lower.endswith((".csproj", ".fsproj", ".vbproj", ".sln")):
        return "nuget"
    if lower.endswith(".tf"):
        return "terraform"

    return None


def detect_manifests(paths: Iterable[str]) -> dict[str, set[str]]:
    """Map ecosystem -> set of Dependabot directories that contain manifests."""
    normalized: list[PurePosixPath] = []
    for raw in paths:
        value = raw.strip().replace("\\", "/")
        if not value:
            continue
        while value.startswith("./"):
            value = value[2:]
        value = value.lstrip("/")
        if not value or value.endswith("/"):
            continue
        normalized.append(PurePosixPath(value))
    siblings_by_dir: dict[str, set[str]] = {}
    for path in normalized:
        siblings_by_dir.setdefault(str(path.parent), set()).add(path.name.lower())

    found: dict[str, set[str]] = {}
    for path in normalized:
        eco = classify_path(path, frozenset(siblings_by_dir.get(str(path.parent), ())))
        if eco is None:
            continue
        directory = "/" if eco in ROOT_ONLY_ECOSYSTEMS else _norm_dir(path)
        # Gradle version catalogs live in <build>/gradle/libs.versions.toml
        if eco == "gradle" and path.name.lower() == "libs.versions.toml" and path.parent.name == "gradle":
            directory = _norm_dir(path.parent)
        found.setdefault(eco, set()).add(directory)

    # A pyproject.toml handled by uv should not also be reported as pip.
    if "uv" in found:
        for directory in found["uv"]:
            pip_dirs = found.get("pip")
            if pip_dirs and directory in pip_dirs:
                if not _pip_only_manifest_in_dir(normalized, directory):
                    pip_dirs.discard(directory)
                if not pip_dirs:
                    found.pop("pip", None)

    return {eco: dirs for eco, dirs in sorted(found.items())}


def _pip_only_manifest_in_dir(paths: list[PurePosixPath], directory: str) -> bool:
    for path in paths:
        if _norm_dir(path) != directory:
            continue
        lower = path.name.lower()
        if lower in ("pipfile", "setup.py", "setup.cfg") or _looks_like_requirements(path.name):
            return True
    return False


def manifest_summary(manifests: dict[str, set[str]]) -> str:
    parts = []
    for eco, dirs in sorted(manifests.items()):
        parts.append(f"{eco} ({', '.join(sorted(dirs))})")
    return "; ".join(parts) if parts else "none"
