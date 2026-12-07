"""Opt-in contract checks against an installed Hermes runtime (no model/network)."""

import importlib.util
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest


pytestmark = pytest.mark.skipif(
    os.environ.get("SKILL_MODES_HERMES_INTEGRATION") != "1",
    reason="Set SKILL_MODES_HERMES_INTEGRATION=1 with Hermes on PYTHONPATH",
)
PLUGIN_DIR = Path(__file__).resolve().parents[1]


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    from hermes_constants import set_hermes_home_override, reset_hermes_home_override
    from hermes_cli.plugins import PluginManager

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    token = set_hermes_home_override(tmp_path)
    root = tmp_path / "plugins"
    shutil.copytree(PLUGIN_DIR, root / "skill-modes", ignore=shutil.ignore_patterns(
        "__pycache__", "*.egg-info", "tests",
    ))
    skill = tmp_path / "skills" / "abc" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: abc\ndescription: Testing\n---\nUse short sentences.", encoding="utf-8")
    config = {
        "plugins": {"entries": {"skill-modes": {"enabled": True, "settings": {
            "modes": {"mode-abc": "abc/SKILL.md"},
        }}}},
    }
    # JSON is valid YAML and needs no optional YAML dependency.
    (tmp_path / "config.yaml").write_text(json.dumps(config), encoding="utf-8")
    manager = PluginManager()
    try:
        manifests = manager._scan_directory(root, source="user")
        assert len(manifests) == 1
        manager._load_plugin(manifests[0])
        loaded = manager._plugins["skill-modes"]
        assert not loaded.error and loaded.enabled
        yield manager
    finally:
        manager.unload("skill-modes")
        reset_hermes_home_override(token)


def invoke(manager, name, args, session_id="one"):
    from hermes_cli.plugin_command_dispatch import invoke_plugin_command

    return invoke_plugin_command(
        manager._plugin_commands[name]["handler"], args,
        session_id=session_id, session_key="tui:one", platform="tui", source=None,
    )


def build_wire(messages, context, catalog):
    from agent.turn_context import build_api_messages

    agent = SimpleNamespace(
        _current_turn_timestamp=datetime.now(timezone.utc),
        _copy_reasoning_content_for_api=lambda *args: None,
        _should_sanitize_tool_calls=lambda: False,
        ephemeral_system_prompt=None,
    )
    return build_api_messages(
        agent, messages, current_turn_user_idx=len(messages) - 1,
        ext_prefetch_cache="", plugin_user_context=context, moa_config=None,
        active_system_prompt=catalog,
    )[0]


def test_actual_loader_dispatch_hook_and_wire_replay(runtime):
    from agent.turn_context import compose_user_api_content

    sections = runtime.render_system_prompt_sections({"session_id": "one"})
    assert len(sections) == 1
    catalog = sections[0].content
    assert "default: off" in catalog
    assert "mode-abc" in runtime._plugin_commands
    assert runtime.invoke_hook("pre_llm_call", session_id="one") == []
    assert "next" in invoke(runtime, "mode-abc", "on").lower()
    context = runtime.invoke_hook("pre_llm_call", session_id="one")[0]["context"]
    first = {"role": "user", "content": "First message"}
    sidecar = compose_user_api_content(first["content"], "", context)
    assert sidecar is not None
    first["api_content"] = sidecar
    wire = build_wire([first], context, catalog)
    assert "Use short sentences." in wire[-1]["content"]
    assert wire[0]["content"] == catalog
    assert first["content"] == "First message"
    assert runtime.invoke_hook("pre_llm_call", session_id="one") == []

    messages = [first, {"role": "assistant", "content": "Reply"},
                {"role": "user", "content": "Second message"}]
    replay = build_wire(messages, "", catalog)
    assert replay[1]["content"] == wire[1]["content"]
    assert replay[-1]["content"] == "Second message"
    assert replay[0]["content"] == catalog

    invoke(runtime, "mode-abc", "off")
    disabled = runtime.invoke_hook("pre_llm_call", session_id="one")[0]["context"]
    off_wire = build_wire(messages, disabled, catalog)
    assert "mode-abc: off" in off_wire[-1]["content"]
    assert "Use short sentences." not in off_wire[-1]["content"]
    assert "Use short sentences." in off_wire[1]["content"]  # disable is not erasure
    assert runtime.invoke_hook("pre_llm_call", session_id="one") == []
    assert "mode-abc: off" in invoke(runtime, "skill-modes", "status")


def test_actual_skill_lookup_and_credential_path_refusal(runtime, tmp_path):
    spec = importlib.util.spec_from_file_location("mode_skill_reader", PLUGIN_DIR / "__init__.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert "Use short sentences." in module.load_skill("abc")
    assert "Use short sentences." in module.load_skill("abc/SKILL.md")
    with pytest.raises(ValueError):
        module.load_skill("../abc")
    alias = tmp_path / "secret-skill.md"
    alias.symlink_to(tmp_path / ".env")
    with pytest.raises(ValueError):
        module.load_skill(str(alias))


def test_builtin_command_collision_fails_plugin_load(tmp_path, monkeypatch):
    from hermes_cli.plugins import PluginContext, PluginManager

    manager = PluginManager()
    manifests = manager._scan_directory(PLUGIN_DIR.parent, source="user")
    manifest = next(m for m in manifests if m.name == "skill-modes")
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
        manager.unload("skill-modes")
