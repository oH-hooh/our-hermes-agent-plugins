# Mode Switcher


**Deterministic mode switching, without extra inference.**
Explicit commands control how your agent works, with a one-shot instruction update on the next model turn.

## Example

*Illustrative chat; `/pirate` is mapped to a custom pirate-persona skill.*
> **You:** Eggs, leftover rice, zero motivation. What's dinner?  
> **Agent:** Egg fried rice. One pan, ten minutes.  
> **You:** `/pirate on`  
> **You:** Give me the lazy version.  `# Pirate mode instructions injected here`.  
> **Agent:** Aye! Scramble yer eggs, toss in rice and soy sauce. Dinner be served.  
> **You:** Can I add peas?  
> **Agent:** Aye, captain. Even pirates need vegetables.  
> **You:** `/pirate off`  
> **You:** How do I stop it sticking? `# Pirate mode off notice injected here`.  
> **Agent:** Heat the pan first and use a little oil.

## Compatibility

- **Hermes >=0.22.6.** 0.22.6 first honors `pre_llm_call` block responses, which this plugin returns when its own storage fails.
  Earlier versions can ignore a failed instruction load and still start
  inference, so they are deliberately excluded. See the upstream
  [0.22.6 turn-context source](https://github.com/NousResearch/hermes-agent/blob/v0.22.6/agent/turn_context.py).
- **Python >=3.11,<3.15**, matching Hermes' supported Python range. Python 3.10
  and 3.15 are not supported.
- All 68 tests, including real loader, dispatch, wire replay, Markdown path
  loading, and host block-response integration, passed against upstream Hermes
  tag **v0.23.6** on Python 3.11, using an installed Hermes dependency
  environment rather than one resolved for that release.
- The repository-wide development workspace remains Python 3.14-only because
  it also includes Handoff. That does not restrict this standalone plugin;
  use a separate environment to install/test Mode Switcher on older Python.

## Install for local development

Use the active profile's home, not the default profile's plugin directory.
From this repository root, create a link only if that destination does not already exist:

```sh
mkdir -p "$HERMES_HOME/plugins"
ln -s "$PWD/plugins/mode-switcher" "$HERMES_HOME/plugins/mode-switcher"
hermes plugins enable mode-switcher
```

Merge the following into the active profile's `config.yaml`, preserving existing entries:

```yaml
plugins:
  entries:
    mode-switcher:
      enabled: true
      settings:
        modes:
          freeway: abc/SKILL.md
          mode-concise:
            skill: caveman/SKILL.md
            default: false
            on_strings:
              - "mode concise on"
              - "keep it brief"
            off_strings:
              - "mode concise off"
              - "normal verbosity"
          mode-review:
            skill: /absolute/path/to/review/SKILL.md
            default: true
```

The short form defaults to off and has no message triggers.
`on_strings` and `off_strings` are independently optional lists of complete single-line phrases; omit either field or use `[]` to disable that direction's text triggers.
They supplement slash commands rather than replace them: `/mode-concise on|off|status` remains available with or without these fields.
There is no base-phrase alias or automatic `on`/`off` suffix expansion: configure every complete phrase you want recognized.
Use YAML boolean `true`/`false`, not quoted strings or YAML's ambiguous `on`/`off` keys.
`skill` must be a `.md` file: a path relative to `$HERMES_HOME/skills`, or an absolute path. Skill names are not looked up.
Any Markdown file works; it does not need the `SKILL.md` format:
- **No frontmatter:** the whole file is injected as written.
- **With frontmatter:** the leading `---` block is dropped and the rest is injected. The block is recognized by its `---` / `---` (or `...`) delimiters only; its fields are never parsed. A `---` first line with no closing delimiter is not frontmatter, so the whole file is injected.
- **Invalid files** (not `.md`, unreadable, or nothing but frontmatter or blank lines) are left out of the conversation; see below.

Templates are not executed and dependencies are not installed.
Linked references/scripts are not inlined; use absolute paths inside the file when resources are needed.
Configured paths are trusted local files, but Hermes' file-read guard is applied after symlink resolution.

Restart Hermes after installing or editing the configured command map or phrase lists.
Nothing is added to the system prompt, so a resumed thread's cached prompt is never changed; the list of available modes is sent in the first user message instead (see below).
Command names must be lowercase letters/digits/hyphens, begin with a letter, and be at most 32 characters.
The `mode-` prefix is optional: each configured key becomes the slash command directly and need not match the skill name.
For example, `freeway: abc/SKILL.md` registers `/freeway` to control the skill at `$HERMES_HOME/skills/abc/SKILL.md`.
`mode-switcher` is reserved for status, and built-in command collisions fail registration.
In particular, `/yolo` already exists: this plugin neither replaces it nor changes approvals or tool permissions.

## Upgrading from Skill Modes

The plugin id, configuration key, and status command are now `mode-switcher`.
Update your plugin link and `plugins.entries` key, then restart Hermes; do not enable both copies.
Configured per-mode commands are unchanged. Existing state is not migrated automatically.
With Hermes stopped, move `plugin-data/skill-modes` to `plugin-data/mode-switcher`
under the same profile home only if the destination does not exist, or start fresh with defaults.

## Use

```text
/freeway on
/freeway off
/freeway status
/mode-switcher
/mode-switcher refresh
```

No argument means status, not toggle.
Slash switches require an existing conversation id; if a surface has no session yet, send an ordinary message first.
A command saves the state immediately and returns `Applies on the next model turn` while its update is pending.
It does not trigger a model call or interrupt an already-running tool loop.
Repeated `on` or `off` commands are idempotent.
Several switches before the next turn are coalesced: only the final state is compared with what the model was last sent, so `on` followed by `off` sends nothing.

### Optional phrases in ordinary messages

With the configuration above, send this as an ordinary message:

```text
mode concise on
Explain how SQLite transactions work.
```

The plugin enables the mode and injects its instructions before inference for this same message.
Send `normal verbosity` on its own line to disable it, or continue using `/mode-concise off`.
A trigger-only ordinary message still starts a model turn; unlike a slash command, it does not return a deterministic command acknowledgement without inference.
The original user message is not edited or stripped, and `/mode-switcher` or `/mode-concise status` reports the shared saved state.

Matching rules:

- Match the entire standalone line, case-insensitively using Unicode case folding, after trimming outer whitespace.
- Internal spacing and punctuation remain significant: `keep  it brief`, `keep it brief!`, and `please keep it brief` do not match `keep it brief`.
- Ignore Markdown blockquote lines beginning with `>`, lines beginning with straight/curly quote marks or backticks, and fenced code using three or more backticks or tildes.
- Ignore indented code lines beginning with four spaces or with a tab in their leading whitespace; zero to three leading spaces are allowed for directives.
- A fence closes only with the same marker character, at least the opening marker's length, and no trailing non-whitespace text; an unclosed fence excludes the rest of the message.
- Only the current plain-string user message is scanned, never conversation history, tool results, or multimodal/list payloads.
- If multiple lines target one mode, its last matching directive wins; only that final action is applied, so superseded `on` directives do not load skills or recapture active content.
- Different modes can switch together, with their final changes and snapshot saved in one SQLite transaction. A trigger for a mode whose file is invalid is skipped: the other switches still apply, the turn runs, and the update tells the model that mode is `not available` so it can point the user to `/mode-switcher`.
- Repeated requests for the existing state are no-ops, and child-agent sessions do not parse these triggers.

Configuration validation:

- Each list must contain nonblank single-line strings; scalar strings, `null`, numbers, and multiline phrases are rejected.
- Repeated normalized phrases within the same list are deduplicated.
- A normalized phrase cannot appear in both directions or in different modes; conflicts fail plugin registration.
- Choose bare phrases, not quote/code-prefixed examples, because excluded lines never act as directives.

This is a small explicit directive grammar, not a full Markdown parser or semantic intent detector.
A matching bare line in pasted prose is still a directive; quote it with `>` or put the example inside a code fence when discussing it rather than switching.
Text triggers require a Hermes runtime that supplies `user_message` to `pre_llm_call`; slash commands still work when that hook argument is unavailable.

## Prompt and state behavior

- Nothing is added to the system prompt. The first turn Hermes handles for a session in each process (a new thread, a resumed one, or the first message after a restart) carries the list of available modes in the same Mode Switcher block, for example `Available modes: pirate (default off), concise (default on).`, plus how users switch them and which modes are on. Trigger phrases, timing, and file paths are not shown; the plugin, not the model, does the switching.
- That first turn also rechecks every mode file. A mode whose file is invalid is left out of the list; a default-on mode with an invalid file starts off instead of blocking the conversation, and `/mode-switcher` shows it as `Unavailable` with the reason. A mode that is already on keeps its captured text and stays listed.
- Each conversation starts with defaults; default-on instructions are injected on its first turn.
- Each mode records what the model was last sent for it (off, or a hash of the skill text).
- Hermes invokes `pre_llm_call` each turn, but the callback returns `None` when no mode differs from what was last sent.
- An update emits one `BEGIN MODE SWITCHER` / `END MODE SWITCHER` block containing **only the modes that changed**, plus a one-line `Modes on after this update:` summary. Unchanged active modes are not repeated; modes that were never on get no off notice.
- Off entries explicitly supersede instructions activated by that mode, without canceling independently applicable instructions.
- Skill content is captured when enabled and retained until off/on; editing a skill does not silently change an active mode.
- Captured skill text is stored once per distinct version in a shared table keyed by its SHA-256 hash; conversation rows hold only the hash, so a default-on skill is not copied into every conversation. Older rows with inline text are converted on first access. Old versions are kept (a few KB per edit of a skill) because saved conversations may still be using them.
- SQLite transactions preserve simultaneous switches, and state survives process restarts under `$HERMES_HOME/plugin-data/mode-switcher/data.db`.
- `/new` starts independent state under its new session id; old session state is retained for resume.
- Adding a mode applies its default when a saved conversation next checks state; removing a mode emits an off tombstone for previously active instructions.
- Subagents do not automatically inherit mode state; inherited conversation context can still contain previously emitted instructions.
- Turning on a mode with an invalid file never blocks a turn: `/x on` replies `Mode unchanged` with the reason, and a message trigger is skipped as described above. Only a storage failure (for example, captured text missing from the database) blocks the turn.
- `/mode-switcher refresh` resends the mode list as well as every active mode's text.

## Limits and alternatives

**A saved switch is not model receipt.**
If you switch a mode without sending a next message, its state is saved but the model has not received instructions.
That is expected in v1: an idle model cannot react without a new inference request.

**The revision records hook emission, not acknowledged delivery.**
The hook marks a revision emitted before Hermes builds and sends the request.
A later hook veto, interruption, or crash in that gap can lose the update; there is no transaction spanning plugin storage and model delivery.
If delivery is uncertain, run `/mode-switcher refresh`; the next turn resends every active mode's full text.
Toggling off/on before a turn no longer resends anything, because the two switches cancel out.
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
Because updates contain only changes, an active mode's text lives in the update that turned it on.
Compaction or undo can remove that update while plugin state still considers it sent; v1 does not detect this.
Run `/mode-switcher refresh` after compacting or undoing to resend every active mode on the next turn.

**Long skills can be spilled.**
Hermes normally spills hook output beyond 10,000 characters to a file and sends a preview plus its path.
A large update (for example several modes enabled at once, or a refresh) is therefore not necessarily delivered inline in full.
Tune `hooks.output_spill.max_chars` or keep mode skills small; larger settings increase token cost.

Possible follow-up designs:

1. **Immediate synthetic turn:** call the public `ctx.inject_message()` after a switch to schedule a short mode acknowledgement without waiting for typed user input.
   This starts inference, costs tokens, creates a synthetic input, and needs explicit routing/busy-state semantics.
   On the installed TUI/gateway route it requires `plugins.entries.mode-switcher.allow_gateway_injection: true`, a live host injector, and the calling `session_key`; an accepted return means scheduled, not model receipt.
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
uv run --no-sync pytest plugins/mode-switcher/tests/test_mode_switcher.py -q
hermes plugins doctor plugins/mode-switcher --ci
hermes plugins validate plugins/mode-switcher --json
uv build --package hermes-mode-switcher
```

### Runtime integration tests

From this repository root, first run `uv sync --all-packages --group dev`.
Then use the runner with an explicit Hermes checkout and its Python executable:

```sh
.venv/bin/python plugins/mode-switcher/scripts/test_runtime.py \
  --hermes-source /absolute/path/to/hermes-agent \
  --hermes-python /absolute/path/to/hermes-agent/venv/bin/python \
  --scratch "$HERMES_HOME/cache/scratch"
```

Replace both Hermes paths with your installation's paths. `--hermes-python`
must have Hermes dependencies available, directly or through `hermes_bootstrap`.
Set `HERMES_HOME` to your active profile home before using the example, or supply
an explicit scratch path. On Windows, use `.venv/Scripts/python.exe` and the
Hermes environment's `Scripts/python.exe`.

The runner probes the Hermes interpreter's selected dependency environment,
uses the invoking interpreter's pytest by default (`--pytest-python` overrides
it), and starts a clean child that cannot run editable-package import finders.
It checks the actual imported source and reported minimum Hermes version,
enables all five integration tests, disables third-party pytest plugin autoload,
and uses the plugin-local `pytest.ini` rather than the monorepo configuration.
No manually assembled `PYTHONPATH` is needed. A setup failure exits with code 2;
test failures retain pytest's nonzero exit code.

Test execution uses a temporary Hermes home under scratch, never installs into
your real profile, and makes no model calls. Temporary test files are removed
when the runner exits. Environment probing imports `hermes_bootstrap`, so its
normal dependency activation/setup behavior still applies.

Verified with upstream v0.22.6 (52 tests on Python 3.11) and v0.23.6.
A dirty checkout reporting 0.22.2 is rejected even if it contains newer APIs;
select a supported release checkout instead. Source and dependencies may come
from exported source archives reporting `unknown`; these follow Hermes' own
loader policy and are permitted with a visible notice, not treated as proof of
a verified version number. Source and dependencies may also come
from different installations, but such a run is a source-contract check, not
proof of that release's independently resolved dependency compatibility.
Without the runner or `MODE_SWITCHER_HERMES_INTEGRATION=1`, the five
installed-runtime tests skip explicitly.

The installed validator currently flags `agent.file_safety.raise_if_read_blocked` as a private import warning.
The latest official plugin guide explicitly documents that helper as public; the warning is retained and disclosed rather than bypassing the read guard.
There is no configured standalone linter/typecheck command in this repository; editor diagnostics, pytest, Plugin Doctor, catalog validation, and distribution build were used.
