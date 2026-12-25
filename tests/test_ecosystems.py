from dependabot_maintainer.ecosystems import (
    COOLDOWN_SEMVER_ECOSYSTEMS,
    detect_manifests,
    manifest_summary,
)


def test_root_package_json_is_npm_at_root():
    assert detect_manifests(["package.json"]) == {"npm": {"/"}}


def test_nested_manifests_get_nested_directories():
    found = detect_manifests(["package.json", "web/package.json", "services/api/pyproject.toml"])
    assert found["npm"] == {"/", "/web"}
    assert found["pip"] == {"/services/api"}


def test_github_actions_and_devcontainers_are_root_only():
    found = detect_manifests(
        [
            ".github/workflows/ci.yml",
            ".github/workflows/release.yaml",
            "action.yml",
            ".devcontainer/devcontainer.json",
        ]
    )
    assert found == {"github-actions": {"/"}, "devcontainers": {"/"}}


def test_github_actions_ignores_non_workflow_yaml():
    found = detect_manifests([".github/ISSUE_TEMPLATE/bug.yml", ".github/workflows/nested/ci.yml"])
    # nested file inside .github/workflows still counts; the issue template does not
    assert found == {"github-actions": {"/"}}


def test_docker_and_compose_are_separate_ecosystems():
    found = detect_manifests(["Dockerfile", "docker-compose.yml", "services/api/Dockerfile.prod", "deploy/compose.override.yaml"])
    assert found["docker"] == {"/", "/services/api"}
    assert found["docker-compose"] == {"/", "/deploy"}


def test_python_uv_lock_wins_over_pyproject():
    assert detect_manifests(["pyproject.toml", "uv.lock"]) == {"uv": {"/"}}


def test_python_uv_and_pip_when_requirements_present():
    found = detect_manifests(["pyproject.toml", "uv.lock", "requirements.txt"])
    assert found == {"uv": {"/"}, "pip": {"/"}}


def test_python_pip_variants():
    found = detect_manifests(["Pipfile", "requirements-dev.txt", "requirements/base.txt"])
    assert found == {"pip": {"/", "/requirements"}}


def test_bun_wins_over_npm_in_same_directory():
    assert detect_manifests(["package.json", "bun.lock"]) == {"bun": {"/"}}
    assert detect_manifests(["package.json", "apps/web/package.json", "apps/web/bun.lockb"]) == {
        "npm": {"/"},
        "bun": {"/apps/web"},
    }


def test_vendored_and_ignored_directories_are_skipped():
    files = [
        "node_modules/foo/package.json",
        ".venv/lib/python3.12/site-packages/bar/requirements.txt",
        "vendor/lib/go.mod",
        "third_party/Cargo.toml",
        "app/package.json",
    ]
    assert detect_manifests(files) == {"npm": {"/app"}}


def test_common_ecosystems_are_detected():
    files = [
        "go.mod",
        "Cargo.toml",
        "Gemfile",
        "composer.json",
        "pom.xml",
        "build.gradle.kts",
        "src/App.csproj",
        "pubspec.yaml",
        "mix.exs",
        "Package.swift",
        "main.tf",
        "infra/main.tf",
        "Chart.yaml",
        "elm.json",
        "deno.json",
        ".pre-commit-config.yaml",
        "build.sbt",
        "vcpkg.json",
        "global.json",
        "Directory.Packages.props",
        "flake.lock",
        "MODULE.bazel",
        "rust-toolchain.toml",
        ".gitmodules",
        "gradle/libs.versions.toml",
        "infra/opentofu.lock",
    ]
    found = detect_manifests(files)
    assert found["gomod"] == {"/"}
    assert found["cargo"] == {"/"}
    assert found["bundler"] == {"/"}
    assert found["composer"] == {"/"}
    assert found["maven"] == {"/"}
    assert found["gradle"] == {"/"}
    assert found["nuget"] == {"/", "/src"}
    assert found["pub"] == {"/"}
    assert found["mix"] == {"/"}
    assert found["swift"] == {"/"}
    assert found["terraform"] == {"/", "/infra"}
    assert found["helm"] == {"/"}
    assert found["elm"] == {"/"}
    assert found["deno"] == {"/"}
    assert found["pre-commit"] == {"/"}
    assert found["sbt"] == {"/"}
    assert found["vcpkg"] == {"/"}
    assert found["dotnet-sdk"] == {"/"}
    assert found["nix"] == {"/"}
    assert found["bazel"] == {"/"}
    assert found["rust-toolchain"] == {"/"}
    assert found["gitsubmodule"] == {"/"}
    assert found["opentofu"] == {"/infra"}


def test_leading_dot_slash_and_backslashes_are_normalised():
    found = detect_manifests(["./.github/workflows/ci.yml", "web\\package.json"])
    assert found == {"github-actions": {"/"}, "npm": {"/web"}}


def test_no_manifests():
    assert detect_manifests(["README.md", "src/index.ts"]) == {}
    assert manifest_summary({}) == "none"


def test_cooldown_semver_set_excludes_unsupported_ecosystems():
    for eco in ("docker", "docker-compose", "github-actions", "terraform", "helm", "devcontainers"):
        assert eco not in COOLDOWN_SEMVER_ECOSYSTEMS
    for eco in ("npm", "pip", "cargo", "gomod", "bundler", "uv"):
        assert eco in COOLDOWN_SEMVER_ECOSYSTEMS
