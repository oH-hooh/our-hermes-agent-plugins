# Mode Switcher implementation

Name: **Mode Switcher**, plugin id `mode-switcher`, branch `feat/skill-modes`.

The original implementation notes below retain their historical Skill Modes paths and commands.
Current code lives in `plugins/mode-switcher`; use `/mode-switcher` for status,
`hermes-mode-switcher` for packaging, and `MODE_SWITCHER_HERMES_INTEGRATION=1` for integration checks.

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

## Optional message triggers

Slash commands remain unchanged; optional `on_strings` and `off_strings` contain complete directive phrases, not base aliases.

- [x] Add validated phrase lists and same-turn switching through the existing hook/state controller.
  - Current code: `parse_modes` accepts only `skill`/`default`, and `before_llm` ignores `user_message`.
  - Thought: recognize exact unquoted standalone lines before snapshot emission, using the same transactional state transition as slash commands.
  - Suggested change: normalize phrases with outer whitespace trimming and case folding, reject conflicting phrases, and apply each mode's last matching directive atomically.
  - _Result:_ Implemented optional normalized phrase lists, conflict rejection, exact bare-line parsing, and shared idempotent state transitions. Final per-mode actions are applied atomically before same-turn snapshot emission; failed skill loads roll back the batch. Slash commands remain unchanged.
- [x] Verify matching boundaries, persistence, error rollback, and real Hermes hook/message construction; document configuration and timing.
  - Current code: tests exercise slash switches and outgoing sidecar replay only.
  - Thought: preserve existing slash behavior and avoid interpreting quoted examples, fenced/indented code, history, or non-text attachment data as directives.
  - Suggested change: add focused RED/GREEN and installed-runtime coverage, usage examples, exact matching rules, and verification results.
  - _Result:_ RED/GREEN exercised configuration acceptance, conflicting triggers, same-turn switching, and code/indent exclusions. All 51 Skill Modes tests passed, including four installed-runtime integration tests; the combined repository suite passed 157/157. Plugin Doctor, catalog validation, distribution build, and `git diff --check` passed; validation retains the existing file-guard import warning. README and manifest document complete phrase lists, matching exclusions, timing, and compatibility. Tests used the selected Hermes interpreter plus project test dependencies via scratch runner `/Users/zequnzhou/.hermes/profiles/finago-developer/cache/scratch/verify_skill_modes.py`; project test/package paths were propagated to subprocesses. Initial plain uv collection and mixed-interpreter attempts failed on missing dependencies before this corrected environment passed. No provider call or live TUI journey was performed; active-profile configuration was not changed.

## Skill Modes-only commit boundary (original implementation)

The committed root workspace and lockfile contain only Skill Modes; the local copies retain the handoff member and its dependencies as uncommitted work.
The handoff implementation and documents are excluded from this commit and remain local.
An isolated copy of the Skill Modes-only tree passed offline lock/sync and all 21 plugin tests, including the installed-Hermes integration checks.
The 127-test combined result above refers to the local workspace containing both plugins, not the committed standalone tree.
