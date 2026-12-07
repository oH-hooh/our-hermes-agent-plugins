import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest


PLUGIN_DIR = Path(__file__).resolve().parents[1]


@pytest.fixture
def plugin_module():
    path = PLUGIN_DIR / "__init__.py"
    assert path.exists(), "Skill Modes plugin has not been implemented"
    spec = importlib.util.spec_from_file_location(
        "skill_modes", path, submodule_search_locations=[str(PLUGIN_DIR)]
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Context:
    def __init__(self, modes):
        self.modes = modes
        self.plugin_id = "skill-modes"
        self.commands = {}
        self.hooks = {}
        self.sections = {}

    def get_config(self, key, default=None):
        return self.modes if key == "modes" else default

    def register_command(self, name, handler, **kwargs):
        self.commands[name] = handler
        return SimpleNamespace(dispose=lambda: None)

    def register_hook(self, name, handler):
        self.hooks[name] = handler

    def register_system_prompt_section(self, name, content, **kwargs):
        self.sections[name] = content


def make_plugin(module, tmp_path, modes):
    import sqlite3

    ctx = Context(modes)
    module.register(
        ctx,
        db_factory=lambda: sqlite3.connect(tmp_path / "modes.db"),
        skill_loader=lambda name: Path(name).read_text(encoding="utf-8"),
    )
    return ctx


def test_toggle_injects_skill_once_and_off_supersedes_it(plugin_module, tmp_path):
    skill = tmp_path / "SKILL.md"
    skill.write_text("---\nname: abc\n---\nAnswer in short sentences.", encoding="utf-8")
    ctx = make_plugin(plugin_module, tmp_path, {"mode-abc": str(skill)})
    assert "mode-abc" in ctx.commands
    catalog = next(iter(ctx.sections.values()))
    assert "/mode-abc" in catalog
    assert "default: off" in catalog

    hook = ctx.hooks["pre_llm_call"]
    assert hook(session_id="one") is None
    reply = ctx.commands["mode-abc"]("on", session_id="one")
    assert "next" in reply.lower()
    injection = hook(session_id="one")["context"]
    assert "BEGIN SKILL MODES" in injection
    assert "mode-abc: on" in injection
    assert "Answer in short sentences." in injection
    assert "END SKILL MODES" in injection
    assert hook(session_id="one") is None

    ctx.commands["mode-abc"]("off", session_id="one")
    disabled = hook(session_id="one")["context"]
    assert "mode-abc: off" in disabled
    assert "Stop applying" in disabled
    assert "Answer in short sentences." not in disabled
    assert hook(session_id="one") is None


def test_new_settings_reconcile_existing_session(plugin_module, tmp_path):
    skill = tmp_path / "SKILL.md"
    skill.write_text("Be concise.", encoding="utf-8")
    old = make_plugin(plugin_module, tmp_path, {"old-mode": str(skill)})
    old.commands["old-mode"]("on", session_id="one")
    old.hooks["pre_llm_call"](session_id="one")
    new = make_plugin(plugin_module, tmp_path, {
        "new-mode": {"skill": str(skill), "default": True},
    })
    context = new.hooks["pre_llm_call"](session_id="one")["context"]
    assert "old-mode: off" in context
    assert "new-mode: on" in context
    assert "Be concise." in context
    assert new.hooks["pre_llm_call"](session_id="one") is None


def test_removing_all_modes_cancels_active_instructions(plugin_module, tmp_path):
    skill = tmp_path / "SKILL.md"
    skill.write_text("Be concise.", encoding="utf-8")
    old = make_plugin(plugin_module, tmp_path, {"mode-abc": str(skill)})
    old.commands["mode-abc"]("on", session_id="one")
    old.hooks["pre_llm_call"](session_id="one")
    new = make_plugin(plugin_module, tmp_path, {})
    assert "mode-abc: off" in new.hooks["pre_llm_call"](session_id="one")["context"]


def test_missing_default_on_skill_blocks_instead_of_silently_ignoring_mode(plugin_module, tmp_path):
    ctx = make_plugin(plugin_module, tmp_path, {
        "mode-abc": {"skill": str(tmp_path / "missing.md"), "default": True},
    })
    result = ctx.hooks["pre_llm_call"](session_id="one")
    assert result["action"] == "block"
    assert "missing.md" in result["message"]


def test_defaults_persist_and_sessions_are_isolated(plugin_module, tmp_path):
    skill = tmp_path / "SKILL.md"
    skill.write_text("Be concise.", encoding="utf-8")
    modes = {"mode-abc": {"skill": str(skill), "default": True}}
    ctx = make_plugin(plugin_module, tmp_path, modes)
    assert "mode-abc: on" in ctx.hooks["pre_llm_call"](session_id="one")["context"]
    ctx.commands["mode-abc"]("off", session_id="one")
    restarted = make_plugin(plugin_module, tmp_path, modes)
    assert "mode-abc: off" in restarted.hooks["pre_llm_call"](session_id="one")["context"]
    assert "mode-abc: on" in restarted.hooks["pre_llm_call"](session_id="two")["context"]
    assert restarted.hooks["pre_llm_call"](session_id="one") is None


def test_idempotent_commands_coalesce_and_preserve_other_enabled_modes(plugin_module, tmp_path):
    skill = tmp_path / "SKILL.md"
    skill.write_text("Be concise.", encoding="utf-8")
    ctx = make_plugin(plugin_module, tmp_path, {"mode-a": str(skill), "mode-b": str(skill)})
    ctx.commands["mode-a"]("on", session_id="one")
    ctx.commands["mode-a"]("on", session_id="one")
    ctx.commands["mode-b"]("on", session_id="one")
    ctx.commands["mode-b"]("off", session_id="one")
    context = ctx.hooks["pre_llm_call"](session_id="one")["context"]
    assert "revision 3" in context
    assert "mode-a: on" in context and "mode-b: off" in context
    assert context.count("Be concise.") == 1
    ctx.commands["mode-a"]("on", session_id="one")
    assert ctx.hooks["pre_llm_call"](session_id="one") is None


def test_skill_content_is_frozen_until_reenabled(plugin_module, tmp_path):
    skill = tmp_path / "SKILL.md"
    skill.write_text("Original instructions", encoding="utf-8")
    ctx = make_plugin(plugin_module, tmp_path, {"mode-abc": str(skill)})
    ctx.commands["mode-abc"]("on", session_id="one")
    skill.write_text("Updated instructions", encoding="utf-8")
    assert "Original instructions" in ctx.hooks["pre_llm_call"](session_id="one")["context"]
    ctx.commands["mode-abc"]("off", session_id="one")
    ctx.commands["mode-abc"]("on", session_id="one")
    assert "Updated instructions" in ctx.hooks["pre_llm_call"](session_id="one")["context"]


def test_bad_skill_does_not_change_state(plugin_module, tmp_path):
    skill = tmp_path / "SKILL.md"
    skill.write_text(" \n", encoding="utf-8")
    ctx = make_plugin(plugin_module, tmp_path, {"mode-abc": str(skill)})
    assert "unchanged" in ctx.commands["mode-abc"]("on", session_id="one")
    assert "off" in ctx.commands["mode-abc"]("status", session_id="one")
    assert ctx.hooks["pre_llm_call"](session_id="one") is None
    skill.unlink()
    assert "unchanged" in ctx.commands["mode-abc"]("on", session_id="one")


def test_command_usage_and_unbound_or_child_hooks(plugin_module, tmp_path):
    skill = tmp_path / "SKILL.md"
    skill.write_text("Be concise.", encoding="utf-8")
    ctx = make_plugin(plugin_module, tmp_path, {"mode-abc": str(skill)})
    assert "Start a conversation" in ctx.commands["mode-abc"]("on")
    assert "Usage:" in ctx.commands["mode-abc"]("maybe", session_id="one")
    assert ctx.hooks["pre_llm_call"]() is None
    assert ctx.hooks["pre_llm_call"](session_id="child", parent_session_id="one") is None
    assert "Usage:" in ctx.commands["skill-modes"]("maybe", session_id="one")
    assert "/mode-abc: off" in ctx.commands["skill-modes"]("", session_id="one")
    empty = make_plugin(plugin_module, tmp_path, {})
    assert "No skill modes" in empty.commands["skill-modes"]("")


@pytest.mark.parametrize("modes", [
    [], {"Bad Name": "abc"}, {"skill-modes": "abc"}, {"mode-abc": " "},
    {"mode-abc": {"skill": "abc", "default": "off"}},
    {"mode-abc": {"skill": "abc", "other": True}},
])
def test_invalid_config_is_rejected(plugin_module, modes):
    with pytest.raises(ValueError):
        plugin_module.parse_modes(modes)


def test_concurrent_mode_switches_do_not_lose_updates(plugin_module, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    skill = tmp_path / "SKILL.md"
    skill.write_text("Be concise.", encoding="utf-8")
    ctx = make_plugin(plugin_module, tmp_path, {"mode-a": str(skill), "mode-b": str(skill)})
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(ctx.commands[name], "on", session_id="one")
                   for name in ("mode-a", "mode-b")]
        assert all("on" in future.result(timeout=5) for future in futures)
    context = ctx.hooks["pre_llm_call"](session_id="one")["context"]
    assert "mode-a: on" in context and "mode-b: on" in context


def test_changed_default_does_not_change_existing_conversation(plugin_module, tmp_path):
    skill = tmp_path / "SKILL.md"
    skill.write_text("Be concise.", encoding="utf-8")
    old = make_plugin(plugin_module, tmp_path, {"mode-abc": str(skill)})
    assert old.hooks["pre_llm_call"](session_id="one") is None
    new = make_plugin(plugin_module, tmp_path, {
        "mode-abc": {"skill": str(skill), "default": True},
    })
    assert new.hooks["pre_llm_call"](session_id="one") is None
    assert "mode-abc: on" in new.hooks["pre_llm_call"](session_id="two")["context"]


def test_unreadable_default_on_mode_can_be_disabled(plugin_module, tmp_path):
    ctx = make_plugin(plugin_module, tmp_path, {
        "mode-abc": {"skill": str(tmp_path / "missing.md"), "default": True},
    })
    assert ctx.hooks["pre_llm_call"](session_id="one")["action"] == "block"
    assert "/mode-abc: off" in ctx.commands["mode-abc"]("off", session_id="one")
    assert "mode-abc: off" in ctx.hooks["pre_llm_call"](session_id="one")["context"]
