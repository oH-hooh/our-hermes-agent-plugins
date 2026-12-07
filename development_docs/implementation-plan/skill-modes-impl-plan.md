# Skill Modes implementation

Working name: **Skill Modes**, plugin id `skill-modes`, branch `feat/skill-modes`.
Alternative names: Mode Switch, Mode Deck, Skill Toggles.

## Contract

Map user-configured commands to Agent Skill Markdown files or installed skill names.
Each mode has a default on/off value; switches are isolated by conversation id and stored under the active profile's plugin data directory.
Register a frozen system-prompt section listing commands and defaults.
Hermes calls `pre_llm_call` once per turn; our callback returns nothing when no switch is pending.
On initialization or a switch, emit a separated authoritative snapshot containing all mode states, enabled skill instructions, and explicit cancellation of disabled mode instructions.
The command returns immediately without starting a model turn; new state applies to the next turn, not an already-running tool loop.

## Implementation checklist

- [x] Create branch and inspect actual command, prompt, storage, and hook contracts.
  - Current code: existing `handoff.register(ctx)` uses `ctx.register_command` and `ctx.register_hook`.
  - Thought: keep existing untracked handoff work untouched and use public plugin APIs.
  - Suggested change: add an independent `plugins/skill-modes` directory.
  - _Result:_ Created `feat/skill-modes`; verified `PluginContext.register_system_prompt_section`, session-aware command dispatch, and profile-scoped `plugin_db` in the installed Hermes runtime.
- [x] Implement configuration, skill resolution, durable session state, and switch-only hook injection using RED/GREEN tests.
  - Current code: no mode plugin exists.
  - Thought: store desired and injected revisions atomically; retain all enabled instructions when another mode switches.
  - Suggested change: `register(ctx)` installs the configured commands, `/skill-modes` status, a frozen catalog section, and one revision-gated pre-LLM callback.
  - _Result:_ Implemented in `plugins/skill-modes/__init__.py`; RED/GREEN proved toggle/off behavior, configuration reconciliation, removed-mode cancellation, default initialization, and recovery from unreadable default-on skills. SQLite transactions preserve concurrent switches and session isolation.
- [x] Exercise the real Hermes loader, command dispatcher, hook dispatcher, and outgoing message construction; run regression tests and plugin validation.
  - Current code: repository pytest discovery includes only handoff tests.
  - Thought: add the new workspace member and test directory without changing handoff code; run both suites explicitly with a compatible Python environment.
  - Suggested change: include `plugins/skill-modes` in the workspace and test configuration, and add an opt-in installed-Hermes integration test.
  - _Result:_ `uv sync --all-packages --group dev` passed. With installed Hermes workspace/site-packages on `PYTHONPATH` and `SKILL_MODES_HERMES_INTEGRATION=1`, focused tests passed 21/21 and the complete repository suite passed 127/127 using `uv run --no-sync pytest -q -p no:anyio`. Real loader, slash dispatch, hook dispatch, skill lookup/file guard, and outgoing wire replay were exercised with no model/network call. Plugin Doctor passed; catalog validation passed with one warning for a file guard explicitly documented as public by the latest guide but missing from the installed validator's allowlist. Distribution wheel/source build passed. No standalone lint/typecheck command is configured.
- [x] Document installation/configuration and limitations; evaluate alternatives for immediate delivery and stronger persistence.
  - Current code: official docs call pre-LLM context ephemeral, but installed `agent/turn_context.py` replays historical `api_content`.
  - Thought: do not claim cross-version or compaction guarantees from a hook return alone.
  - Suggested change: document delayed delivery, disable-not-erasure semantics, no actual approval bypass, and public message-injection/middleware alternatives.
  - _Result:_ Usage and limitations are in `plugins/skill-modes/README.md`; independent read-only findings were reconciled against the actual source. Historical sidecar replay cannot deliver a new switch before any inference request, and dynamic skill text is user-context injection, not system-prompt content. `ctx.inject_message` can schedule idle input but TUI/gateway routing requires the injection consent setting and a live host; acceptance is not receipt. Per-request active projection and a host-owned mutable-context API are documented alternatives. The plugin was not installed/enabled in the active profile. Full provider inference, durable session-DB resume, and compaction/undo journeys remain unverified and are not claimed.

## Skill Modes-only commit boundary

The committed root workspace and lockfile contain only Skill Modes; the local copies retain the handoff member and its dependencies as uncommitted work.
The handoff implementation and documents are excluded from this commit and remain local.
An isolated copy of the Skill Modes-only tree passed offline lock/sync and all 21 plugin tests, including the installed-Hermes integration checks.
The 127-test combined result above refers to the local workspace containing both plugins, not the committed standalone tree.
