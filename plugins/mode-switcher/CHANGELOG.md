# Changelog

All notable changes to the Mode Switcher plugin. Each released version has a
`## [x.y.z]` section; the release workflow publishes that section as the
GitHub Release notes for the `mode-switcher-vx.y.z` tag.

## [0.2.0]

### Changed

- A mode command with no argument (`/<mode>`) now toggles the mode instead of
  reporting its status. `/<mode> status` still reports without switching, and
  `/<mode> on` / `/<mode> off` are unchanged.

## [0.1.0]

First release.

- Slash commands that switch skill-backed or Markdown instruction modes on and
  off per conversation, with a configurable default for each mode.
- Optional `on_strings` / `off_strings` phrases that switch a mode from a
  standalone line in a user message, in the same turn.
- `/mode-switcher` status command and a system-prompt section listing the
  configured commands.
- Mode state stored per conversation in SQLite under the active profile's
  plugin data directory.
- Requires Hermes >=0.22.6 and Python 3.11–3.14.
