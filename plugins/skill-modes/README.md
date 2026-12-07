# Skill Modes

Toggle Agent Skill instructions with conversation-scoped slash commands.
Working name: **Skill Modes** (`skill-modes`); alternatives: Mode Switch, Mode Deck, Skill Toggles.

## Install for local development

Use the active profile's home, not the default profile's plugin directory.
From this repository root, create a link only if that destination does not already exist:

```sh
mkdir -p "$HERMES_HOME/plugins"
ln -s "$PWD/plugins/skill-modes" "$HERMES_HOME/plugins/skill-modes"
hermes plugins enable skill-modes
```

Merge the following into the active profile's `config.yaml`, preserving existing entries:

```yaml
plugins:
  entries:
    skill-modes:
      enabled: true
      settings:
        modes:
          mode-abc: abc/SKILL.md
          mode-concise:
            skill: caveman
            default: false
          mode-review:
            skill: /absolute/path/to/review/SKILL.md
            default: true
```

The short form defaults to off.
Use YAML boolean `true`/`false`, not quoted strings or YAML's ambiguous `on`/`off` keys.
`skill` accepts an installed on-disk skill name, a Markdown path relative to `$HERMES_HOME/skills`, or an absolute Markdown path.
For plugin-bundled skills, use the absolute path to their `SKILL.md`; namespaced `plugin:skill` lookup is not implemented in v1.
Markdown is read verbatim, including frontmatter, without executing skill templates or installing dependencies.
Linked references/scripts are not inlined; use installed skill names or absolute paths inside the skill when resources are needed.
Configured paths are trusted local files, but Hermes' file-read guard is applied after symlink resolution.

Restart Hermes after installing or editing the configured command map.
The catalog is frozen into new session system prompts; existing session prompts are not rewritten.
Command names must be lowercase letters/digits/hyphens, begin with a letter, and be at most 32 characters.
`skill-modes` is reserved for status, and built-in command collisions fail registration.
In particular, `/yolo` already exists: this plugin neither replaces it nor changes approvals or tool permissions.

## Use

```text
/mode-abc on
/mode-abc off
/mode-abc status
/skill-modes
```

No argument means status, not toggle.
Switches require an existing conversation id; if a surface has no session yet, send an ordinary message first.
A command saves the state immediately and returns `Applies on the next model turn` while its update is pending.
It does not trigger a model call or interrupt an already-running tool loop.
Repeated `on` or `off` commands are idempotent.
Several switches before the next turn are coalesced into one snapshot of the final state.

## Prompt and state behavior

- A system-prompt section lists configured commands, skill sources, and default values.
- Each conversation starts with defaults; default-on instructions are injected on its first turn.
- Every real change increments a durable revision.
- Hermes invokes `pre_llm_call` each turn, but the callback returns `None` when that revision was already emitted.
- A pending update emits one `BEGIN SKILL MODES` / `END SKILL MODES` block containing every state and all enabled instructions.
- Off states explicitly supersede instructions activated by that mode, without canceling independently applicable instructions.
- Skill content is captured when enabled and retained until off/on; editing a skill does not silently change an active mode.
- SQLite transactions preserve simultaneous switches, and state survives process restarts under `$HERMES_HOME/plugin-data/skill-modes/data.db`.
- `/new` starts independent state under its new session id; old session state is retained for resume.
- Adding a mode applies its default when a saved conversation next checks state; removing a mode emits an off tombstone for previously active instructions.
- Subagents do not automatically inherit mode state; inherited conversation context can still contain previously emitted instructions.
- A missing/blank skill leaves an explicit on switch unchanged; unreadable default-on instructions block the next turn instead of silently dropping the mode.

## Limits and alternatives

**A saved switch is not model receipt.**
If you switch a mode without sending a next message, its state is saved but the model has not received instructions.
That is expected in v1: an idle model cannot react without a new inference request.

**The revision records hook emission, not acknowledged delivery.**
The hook marks a revision emitted before Hermes builds and sends the request.
A later hook veto, interruption, or crash in that gap can lose the update; there is no transaction spanning plugin storage and model delivery.
If delivery is uncertain, toggle off/on again before continuing.
A provider retry of an already-built request can retain its bytes, but v1 makes no exactly-once delivery guarantee.

**Off means stop applying, not delete.**
Existing instructions remain in prior history and can still influence a model.
The newest snapshot asks the model to supersede earlier mode instructions; this is instruction-following, not an enforcement boundary.
A skill independently loaded through `skill_view`, preloading, or other system instructions remains independently applicable.
The plugin does not hide skills, revoke tools, undo actions, or change higher-priority instructions.

**Persistence differs across Hermes versions.**
The official [plugin guide](https://hermes-agent.nousresearch.com/docs/developer-guide/plugins/#pre_llm_call-context-injection) describes pre-LLM context as API-only ephemeral user-message context.
The installed runtime used for verification preserves string injection in an `api_content` sidecar and replays those historical wire bytes; the integration test exercises that real message builder.
This test does not prove a complete provider call, database resume, or compaction journey.
If a runtime drops those sidecars, switch-only injection cannot reliably remain active on later turns.
Compaction or undo can remove the latest snapshot, while plugin state still considers it emitted; v1 does not automatically reinject after either operation.

**Long skills can be spilled.**
Hermes normally spills hook output beyond 10,000 characters to a file and sends a preview plus its path.
A large mode snapshot is therefore not necessarily delivered inline in full.
Tune `hooks.output_spill.max_chars` or keep mode skills small; larger settings increase token cost.

Possible follow-up designs:

1. **Immediate synthetic turn:** call the public `ctx.inject_message()` after a switch to schedule a short mode acknowledgement without waiting for typed user input.
   This starts inference, costs tokens, creates a synthetic input, and needs explicit routing/busy-state semantics.
   On the installed TUI/gateway route it requires `plugins.entries.skill-modes.allow_gateway_injection: true`, a live host injector, and the calling `session_key`; an accepted return means scheduled, not model receipt.
   The classic CLI queues idle input or puts active-run input in its interrupt queue, so this is not uniformly the same behavior on every surface.
   Prefer opt-in behavior rather than surprising the user on every switch.
2. **Per-request active projection:** use public `llm_request` middleware to attach the current enabled-mode snapshot to every outgoing request copy while leaving canonical history and the frozen system prompt alone.
   This avoids dependence on retained historical snapshots and compaction, but does work each request and adds tokens while modes are active.
   Careful placement/deduplication is needed to avoid breaking cached prefixes and tool/user role structure.
3. **Host-owned session context:** propose a public mutable session-instruction API, with durable updates, a receipt/ack boundary, resume/undo/compaction rules, and clear precedence.
   This best matches a first-class mode feature; do not monkeypatch `AIAgent` or private prompt caches to emulate it.

## Verify

The core tests need only pytest and SQLite:

```sh
uv sync --all-packages --group dev
uv run --no-sync pytest plugins/skill-modes/tests/test_skill_modes.py -q
hermes plugins doctor plugins/skill-modes --ci
hermes plugins validate plugins/skill-modes --json
uv build --package hermes-skill-modes
```

Installed-Hermes integration tests are opt-in and use an isolated scratch home; they do not modify the real profile or call a model.
Set `PYTHONPATH` to the installed Hermes workspace and its matching Python 3.14 site-packages when the project venv lacks Hermes:

```sh
SKILL_MODES_HERMES_INTEGRATION=1 uv run --no-sync pytest plugins/skill-modes/tests -q -p no:anyio
```

The `-p no:anyio` option avoids an unrelated AnyIO pytest deprecation in the installed runtime's site-packages.
Without `SKILL_MODES_HERMES_INTEGRATION=1`, the three installed-runtime tests skip explicitly.

The installed validator currently flags `agent.file_safety.raise_if_read_blocked` as a private import warning.
The latest official plugin guide explicitly documents that helper as public; the warning is retained and disclosed rather than bypassing the read guard.
There is no configured standalone linter/typecheck command in this repository; editor diagnostics, pytest, Plugin Doctor, catalog validation, and distribution build were used.
