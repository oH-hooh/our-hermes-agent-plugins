"""Expose Markdown instruction files as conversation-scoped modes.

Commands save mode state in SQLite; the next pre-LLM hook emits an update listing
only the modes whose state differs from what the model was last sent. Nothing is
added to the system prompt: the list of available modes travels in the first user
message this process handles for each session (a new thread or a resumed one).
"""

import hashlib
import json
import logging
import re
import sqlite3
from functools import partial
from pathlib import Path


PLUGIN_ID = "mode-switcher"
logger = logging.getLogger(__name__)


def _text_hash(text):
    """Key skill text in shared storage; also identifies what the model was sent."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_skill(source):
    """Read a configured Markdown file's raw text.

    Relative paths use the active profile's skills directory. The format rules
    (``.md`` only, frontmatter dropped, nonblank body) are applied by the controller
    so they hold for any loader. Templates and linked resources are not expanded.
    """
    from agent.file_safety import raise_if_read_blocked

    path = Path(source).expanduser()
    if not path.is_absolute():
        from hermes_constants import get_hermes_home

        path = get_hermes_home() / "skills" / path
    path = path.resolve()
    # Check the resolved target so a Markdown symlink cannot bypass the read guard.
    raise_if_read_blocked(str(path))
    return path.read_text(encoding="utf-8-sig")


def strip_frontmatter(text):
    """Drop a leading frontmatter block without parsing it.

    Frontmatter is recognized by its delimiters only: a first line of ``---`` and a
    later line of ``---`` or ``...``. Its contents are never read. Without a closing
    delimiter there is no frontmatter, and the whole text is instructions.
    """
    lines = text.splitlines(keepends=True)
    if lines and lines[0].strip() == "---":
        for index, line in enumerate(lines[1:], 1):
            if line.strip() in ("---", "..."):
                return "".join(lines[index + 1:])
    return text


def parse_modes(raw):
    """Validate settings.modes and normalize shorthand strings to settings dicts.

    Results include skill, default, and normalized on_strings/off_strings lists.
    Configuration is checked here; skill files are read only when enabling modes.
    """
    if not isinstance(raw, dict):
        raise ValueError("modes must be a mapping of command names to skills")
    modes = {}
    triggers = {}
    for name, value in raw.items():
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", name):
            raise ValueError(f"Invalid mode command: {name!r}")
        if name == PLUGIN_ID:
            raise ValueError(f"/{PLUGIN_ID} is reserved for mode status")
        value = {"skill": value} if isinstance(value, str) else value
        if not isinstance(value, dict) or set(value) - {"skill", "default", "on_strings", "off_strings"}:
            raise ValueError(f"Invalid settings for mode {name}")
        source = value.get("skill")
        default = value.get("default", False)
        if not isinstance(source, str) or not source.strip():
            raise ValueError(f"Mode {name} requires a Markdown (.md) path")
        if not isinstance(default, bool):
            raise ValueError(f"Mode {name} default must be a boolean")
        modes[name] = {"skill": source, "default": default}
        for field in ("on_strings", "off_strings"):
            phrases = value.get(field, [])
            if not isinstance(phrases, list) or any(
                not isinstance(phrase, str) or not phrase.strip()
                or len(phrase.splitlines()) != 1 for phrase in phrases
            ):
                raise ValueError(f"Mode {name} {field} must be a list of nonblank single-line strings")
            modes[name][field] = list(dict.fromkeys(phrase.strip().casefold() for phrase in phrases))
            for phrase in modes[name][field]:
                if phrase in triggers:
                    raise ValueError(f"Conflicting trigger {phrase!r}: {triggers[phrase]} and {name}.{field}")
                triggers[phrase] = f"{name}.{field}"
    return modes


class ModeController:
    """Persist per-session switches and emit updates for changed modes only.

    Each session stores states[name] = {"enabled": bool, "hash": str, "sent": str|None}.
    ``hash`` is ``""`` when off, else the key of the skill text captured on enable
    in the shared ``skill_content`` table; each distinct text is stored once for all
    sessions. Later file edits produce a new key, so they do not change active modes.
    ``sent`` is the hash last emitted by the hook (``None`` = unknown), not proof
    that the model received or followed it. A mode is pending while ``hash != sent``. ``revision`` counts emitted updates; the legacy
    ``injected`` column is kept equal to it for schema compatibility.
    The database factory and skill loader are replaceable for isolated tests.
    """

    def __init__(self, modes, db_factory, skill_loader):
        self.modes = modes
        self.db_factory = db_factory
        self.skill_loader = skill_loader
        # Sessions whose first turn in this process already carried the mode list.
        # In memory on purpose: a restarted process (resume) announces again.
        self.announced = set()
        self.triggers = {
            phrase: (name, field == "on_strings")
            for name, mode in modes.items()
            for field in ("on_strings", "off_strings")
            for phrase in mode[field]
        }

    def _transaction(self):
        """Open a connection and reserve the SQLite writer before reading state."""
        conn = self.db_factory()
        # Wait up to five seconds for another command/hook to finish its write.
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS mode_sessions "
            "(session_id TEXT PRIMARY KEY, states TEXT NOT NULL, "
            "revision INTEGER NOT NULL, injected INTEGER NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS skill_content (hash TEXT PRIMARY KEY, text TEXT NOT NULL)"
        )
        # Serialize read-modify-write operations to avoid losing concurrent switches.
        conn.execute("BEGIN IMMEDIATE")
        return conn

    def _read(self, conn, session_id, *, disabling=()):
        """Read and reconcile session state with the current configured mode map.

        Defaults initialize only previously unseen names, not existing switches.
        ``disabling`` skips loading those modes' default-on skills during off switches,
        allowing the user to disable even a missing or unreadable default skill.
        Changes stay in memory until the caller saves and commits the transaction.
        """
        row = conn.execute(
            "SELECT states, revision, injected FROM mode_sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        states, revision = {}, 0
        if row:
            states, revision, injected = json.loads(row[0]), row[1], row[2]
            for state in states.values():
                if "hash" not in state:
                    # Rows from inline-content versions: move text to shared storage.
                    content = state.pop("content", "")
                    state["hash"] = self._store(conn, content) if state["enabled"] else ""
                if "sent" not in state:
                    # Rows from full-snapshot versions: an emitted row matches its
                    # states; otherwise the last emitted state per mode is unknown.
                    state["sent"] = state["hash"] if revision == injected else None
        # Keep removed names as off tombstones so earlier instructions get cancelled.
        for name, state in states.items():
            if name not in self.modes and state["enabled"]:
                state.update(enabled=False, hash="")
        for name, mode in self.modes.items():
            if name not in states:
                # A new conversation has been sent nothing, so a new off entry is current.
                key = ""
                if mode["default"] and name not in disabling:
                    try:
                        key = self._capture(conn, mode["skill"])
                    except (OSError, ValueError) as exc:
                        # An invalid file is left out instead of blocking the conversation.
                        logger.warning("Mode %s starts off: %s", name, exc)
                states[name] = {"enabled": bool(key), "hash": key, "sent": ""}
        return states, revision

    @staticmethod
    def _store(conn, text):
        """Add text to shared storage inside the caller's transaction; return its key."""
        key = _text_hash(text)
        conn.execute("INSERT OR IGNORE INTO skill_content VALUES (?, ?)", (key, text))
        return key

    def _instructions(self, source):
        """Return a mode file's instructions, or raise ValueError/OSError if it is invalid.

        Only ``.md`` files are accepted. Frontmatter is dropped unparsed; the rest is
        kept verbatim and must not be blank.
        """
        if Path(source).suffix.lower() != ".md":
            raise ValueError(f"{source!r} is not a .md file")
        content = self.skill_loader(source)
        if not isinstance(content, str):
            raise ValueError(f"{source!r} could not be read as text")
        body = strip_frontmatter(content)
        if not body.strip():
            raise ValueError(f"{source!r} has no instructions outside its frontmatter")
        return body

    def _capture(self, conn, source):
        """Load and store a mode's instructions; return their key."""
        return self._store(conn, self._instructions(source))

    def _catalog(self, states):
        """List the modes the model can be told about, checking each file now.

        A mode that is on stays listed (its captured text is what applies); a mode that
        is off is listed only if its file is currently valid.
        """
        available = []
        for name, mode in self.modes.items():
            if not states[name]["enabled"]:
                try:
                    self._instructions(mode["skill"])
                except (OSError, ValueError) as exc:
                    logger.warning("Mode %s left out of this conversation's mode list: %s", name, exc)
                    continue
            available.append(f"{name} (default {'on' if mode['default'] else 'off'})")
        if not available:
            return []
        return [
            f"Available modes: {', '.join(available)}.",
            "Mode Switcher blocks in the conversation say which modes are on; "
            "users switch modes with /<mode> on|off, or toggle with /<mode>.",
        ]

    def _switch(self, conn, states, name, enabled):
        """Apply one idempotent switch; load successfully before mutating state."""
        state = states[name]
        if state["enabled"] != enabled:
            key = self._capture(conn, self.modes[name]["skill"]) if enabled else ""
            state.update(enabled=enabled, hash=key)

    def _message_switches(self, user_message):
        """Match bare lines, excluding fenced/indented code and quoted lines.

        This is a deliberately small directive grammar, not a Markdown parser.
        Non-string (including multimodal) messages are not interpreted.
        """
        switches = {}
        if isinstance(user_message, str):
            fence = None
            for line in user_message.splitlines():
                if line.startswith("    ") or "\t" in line[:len(line) - len(line.lstrip())]:
                    continue
                stripped = line.strip()
                marker = re.match(r"(`{3,}|~{3,})(.*)$", stripped)
                if fence:
                    if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                        fence = None
                    continue
                if marker:
                    fence = marker[1]
                    continue
                if stripped.startswith((">", "'", '"', "`", "“", "‘")):
                    continue
                match = self.triggers.get(stripped.casefold())
                if match:
                    name, enabled = match
                    switches[name] = enabled
        return switches

    @staticmethod
    def _save(conn, session_id, states, revision):
        """Write the complete session row without committing the caller's transaction."""
        conn.execute(
            "INSERT OR REPLACE INTO mode_sessions VALUES (?, ?, ?, ?)",
            (session_id, json.dumps(states), revision, revision),
        )

    def command(self, name, raw_args, *, session_id="", **kwargs):
        """Handle /mode [on|off|status]; no argument toggles the mode.

        Save changes without starting inference. Repeated on/off is a no-op;
        skill-loading errors roll back the switch and return a user-facing error.
        Extra keyword arguments are host dispatch metadata unused here.
        """
        if not session_id:
            return "Start a conversation before switching skill modes."
        action = raw_args.strip().lower()
        if action not in {"", "status", "on", "off"}:
            return f"Usage: /{name} [on|off|status]"
        conn = self._transaction()
        try:
            states, revision = self._read(
                conn, session_id, disabling={name} if action == "off" else (),
            )
            state = states[name]
            if not action:
                action = "off" if state["enabled"] else "on"
            if action in {"on", "off"}:
                self._switch(conn, states, name, action == "on")
            self._save(conn, session_id, states, revision)
            conn.commit()
            label = "on" if state["enabled"] else "off"
            pending = " Applies on the next model turn." if state["hash"] != state["sent"] else ""
            return f"/{name}: {label}.{pending}"
        except (OSError, ValueError) as exc:
            conn.rollback()
            return f"Mode unchanged: {exc}"
        finally:
            conn.close()

    def status(self, raw_args, *, session_id="", **kwargs):
        """Report configured modes; ``refresh`` first marks active modes for resending.

        Refresh recovers instructions lost to compaction or undo: the next turn
        re-emits the mode list and every enabled mode's full text.
        """
        action = raw_args.strip().lower()
        if action not in {"", "status", "refresh"}:
            return f"Usage: /{PLUGIN_ID} [status|refresh]"
        if not self.modes:
            return "No skill modes configured. Add settings.modes and restart Hermes."
        if action == "refresh":
            if not session_id:
                return "Start a conversation before refreshing skill modes."
            conn = self._transaction()
            try:
                states, revision = self._read(conn, session_id)
                for state in states.values():
                    if state["enabled"]:
                        state["sent"] = None
                self._save(conn, session_id, states, revision)
                conn.commit()
            except (OSError, ValueError) as exc:
                conn.rollback()
                return f"Refresh failed: {exc}"
            finally:
                conn.close()
            self.announced.discard(session_id)
        lines = []
        for name, mode in self.modes.items():
            line = self.command(name, "status", session_id=session_id)
            try:
                self._instructions(mode["skill"])
            except (OSError, ValueError) as exc:
                line += f" Unavailable: {exc}"
            lines.append(line)
        return "\n".join(lines)

    def before_llm(self, *, session_id="", parent_session_id="", user_message=None, **kwargs):
        """Return pending context, no update, or a blocking error to Hermes.

        Multiple switches before this hook coalesce: only modes whose final state
        differs from what was last sent are emitted. Message directives apply in
        this transaction before the same turn's update; a directive for a mode whose
        file is invalid is skipped (the mode stays off, and the model is told so) while
        the rest apply and the turn runs. The first turn this process
        handles for a session also carries the list of available modes, checked
        against the files at that moment. Unchanged modes rely on earlier updates
        remaining in history; this controller does not detect history loss through
        compaction or undo (see ``/mode-switcher refresh``).
        """
        # Do not automatically apply modes to child agents with separate sessions.
        if not session_id or parent_session_id:
            return None
        conn = None
        first = session_id not in self.announced
        try:
            switches = self._message_switches(user_message)
            conn = self._transaction()
            states, revision = self._read(
                conn, session_id, disabling={name for name, enabled in switches.items() if not enabled},
            )
            skipped = []
            for name, enabled in switches.items():
                try:
                    self._switch(conn, states, name, enabled)
                except (OSError, ValueError) as exc:
                    # _switch loads before mutating, so a failed "on" leaves the mode as it was.
                    logger.warning("Mode %s trigger skipped: %s", name, exc)
                    skipped.append(name)
            changed = [name for name, state in states.items() if state["hash"] != state["sent"]]
            catalog = self._catalog(states) if first else []
            if not changed and not catalog and not skipped:
                self._save(conn, session_id, states, revision)
                conn.commit()
                self.announced.add(session_id)
                return None
            if changed:
                revision += 1
            context = self._render(conn, states, changed, revision, catalog, skipped)
            # Record emission, not acknowledged delivery. A later veto/crash can lose
            # this update: plugin storage and provider delivery are not atomic.
            for name in changed:
                states[name]["sent"] = states[name]["hash"]
            self._save(conn, session_id, states, revision)
            conn.commit()
            self.announced.add(session_id)
            return {"context": context}
        except (OSError, ValueError, sqlite3.Error) as exc:
            # Storage failures (not invalid files) fail closed rather than run a turn
            # whose mode state is unknown.
            return {"action": "block", "message": f"Cannot apply skill modes: {exc}"}
        finally:
            if conn is not None:
                conn.close()

    def _render(self, conn, states, changed, revision, catalog=(), skipped=()):
        """Render the optional mode list, changed modes, skipped switches, and a summary.

        Unchanged modes are named in the summary but their text is not repeated.
        Disabling asks the model to stop applying mode instructions; it does not
        erase history, revoke tools, or cancel independently loaded instructions.
        """
        lines = [f"===== BEGIN MODE SWITCHER{f' (update {revision})' if changed else ''} ====="]
        lines.extend(catalog)
        if changed:
            lines += [
                "User-selected mode changes. Only the modes below changed; every other mode keeps "
                "the state from its most recent Mode Switcher update.",
                "Apply enabled mode instructions until a later update turns that mode off; ordinary user "
                "requests and higher-priority instructions still apply. Modes do not change tool permissions.",
            ]
        for name in changed:
            state = states[name]
            label = "on" if state["enabled"] else "off"
            lines.append(f"--- MODE {name}: {label} ---")
            if state["enabled"]:
                row = conn.execute(
                    "SELECT text FROM skill_content WHERE hash = ?", (state["hash"],),
                ).fetchone()
                if row is None:
                    raise ValueError(f"Stored instructions for mode {name} are missing; "
                                     f"run /{name} off, then /{name} on")
                lines.append(row[0])
            else:
                lines.append(f"Stop applying instructions previously activated by mode {name}. "
                             "This does not cancel independently applicable instructions.")
        for name in skipped:
            lines.append(f"--- MODE {name}: not available ---")
            lines.append(f"The user asked to turn on mode {name}, but its file is invalid, so its state "
                         "did not change. If relevant, tell the user that /mode-switcher shows why.")
        active = [name for name, state in states.items() if state["enabled"]]
        label = "Modes on after this update" if changed else "Modes on"
        lines.append(f"{label}: {', '.join(active) or 'none'}.")
        lines.append("===== END MODE SWITCHER =====")
        return "\n".join(lines)


def register(ctx, *, db_factory=None, skill_loader=load_skill):
    """Wire configuration into commands and a turn hook; nothing enters the system prompt."""
    modes = parse_modes(ctx.get_config("modes", {}))
    if db_factory is None:
        from plugins.plugin_storage import plugin_db

        # Hermes supplies profile-local storage namespaced by this plugin's id.
        db_factory = partial(plugin_db, ctx.plugin_id)
    controller = ModeController(modes, db_factory, skill_loader)
    ctx.register_command(PLUGIN_ID, controller.status,
                         description="Show skill mode states, or resend active modes",
                         args_hint="[status|refresh]")
    for name in modes:
        # Bind the name now; Hermes supplies arguments and session metadata later.
        handle = ctx.register_command(name, partial(controller.command, name),
                                      description=f"Toggle skill mode {name}", args_hint="[on|off|status]")
        if handle is None:
            raise ValueError(f"Mode command /{name} could not be registered; choose another name")
    ctx.register_hook("pre_llm_call", controller.before_llm)
