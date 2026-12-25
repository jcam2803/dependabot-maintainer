# dependabot-maintainer

Audit, optimize and maintain GitHub Dependabot configurations — locally or across every repository in a GitHub org — and open a pull request with the fix.

It knows which manifests exist in a repository, what a good `dependabot.yml` looks like according to GitHub's options reference, and how to apply the recommended settings without clobbering the choices you made on purpose.

```
$ dependabot-maintainer check --repo acme/app

● acme/app — issues found (.github/dependabot.yml)
  high     MISSING_ECOSYSTEM [pip /api] — Add a `pip` update entry covering /api with the recommended schedule, cooldown, grouping and PR limit. (fix)
  medium   MISSING_GROUPS [npm] — Add a `minor-and-patch` group on `npm` so minor and patch updates land in one PR. (fix)
  medium   NO_COOLDOWN [npm] — Add a cooldown on `npm` (default 7 days; majors 30) to avoid fresh-release churn. (fix)
  low      MERGEABLE_ENTRIES [npm /] — Merge 2 identical `npm` entries into one entry with directories: /, /web. (fix)

1 repository: 0 clean, 1 with findings, 1 failing (>= medium), 0 errors
```

```
$ dependabot-maintainer fix --repo acme/app --pr

● acme/app — PR created (.github/dependabot.yml) https://github.com/acme/app/pull/42
```

## What it does

**Detect** — walks the repository tree and maps every manifest to its Dependabot ecosystem and directory (`npm`, `pip`, `uv`, `bun`, `docker`, `docker-compose`, `github-actions`, `gomod`, `cargo`, `bundler`, `composer`, `maven`, `gradle`, `nuget`, `pub`, `mix`, `swift`, `terraform`, `helm`, `devcontainers`, `gitsubmodule`, `deno`, `pre-commit`, `nix`, `bazel`, `sbt`, `vcpkg`, `dotnet-sdk`, `rust-toolchain`, `elm`, `opentofu`, …). Vendored/ignored directories (`node_modules`, `.venv`, `vendor`, `third_party`) are skipped.

**Audit** — checks the config against the documented schema and recommended practices. Every rule has a code, a severity and an explanation (`dependabot-maintainer rules`).

**Fix** — rewrites the config to the recommended state, preserving comments, key order, custom groups, existing cooldowns, custom commit prefixes, ignore rules and `target-branch`. Existing values are only overridden when you pass the matching flag explicitly.

Default-on optimizations:

| Area | What gets added / repaired |
|---|---|
| Coverage | Missing ecosystems + directories added for every detected manifest. Monorepos with 6+ directories for one ecosystem collapse to `directories: ["/**"]` with `group-by: dependency-name`. |
| Noise | `groups.minor-and-patch` (`patterns: ["*"]`, `update-types: [minor, patch]`) so routine bumps land in one PR. |
| Stability | `cooldown` (`default-days: 7`, plus `semver-major-days: 30`, `semver-minor-days: 7`, `semver-patch-days: 3` for ecosystems that support semver cooldowns). |
| Caps | `open-pull-requests-limit: 5` (limits above 10 are lowered; `0` is respected). |
| Hygiene | `commit-message: {prefix: chore, include: scope}` (skipped when the existing prefix already contains a scope, e.g. `deps(docker)`). |
| Repairs | `version: 2`; valid `schedule.interval`; `schedule.day` only on weekly; invalid `groups`/`cooldown`/`commit-message` shapes reset; directory paths normalised; `github-actions`/`devcontainers` forced to `/`; duplicate entries merged; entries differing only by directory merged with `directories`; `directory` + `directories` combined. |
| Warnings | Unknown keys (typos), unknown ecosystems, entries with no manifest, invalid YAML or structure. |

Opt-in flags: `--group-majors`, `--force-group`, `--ensure` via `--interval`/`--pr-limit`/`--cooldown-days`/`--commit-prefix` (enforce values), `--schedule-day`, `--schedule-time`, `--timezone`, `--label`, `--assignee`, `--reviewer`, `--ignore-majors`, `--versioning-strategy`, `--multi-ecosystem-group NAME`, `--target-branch`, `--collapse-dirs`, `--no-groups`, `--no-cooldown`, `--no-commit-prefix`, `--no-commit-scope`.

## Install

Requires Python 3.10+, `git`, and the GitHub CLI (`gh`) authenticated (`gh auth login`) for GitHub targets. Local-only use needs nothing else.

```bash
# from this checkout
python -m venv .venv
.venv/Scripts/pip install -e .        # Windows
# .venv/bin/pip install -e .          # macOS / Linux
```

After install the commands are `dependabot-maintainer` and `dbm`. You can also run it without installing: `python -m dependabot_maintainer ...` (needs `ruamel.yaml`).

## Usage

```bash
# Audit the current repo (exit 1 when findings >= medium)
dbm check

# Audit a path, or several
dbm check ./services/api ./web

# Preview the optimized config (no files written)
dbm fix ./services/api

# Write it
dbm fix ./services/api --write

# GitHub: audit a repo, a user's repos, or an org
dbm check --repo acme/app
dbm check --user octocat --include-forks
dbm check --org acme --jobs 8 --no-diff

# GitHub: open (or update) one PR per repository that needs changes
dbm fix --repo acme/app --pr
dbm fix --org acme --pr --format markdown >> "$GITHUB_STEP_SUMMARY"

# Machine-readable output for CI
dbm check --repo acme/app --format json > report.json
```

Exit codes: `0` clean (or fixed / PRs created), `1` findings at or above `--fail-on`, `2` operational error (bad target, auth failure, unparseable config, PR failure).

### Enforcing a policy

By default the tool fills gaps and repairs invalid values but keeps existing choices. Pass a flag to enforce it instead:

```bash
dbm fix ./repo --write \
  --interval weekly --schedule-day monday --schedule-time 09:00 --timezone Australia/Sydney \
  --pr-limit 3 --cooldown-days 10 --group-majors --force-group \
  --commit-prefix "chore" \
  --label dependencies --label automated --reviewer platform-team \
  --versioning-strategy increase-if-necessary
```

`--multi-ecosystem-group all` assigns every ecosystem to a top-level `multi-ecosystem-groups.all` group (schedule defined once at group level, `patterns: ["*"]` on each entry) so one PR carries updates across ecosystems.

### PR behaviour

`--pr` clones the repository into a temp directory, commits only `.github/dependabot.yml` on `dependabot-maintainer/optimize-config` (override with `--branch`), pushes, and opens a PR titled `chore(deps): optimize Dependabot configuration` (override with `--pr-title`). If a PR for that branch is already open, the commit is pushed onto it instead of opening a duplicate; if nothing changed, the existing PR is reported and no commit is made. Git authentication uses gh's credential helper explicitly, so `gh auth setup-git` is not required.

## Automate it with GitHub Actions

```bash
# In a repository where you want the config checked on PRs and refreshed weekly
dbm install-workflow . --source your-org/dependabot-maintainer

# Org-wide weekly maintenance (needs a secret DEPENDABOT_MAINTAINER_TOKEN)
dbm install-workflow . --mode org --org acme --source your-org/dependabot-maintainer
```

- `repo` mode runs `check` on PRs that touch `dependabot.yml` and `fix --repo $GITHUB_REPOSITORY --pr` on a weekly schedule using the built-in `GITHUB_TOKEN` (`contents: write`, `pull-requests: write`).
  - **Prerequisite:** enable *Settings → Actions → General → Workflow permissions → "Allow GitHub Actions to create and approve pull requests"* (off by default), or run `gh api -X PUT repos/OWNER/REPO/actions/permissions/workflow -f default_workflow_permissions=read -F can_approve_pull_request_reviews=true`. Without it the weekly job fails with "GitHub Actions is not permitted to create or approve pull requests".
  - PRs opened with `GITHUB_TOKEN` do not trigger other workflows (GitHub's recursion guard), so CI will not run on the maintenance PR automatically; close and reopen it, or use a PAT/App token, if you need CI on it.
  - Not recommended for forks: Dependabot is disabled on forks unless you enable it per fork, and maintenance commits make the fork drift from upstream.
- `org` mode runs `fix --org <ORG> --pr` weekly across every non-archived, non-fork repository. It needs a repository secret `DEPENDABOT_MAINTAINER_TOKEN` (fine-grained PAT with `contents: write` + `pull-requests: write` on the target repos, or a GitHub App installation token).

Both templates install the tool from `git+https://github.com/<source>@main`; publish your copy there or point `--source` at your fork.

## Safety and guarantees

- **Comments survive.** Configs are edited in place with `ruamel.yaml` round-trip parsing; generated configs get a two-line header comment.
- **Idempotent.** Running `fix` twice produces no second diff (covered by tests).
- **Preview by default.** Local `fix` only writes with `--write`. GitHub `fix` only pushes with `--pr`.
- **Minimal diff.** Only the config file is touched; unknown keys are reported, not silently deleted.
- **Fail-closed checks.** `check` never modifies anything; `--fail-on` controls the exit threshold (`info` … `critical`, or `none`).

## Development

```bash
.venv/Scripts/python -m pytest        # 109 tests: ecosystem detection, every rule, round-trip comments, CLI, gh/git PR flow, reporting
```

Layout: `ecosystems.py` (manifest → ecosystem/directory), `optimizer.py` (rules + rewrite), `config.py` (YAML round-trip + schema vocabulary), `github.py` (gh CLI: list/scan/open PR), `cli.py`, `reporting.py` (text/JSON/Markdown), `templates/` (workflows).

## Limitations

- Manifest detection is filename/directory based. Fixture directories in tests (e.g. `tests/fixtures/...`) are real manifests to Dependabot, so they are reported; use `exclude-paths` or keep them untracked if you do not want them monitored.
- `UNUSED_ECOSYSTEM` / `UNUSED_DIRECTORY` are informational: an entry may legitimately target a different branch or a registry that is not visible in the default branch tree.
- Entries with a custom schedule or custom groups are not forced into the defaults; pass the matching flag to override, or `--force-group` to add grouping alongside custom groups.
- GitHub remains the final validator: Dependabot only parses the config on its next run, so watch the repository's Insights → Dependency graph → Dependabot page after merging.
- `multi-ecosystem-groups` is newer; use it deliberately and verify the first PR.

## License

MIT
