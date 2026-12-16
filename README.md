# Our Hermes Agent Plugins

[![CI](https://github.com/oH-hooh/our-hermes-agent-plugins/actions/workflows/ci.yml/badge.svg)](https://github.com/oH-hooh/our-hermes-agent-plugins/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](./LICENSE)

Open-source plugins for [Hermes Agent](https://github.com/NousResearch/hermes-agent).
Each plugin lives in its own directory under `plugins/`, with its own
`plugin.yaml`, version, changelog, tests, and README. Install, validate, and
release each one independently.

## Plugins

| Plugin | Description | Hermes |
|---|---|---|
| [`mode-switcher`](./plugins/mode-switcher/) | Toggles skill-backed or Markdown instruction modes per conversation with slash commands or on/off phrases, without extra inference. | `>=0.22.6` |

## Install

Install a plugin straight from this repository by its subdirectory:

```bash
hermes plugins install oH-hooh/our-hermes-agent-plugins/plugins/<plugin> --no-enable
hermes plugins enable <plugin>
```

Add `--ref <commit-sha>` to install exactly the commit a release was tagged from.
Each [release](https://github.com/oH-hooh/our-hermes-agent-plugins/releases)
(`<plugin>-v<version>`) also has a wheel, sdist, and `SHA256SUMS`.

Read the plugin's README first. Its **What it touches** section lists the files it
reads and writes, and any network calls or background tasks. Its **Configure**
section covers the settings it needs.

## Development

```bash
uv sync
uv run pytest -q
hermes plugins validate plugins/<plugin> --install-deps
```

The repository is a uv workspace. The root `pyproject.toml` and `uv.lock`
coordinate development, and each plugin keeps its deployment metadata in a
colocated `pyproject.toml`. CI runs the tests on the oldest and newest Python
each plugin supports, and runs `hermes plugins validate`, `hermes plugins doctor`,
and the plugin's runtime tests against its `requires_hermes` floor and the
latest Hermes release.

See [AGENTS.md](./AGENTS.md) for the plugin layout, CI, and release process.

## License

[MIT](./LICENSE)
