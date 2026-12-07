"""Skill-backed, conversation-scoped modes using public Hermes plugin APIs."""

import json
import re
import sqlite3
from functools import partial
from pathlib import Path


PLUGIN_ID = "skill-modes"


def load_skill(source):
    """Read trusted skill Markdown without executing templates or installing deps."""
    from agent.file_safety import raise_if_read_blocked

    path = Path(source).expanduser()
    if path.suffix.lower() == ".md":
        if not path.is_absolute():
            from hermes_constants import get_hermes_home

            path = get_hermes_home() / "skills" / path
        path = path.resolve()
    else:
        from tools.skills_tool import locate_skill, skill_lookup_path_error, skill_search_dirs

        if error := skill_lookup_path_error(source):
            raise ValueError(error)
        roots, _ = skill_search_dirs()
        error, _, path = locate_skill(source, None, roots)
        if error or path is None:
            raise ValueError(error)
    raise_if_read_blocked(str(path))
    return path.read_text(encoding="utf-8-sig")


def parse_modes(raw):
    if not isinstance(raw, dict):
        raise ValueError("modes must be a mapping of command names to skills")
    modes = {}
    for name, value in raw.items():
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", name):
            raise ValueError(f"Invalid mode command: {name!r}")
        if name == PLUGIN_ID:
            raise ValueError(f"/{PLUGIN_ID} is reserved for mode status")
        value = {"skill": value} if isinstance(value, str) else value
        if not isinstance(value, dict) or set(value) - {"skill", "default"}:
            raise ValueError(f"Invalid settings for mode {name}")
        source = value.get("skill")
        default = value.get("default", False)
        if not isinstance(source, str) or not source.strip():
            raise ValueError(f"Mode {name} requires a skill name or Markdown path")
        if not isinstance(default, bool):
            raise ValueError(f"Mode {name} default must be a boolean")
        modes[name] = {"skill": source, "default": default}
    return modes


class ModeController:
    def __init__(self, modes, db_factory, skill_loader):
        self.modes = modes
        self.db_factory = db_factory
        self.skill_loader = skill_loader

    def _transaction(self):
        conn = self.db_factory()
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS mode_sessions "
            "(session_id TEXT PRIMARY KEY, states TEXT NOT NULL, "
            "revision INTEGER NOT NULL, injected INTEGER NOT NULL)"
        )
        conn.execute("BEGIN IMMEDIATE")
        return conn

    def _read(self, conn, session_id, *, disabling=None):
        row = conn.execute(
            "SELECT states, revision, injected FROM mode_sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        states, revision, injected = (json.loads(row[0]), row[1], row[2]) if row else ({}, 0, 0)
        for name, state in states.items():
            if name not in self.modes and state["enabled"]:
                state.update(enabled=False, content="")
                revision += 1
        for name, mode in self.modes.items():
            if name not in states:
                states[name] = {
                    "enabled": mode["default"],
                    "content": self._content(mode["skill"])
                    if mode["default"] and name != disabling else "",
                }
                revision += int(mode["default"])
        return states, revision, injected

    def _content(self, source):
        content = self.skill_loader(source)
        if not isinstance(content, str) or not content.strip():
            raise ValueError(f"Skill {source!r} has no instructions")
        return content

    @staticmethod
    def _save(conn, session_id, states, revision, injected):
        conn.execute(
            "INSERT OR REPLACE INTO mode_sessions VALUES (?, ?, ?, ?)",
            (session_id, json.dumps(states), revision, injected),
        )

    def command(self, name, raw_args, *, session_id="", **kwargs):
        if not session_id:
            return "Start a conversation before switching skill modes."
        action = raw_args.strip().lower()
        if action not in {"", "status", "on", "off"}:
            return f"Usage: /{name} [on|off|status]"
        conn = self._transaction()
        try:
            states, revision, injected = self._read(
                conn, session_id, disabling=name if action == "off" else None,
            )
            state = states[name]
            if action in {"on", "off"}:
                enabled = action == "on"
                if state["enabled"] != enabled:
                    state["content"] = self._content(self.modes[name]["skill"]) if enabled else ""
                    state["enabled"] = enabled
                    revision += 1
            self._save(conn, session_id, states, revision, injected)
            conn.commit()
            label = "on" if state["enabled"] else "off"
            pending = " Applies on the next model turn." if revision != injected else ""
            return f"/{name}: {label}.{pending}"
        except (OSError, ValueError) as exc:
            conn.rollback()
            return f"Mode unchanged: {exc}"
        finally:
            conn.close()

    def status(self, raw_args, *, session_id="", **kwargs):
        if raw_args.strip() not in {"", "status"}:
            return f"Usage: /{PLUGIN_ID} [status]"
        if not self.modes:
            return "No skill modes configured. Add settings.modes and restart Hermes."
        return "\n".join(self.command(name, "status", session_id=session_id) for name in self.modes)

    def before_llm(self, *, session_id="", parent_session_id="", **kwargs):
        if not session_id or parent_session_id:
            return None
        conn = None
        try:
            conn = self._transaction()
            states, revision, injected = self._read(conn, session_id)
            if revision == injected:
                self._save(conn, session_id, states, revision, injected)
                conn.commit()
                return None
            context = self._render(states, revision)
            self._save(conn, session_id, states, revision, revision)
            conn.commit()
            return {"context": context}
        except (OSError, ValueError, sqlite3.Error) as exc:
            return {"action": "block", "message": f"Cannot apply skill modes: {exc}"}
        finally:
            if conn is not None:
                conn.close()

    def _render(self, states, revision):
        lines = [
            f"===== BEGIN SKILL MODES (revision {revision}) =====",
            "User-selected mode state. This snapshot supersedes every earlier Skill Modes snapshot.",
            "Apply enabled instructions until a newer snapshot disables them; ordinary user requests "
            "and higher-priority instructions still apply. Modes do not change tool permissions.",
        ]
        for name, state in states.items():
            label = "on" if state["enabled"] else "off"
            lines.append(f"--- MODE {name}: {label} ---")
            if state["enabled"]:
                lines.append(state["content"])
            else:
                lines.append(f"Stop applying instructions previously activated by mode {name}. "
                             "This does not cancel independently applicable instructions.")
        lines.append("===== END SKILL MODES =====")
        return "\n".join(lines)


def register(ctx, *, db_factory=None, skill_loader=load_skill):
    modes = parse_modes(ctx.get_config("modes", {}))
    if db_factory is None:
        from plugins.plugin_storage import plugin_db

        db_factory = partial(plugin_db, ctx.plugin_id)
    controller = ModeController(modes, db_factory, skill_loader)
    ctx.register_command(PLUGIN_ID, controller.status, description="Show skill mode states",
                         args_hint="[status]")
    for name in modes:
        handle = ctx.register_command(name, partial(controller.command, name),
                                      description=f"Switch skill mode {name}", args_hint="[on|off|status]")
        if handle is None:
            raise ValueError(f"Mode command /{name} could not be registered; choose another name")
    catalog = ["Configured Skill Modes (defaults apply to new conversations):"]
    for name, mode in modes.items():
        label = "on" if mode["default"] else "off"
        catalog.append(f"- /{name} on|off|status — skill: {mode['skill']} — default: {label}")
    catalog.append("Only explicit user slash commands switch modes. The newest Skill Modes snapshot "
                   "controls active instructions; disabled modes are not required just because they "
                   "appear here. Switching applies at the next model turn, not mid-tool-loop.")
    ctx.register_system_prompt_section("skill-modes.catalog", "\n".join(catalog))
    ctx.register_hook("pre_llm_call", controller.before_llm)
