# AGENTS.md

Hermes Agent plugins, one per directory under `plugins/`. Any `plugins/<name>/`
containing a `plugin.yaml` is picked up by CI and releases automatically.

## Plugin layout

Each plugin must have:

- `plugin.yaml`: `name` equal to the directory name, `version`, and `requires_hermes` as a `>=X.Y.Z` floor.
- `pyproject.toml`: the same `version`; `dependencies` equal to `plugin.yaml` `python_dependencies`;
  a `[dependency-groups] dev` group with the test dependencies.
- `tests/`, which must pass **without** Hermes installed (skip Hermes-dependent tests when it is missing).
- `CHANGELOG.md` with a `## [x.y.z]` section for every released version.
- Optional `scripts/test_runtime.py` that accepts `--hermes-source`, `--hermes-python` and `--scratch`
  and runs integration tests against a real Hermes checkout.

Add the new directory to `[tool.uv.workspace] members` in the root `pyproject.toml` and run `uv lock`.

## CI (`.github/workflows/ci.yml`)

Runs on pull requests and pushes to `main`. `.github/scripts/plugins.py discover` builds the job lists:
a pull request tests only the plugins it changes, and all of them when `pyproject.toml`, `uv.lock` or
`.github/` change.

- **discover**: `uv lock --check`, then the job lists.
- **checks**: `plugins.py check`, the metadata rules above (a missing changelog entry is only a warning here).
- **test**: each plugin in its own venv, on the oldest and newest Python its `requires-python` allows, without Hermes.
- **hermes**: for each plugin, Hermes at its `requires_hermes` floor tag and at the latest stable release
  (Python 3.14): `hermes plugins validate --install-deps` (the catalog admission check),
  `hermes plugins doctor --ci`, the tests with Hermes importable, and `scripts/test_runtime.py` if present.
- **ci-ok**: the one check to require in branch protection.

Run the same checks locally:

```sh
uv run --no-project --python 3.14 --with 'pyyaml>=6,<7' --with 'packaging>=24' \
  python .github/scripts/plugins.py check
```

## Releases (`.github/workflows/release.yml`)

One GitHub Release per plugin version, from a tag `<plugin>-v<version>`:

1. Bump `version` in the plugin's `plugin.yaml` and `pyproject.toml`, add the `## [<version>]` section
   to its `CHANGELOG.md`, and merge to `main`.
2. `git tag mode-switcher-v0.2.0 && git push origin mode-switcher-v0.2.0`, tagging that merged commit.

The workflow checks the tag against the plugin's version and changelog, runs CI for that plugin, then
publishes a release with the changelog section as notes, the wheel, sdist, `SHA256SUMS`, and
`catalog-<plugin>.yaml`: a draft Hermes catalog entry pinned to the tagged commit. A version with a `-`
(e.g. `0.2.0-rc.1`) is marked pre-release. Never move or delete a release tag.

A release does not update the Hermes plugin catalog. To list or update a plugin there, fill in the
draft's TODOs and open a PR adding it as `plugin-catalog/<plugin>.yaml` to `NousResearch/hermes-agent`.
Plugins must never download or install their own releases (catalog rule 3).

## Maintenance

- Actions are pinned to commit SHAs, and uv to `UV_VERSION`, in both workflows; update them together.
- When `requires_hermes` changes, CI starts testing the new floor tag; it must be a real Hermes release tag.
