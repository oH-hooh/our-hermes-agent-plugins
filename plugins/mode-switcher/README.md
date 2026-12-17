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

## What it touches

- **Reads** the Markdown files you configure: paths relative to `$HERMES_HOME/skills`, or absolute paths anywhere on disk. Hermes' file-read guard is applied after symlinks are resolved.
- **Writes** conversation state to `$HERMES_HOME/plugin-data/mode-switcher/data.db` (SQLite).
- **Registers** one hook (`pre_llm_call`) and slash commands. No tools, middleware, or environment variables.
- **Does not** make network calls, run shell commands, collect telemetry, or change approvals and tool permissions.
- **Does not** modify the system prompt. Instructions go into user-turn context only.

## Requirements

- **Hermes >=0.22.6.** It is the first release that honors `pre_llm_call` block responses, which this plugin returns when its own storage fails. Earlier versions could ignore the failure and run inference anyway.
- **Python 3.11–3.14**, matching Hermes' supported range.

## Install

```sh
hermes plugins install mode-switcher
hermes plugins enable mode-switcher
```

Then configure your modes (below) and restart Hermes.
For a local checkout instead of the catalog, see [Development](#development).

## Configure

Add modes under the plugin's settings in the active profile's `config.yaml`, keeping any existing entries:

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

Each key becomes a slash command: `freeway: abc/SKILL.md` registers `/freeway`, which controls `$HERMES_HOME/skills/abc/SKILL.md`.
The short form (`name: path`) means default off, no message phrases.

| Field | Required | Meaning |
| --- | --- | --- |
| `skill` | yes | A `.md` path, relative to `$HERMES_HOME/skills` or absolute. Skill names are not looked up. |
| `default` | no | `true` or `false` (YAML booleans, not strings). Default `false`. |
| `on_strings` | no | Complete single-line phrases that turn the mode on from an ordinary message. Omit or `[]` to disable. |
| `off_strings` | no | Same, for turning it off. |

Restart Hermes after changing the mode map or phrase lists.

Validation (failures stop the plugin from registering):

- Phrase lists must hold nonblank single-line strings; scalars, `null`, numbers, and multiline strings are rejected.
- Duplicate phrases within a list are merged. The same phrase in both directions, or in two modes, is a conflict.
- Every phrase must be listed in full: there are no aliases and no automatic `on`/`off` suffixes.
- Use bare phrases. Lines starting with a quote mark or backtick never act as directives, so a quoted example phrase would never match.

### Mode files

Any Markdown file works; it does not need the `SKILL.md` format.

- **No frontmatter:** the whole file is injected as written.
- **With frontmatter:** the leading `---` block is dropped and the rest is injected. Only the `---` / `---` (or `...`) delimiters are recognized; fields are never parsed. A `---` first line with no closing delimiter is not frontmatter.
- **Invalid files** (not `.md`, unreadable, or empty after frontmatter) are left out of the conversation; see [Troubleshooting](#limitations-and-troubleshooting).

Templates are not executed, dependencies are not installed, and linked references or scripts are not inlined. Use absolute paths inside the file when it needs other resources.

### Command names

- Lowercase letters, digits, and hyphens; start with a letter; at most 32 characters.
- The `mode-` prefix is optional, and the key need not match the skill name.
- `mode-switcher` is reserved for the status command.
- Names that collide with built-in commands fail registration. `/yolo` already exists, and this plugin does not replace it.

## Use

```text
/freeway
/freeway on
/freeway off
/freeway status
/mode-switcher
/mode-switcher refresh
```

- **No argument toggles** the mode: off becomes on, on becomes off. Use `status` to check without switching.
- **A switch applies on the next model turn.** The command saves the state immediately and replies `Applies on the next model turn`. It does not start a model call or interrupt a running tool loop.
- **Explicit switches are idempotent, and all switches coalesce.** Repeating `on` does nothing; `on` then `off` (or toggling twice) before the next turn sends nothing.
- **`/mode-switcher`** shows every mode's state. **`/mode-switcher refresh`** resends the mode list and every active mode's full text on the next turn. Use it whenever you doubt the model has the current instructions.
- Slash switches need an existing conversation. If a surface has no session yet, send an ordinary message first.

### Message phrases

With `on_strings` / `off_strings` configured, a phrase on its own line in an ordinary message switches the mode for that same message:

```text
mode concise on
Explain how SQLite transactions work.
```

- The plugin switches before inference; the message itself is not edited.
- A message containing only a phrase still starts a model turn, unlike a slash command.
- Matching is whole-line and case-insensitive; quoted lines and code blocks are ignored. Full rules are in [Reference: phrase matching](#reference-phrase-matching).
- Requires a Hermes runtime that passes `user_message` to `pre_llm_call`. Slash commands work either way.

## How it works

- **Each conversation starts with defaults.** Default-on modes are injected on its first turn.
- **The first turn in each process lists available modes**, for example `Available modes: pirate (default off), concise (default on).`, with how to switch them and which are on. This happens for a new thread, a resumed one, and the first message after a restart. Phrases, timing, and file paths are not shown to the model.
- **Only changes are sent.** Each update is one `BEGIN MODE SWITCHER` / `END MODE SWITCHER` block with just the modes that changed, plus a `Modes on after this update:` line. When nothing changed, the hook adds nothing.
- **Text is captured when a mode turns on.** Editing a mode file does not change an active mode until it is turned off and on again.
- **Off is explicit.** An off entry tells the model to stop applying that mode's instructions, without canceling instructions that apply independently. Modes that were never on get no off notice.
- **State is per conversation and survives restarts.** `/new` starts fresh state under the new session id; old state is kept for resume.
- **Config changes apply lazily.** A newly added mode takes its default the next time a saved conversation is checked; a removed mode that was on gets an off notice.
- **Subagents do not inherit mode state**, though inherited conversation context can still contain earlier instructions. Child-agent sessions do not parse message phrases.

## Limitations and troubleshooting

**Run `/mode-switcher refresh` after compaction or undo.**
An active mode's text lives in the update that turned it on. Compaction or undo can remove that update while the plugin still considers it sent.

**A saved switch is not model receipt.**
Until you send another message, the model has not seen the change. The plugin records an update as sent when the hook emits it; a later hook veto, interruption, or crash before the request goes out can lose it, and delivery is not exactly-once. Use refresh when in doubt.

**Off means stop applying, not delete.**
Earlier instructions remain in history and can still influence the model. This is instruction-following, not enforcement: the plugin does not hide skills, revoke tools, undo actions, or override higher-priority instructions. A skill loaded independently (via `skill_view`, preloading, or system instructions) stays in effect.

**Persistence depends on the Hermes runtime.**
The [plugin guide](https://hermes-agent.nousresearch.com/docs/developer-guide/plugins/#pre_llm_call-context-injection) describes `pre_llm_call` context as ephemeral and API-only. The verified runtimes keep string injections in an `api_content` sidecar and replay them on later turns. A runtime that drops those sidecars cannot keep switch-only injection active.

**Keep mode files small.**
Hermes spills hook output over 10,000 characters to a file and sends a preview plus its path. A large update (several modes at once, or a refresh) may not arrive inline. Raise `hooks.output_spill.max_chars` at higher token cost, or keep files short.

**Messages you may see:**

- `Mode unchanged: <reason>` — `/x on` found the mode file invalid. Nothing was switched and the turn is not blocked.
- `Unavailable` in `/mode-switcher` — the file failed the check at the start of the conversation. The mode is left out of the list; a default-on mode starts off instead. A mode already on keeps its captured text.
- `not available` in the model's update — a message phrase targeted an invalid mode. Other switches still apply and the model is told to point you to `/mode-switcher`.
- `Cannot apply skill modes: <reason>` — a storage failure (for example, captured text missing from the database). This is the only case that blocks the turn.

## Possible follow-up designs

1. **Immediate synthetic turn.** Call the public `ctx.inject_message()` after a switch to schedule a short acknowledgement without waiting for user input.
   This starts inference, costs tokens, creates a synthetic input, and needs explicit routing and busy-state semantics.
   On the TUI/gateway route it requires `plugins.entries.mode-switcher.allow_gateway_injection: true`, a live host injector, and the calling `session_key`; an accepted return means scheduled, not received.
   The classic CLI queues idle input or puts active-run input in its interrupt queue, so behavior differs by surface. It should be opt-in.
2. **Per-request active projection.** Use public `llm_request` middleware to attach the current enabled-mode snapshot to every outgoing request copy, leaving canonical history and the frozen system prompt alone.
   This removes the dependence on retained history and compaction, but costs work and tokens on every request while modes are active.
   Placement and deduplication need care to avoid breaking cached prefixes and tool/user role structure.
3. **Host-owned session context.** Propose a public, mutable session-instruction API with durable updates, a receipt boundary, resume/undo/compaction rules, and clear precedence.
   This best matches a first-class mode feature. Do not monkeypatch `AIAgent` or private prompt caches to emulate it.

## Reference: phrase matching

- The whole line must match after trimming outer whitespace, compared case-insensitively with Unicode case folding.
- Internal spacing and punctuation count: `keep  it brief`, `keep it brief!`, and `please keep it brief` do not match `keep it brief`.
- Ignored lines: Markdown blockquotes (`>`), lines starting with straight or curly quote marks or backticks, fenced code (three or more backticks or tildes), and indented code (four spaces, or a tab in the leading whitespace). Zero to three leading spaces are allowed.
- A fence closes only with the same marker character, at least as long as the opening, with nothing after it but whitespace. An unclosed fence excludes the rest of the message.
- Only the current plain-string user message is scanned: never history, tool results, or multimodal/list payloads.
- If several lines target one mode, the last one wins and only that action is applied, so superseded `on` lines do not load files.
- Several modes can switch in one message; all changes are saved in one SQLite transaction. A phrase for an invalid mode is skipped and the rest still apply.
- This is a small directive grammar, not a Markdown parser or intent detector. A matching bare line in pasted prose still switches; put examples in a `>` quote or a code fence.

## Reference: state and storage

- Each mode records what the model was last sent for it: off, or a SHA-256 hash of the captured text.
- Captured text is stored once per distinct version in a shared table keyed by that hash; conversation rows hold only the hash. Older rows with inline text are converted on first access.
- Old versions are kept (a few KB per edit) because saved conversations may still use them.
- SQLite transactions keep simultaneous switches consistent.

## Development

Install from a local checkout by linking into the active profile's home (not the default profile's), only if the destination does not already exist:

```sh
mkdir -p "$HERMES_HOME/plugins"
ln -s "$PWD/plugins/mode-switcher" "$HERMES_HOME/plugins/mode-switcher"
hermes plugins enable mode-switcher
```

Core tests and checks (pytest and SQLite only):

```sh
uv sync --all-packages --group dev
uv run --no-sync pytest plugins/mode-switcher/tests/test_mode_switcher.py -q
hermes plugins doctor plugins/mode-switcher --ci
hermes plugins validate plugins/mode-switcher --json
uv build --package hermes-mode-switcher
```

The repository's development workspace is Python 3.14-only because it also contains other plugins; use a separate environment to test this plugin on older Python.

### Runtime integration tests

Five tests exercise the real Hermes loader, dispatch, wire replay, Markdown loading, and host block responses. They skip unless run through the runner (or with `MODE_SWITCHER_HERMES_INTEGRATION=1`):

```sh
.venv/bin/python plugins/mode-switcher/scripts/test_runtime.py \
  --hermes-source /absolute/path/to/hermes-agent \
  --hermes-python /absolute/path/to/hermes-agent/venv/bin/python \
  --scratch "$HERMES_HOME/cache/scratch"
```

- `--hermes-python` must have Hermes' dependencies available, directly or through `hermes_bootstrap`. On Windows use the `Scripts/python.exe` paths.
- The runner uses the invoking interpreter's pytest (`--pytest-python` overrides), a clean child process, third-party plugin autoload disabled, and the plugin-local `pytest.ini`. No `PYTHONPATH` setup is needed.
- Tests use a temporary Hermes home under scratch, never touch your real profile, and make no model calls.
- It checks the imported source and its reported Hermes version: a dirty checkout reporting a version below 0.22.6 is rejected; source archives reporting `unknown` run with a notice.
- Setup failures exit with code 2; test failures keep pytest's exit code.

Verified: v0.22.6 (52 tests, Python 3.11) and v0.23.6 (all 68 tests, Python 3.11).

### Validator note

`hermes plugins validate` warns that `agent.file_safety.raise_if_read_blocked` is a private import. The official plugin guide documents that helper as public, and the plugin keeps using it rather than bypassing Hermes' read guard.

## License

MIT. See [LICENSE](../../LICENSE).
