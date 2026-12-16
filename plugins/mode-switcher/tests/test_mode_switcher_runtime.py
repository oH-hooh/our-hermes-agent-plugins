"""Opt-in contract checks against an installed Hermes runtime (no model/network)."""

import importlib.util
import inspect
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest


pytestmark = pytest.mark.skipif(
    os.environ.get("MODE_SWITCHER_HERMES_INTEGRATION") != "1",
    reason="Set MODE_SWITCHER_HERMES_INTEGRATION=1 with Hermes on PYTHONPATH",
)
PLUGIN_DIR = Path(__file__).resolve().parents[1]


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    from hermes_constants import set_hermes_home_override, reset_hermes_home_override
    from hermes_cli.plugins import PluginManager

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    token = set_hermes_home_override(tmp_path)
    root = tmp_path / "plugins"
    shutil.copytree(PLUGIN_DIR, root / "mode-switcher", ignore=shutil.ignore_patterns(
        "__pycache__", "*.egg-info", "tests",
    ))
    skill = tmp_path / "skills" / "abc" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: abc\ndescription: Testing\n---\nUse short sentences.", encoding="utf-8")
    config = {
        "plugins": {"entries": {"mode-switcher": {"enabled": True, "settings": {
            "modes": {"mode-abc": {"skill": "abc/SKILL.md",
                                   "on_strings": ["mode abc on"], "off_strings": ["mode abc off"]}},
        }}}},
    }
    # JSON is valid YAML and needs no optional YAML dependency.
    (tmp_path / "config.yaml").write_text(json.dumps(config), encoding="utf-8")
    manager = PluginManager()
    try:
        manifests = manager._scan_directory(root, source="user")
        assert len(manifests) == 1
        manager._load_plugin(manifests[0])
        loaded = manager._plugins["mode-switcher"]
        assert not loaded.error and loaded.enabled
        yield manager
    finally:
        manager.unload("mode-switcher")
        reset_hermes_home_override(token)


def invoke(manager, name, args, session_id="one"):
    from hermes_cli.plugin_command_dispatch import invoke_plugin_command

    return invoke_plugin_command(
        manager._plugin_commands[name]["handler"], args,
        session_id=session_id, session_key="tui:one", platform="tui", source=None,
    )


SYSTEM = "Frozen system prompt."


def build_wire(messages, context, system=SYSTEM):
    from agent.turn_context import build_api_messages

    agent = SimpleNamespace(
        _current_turn_timestamp=datetime.now(timezone.utc),
        _copy_reasoning_content_for_api=lambda *args: None,
        _should_sanitize_tool_calls=lambda: False,
        ephemeral_system_prompt=None,
    )
    kwargs = {}
    # Hermes 0.22.x takes a required moa_config; 1.0 removed it.
    if "moa_config" in inspect.signature(build_api_messages).parameters:
        kwargs["moa_config"] = None
    return build_api_messages(
        agent, messages, current_turn_user_idx=len(messages) - 1,
        ext_prefetch_cache="", plugin_user_context=context,
        active_system_prompt=system, **kwargs,
    )[0]


def test_actual_loader_dispatch_hook_and_wire_replay(runtime):
    from agent.turn_context import compose_user_api_content

    assert runtime.render_system_prompt_sections({"session_id": "one"}) == []
    assert "mode-abc" in runtime._plugin_commands
    assert "next" in invoke(runtime, "mode-abc", "on").lower()
    context = runtime.invoke_hook("pre_llm_call", session_id="one")[0]["context"]
    assert "Available modes: mode-abc (default off)." in context
    assert "mode abc on" not in context  # trigger phrases are not shown to the model
    first = {"role": "user", "content": "First message"}
    sidecar = compose_user_api_content(first["content"], "", context)
    assert sidecar is not None
    first["api_content"] = sidecar
    wire = build_wire([first], context)
    assert "Use short sentences." in wire[-1]["content"]
    assert "Available modes" in wire[-1]["content"]
    assert "description: Testing" not in wire[-1]["content"]  # frontmatter dropped
    assert wire[0]["content"] == SYSTEM
    assert first["content"] == "First message"
    assert runtime.invoke_hook("pre_llm_call", session_id="one") == []

    messages = [first, {"role": "assistant", "content": "Reply"},
                {"role": "user", "content": "Second message"}]
    replay = build_wire(messages, "")
    assert replay[1]["content"] == wire[1]["content"]
    assert replay[-1]["content"] == "Second message"
    assert replay[0]["content"] == SYSTEM

    invoke(runtime, "mode-abc", "off")
    disabled = runtime.invoke_hook("pre_llm_call", session_id="one")[0]["context"]
    off_wire = build_wire(messages, disabled)
    assert "mode-abc: off" in off_wire[-1]["content"]
    assert "Use short sentences." not in off_wire[-1]["content"]
    assert "Use short sentences." in off_wire[1]["content"]  # disable is not erasure
    assert runtime.invoke_hook("pre_llm_call", session_id="one") == []
    assert "mode-abc: off" in invoke(runtime, "mode-switcher", "status")


def test_actual_markdown_path_and_credential_path_refusal(runtime, tmp_path):
    spec = importlib.util.spec_from_file_location("mode_skill_reader", PLUGIN_DIR / "__init__.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert "Use short sentences." in module.load_skill("abc/SKILL.md")
    with pytest.raises(OSError):
        module.load_skill("abc")  # names are not looked up; only Markdown paths load
    alias = tmp_path / "secret-skill.md"
    alias.symlink_to(tmp_path / ".env")
    with pytest.raises(ValueError):
        module.load_skill(str(alias))


def test_actual_text_trigger_hook_and_same_turn_wire(runtime):
    message = {"role": "user", "content": "Mode ABC On\nExplain SQLite."}
    result = runtime.invoke_hook("pre_llm_call", session_id="one", user_message=message["content"])
    assert len(result) == 1
    wire = build_wire([message], result[0]["context"])
    assert "MODE mode-abc: on" in wire[-1]["content"]
    assert "Use short sentences." in wire[-1]["content"]
    assert "Explain SQLite." in wire[-1]["content"]
    assert message["content"] == "Mode ABC On\nExplain SQLite."
    assert "/mode-abc: on" in invoke(runtime, "mode-abc", "status")
    assert runtime.invoke_hook("pre_llm_call", session_id="one", user_message="mode abc on") == []
    disabled = runtime.invoke_hook("pre_llm_call", session_id="one", user_message="mode abc off")
    assert "MODE mode-abc: off" in build_wire([message], disabled[0]["context"])[-1]["content"]


def test_builtin_command_collision_fails_plugin_load(tmp_path, monkeypatch):
    from hermes_cli.plugins import PluginContext, PluginManager

    manager = PluginManager()
    manifests = manager._scan_directory(PLUGIN_DIR.parent, source="user")
    manifest = next(m for m in manifests if m.name == "mode-switcher")
    ctx = PluginContext(manifest, manager)
    monkeypatch.setattr(ctx, "get_config", lambda *args: {"yolo": "abc"})
    spec = importlib.util.spec_from_file_location("collision_modes", PLUGIN_DIR / "__init__.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        with pytest.raises(ValueError, match="could not be registered"):
            module.register(ctx, db_factory=lambda: None)
    finally:
        manager.unload("mode-switcher")


def test_actual_host_runs_turn_when_trigger_mode_file_is_missing(runtime, monkeypatch):
    from agent import turn_context
    from hermes_cli import lifecycle
    from hermes_constants import get_hermes_home

    monkeypatch.setattr(lifecycle, "invoke_hook", runtime.invoke_hook)
    # Delete only the temporary fixture skill, never a real profile's file.
    (get_hermes_home() / "skills" / "abc" / "SKILL.md").unlink()
    agent = SimpleNamespace(session_id="one", model="test")
    blocks = []
    collect_context = getattr(turn_context, "_collect_pre_llm_call_context")
    context = collect_context(
        agent, effective_task_id="test", turn_id="test",
        original_user_message="mode abc on", messages=[],
        conversation_history=None, blocks=blocks,
    )
    assert blocks == []
    assert "mode-abc: not available" in context


def test_actual_host_honors_storage_failure_block(runtime, monkeypatch):
    from agent import turn_context
    from hermes_cli import lifecycle
    from plugins.plugin_storage import plugin_db

    monkeypatch.setattr(lifecycle, "invoke_hook", runtime.invoke_hook)
    invoke(runtime, "mode-abc", "on")
    # Lose the stored text behind an enabled mode: a storage fault, not an invalid file.
    conn = plugin_db("mode-switcher")
    conn.execute("DELETE FROM skill_content")
    conn.commit()
    conn.close()
    agent = SimpleNamespace(session_id="one", model="test")
    blocks = []
    collect_context = getattr(turn_context, "_collect_pre_llm_call_context")
    context = collect_context(
        agent, effective_task_id="test", turn_id="test",
        original_user_message="hello", messages=[],
        conversation_history=None, blocks=blocks,
    )
    assert context == ""
    assert len(blocks) == 1
    assert "Cannot apply skill modes" in blocks[0]
