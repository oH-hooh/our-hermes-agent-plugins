import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest


PLUGIN_DIR = Path(__file__).resolve().parents[1]


@pytest.fixture
def plugin_module():
    path = PLUGIN_DIR / "__init__.py"
    assert path.exists(), "Mode Switcher plugin has not been implemented"
    spec = importlib.util.spec_from_file_location(
        "mode_switcher", path, submodule_search_locations=[str(PLUGIN_DIR)]
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Context:
    def __init__(self, modes):
        self.modes = modes
        self.plugin_id = "mode-switcher"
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
    assert ctx.sections == {}  # nothing is added to the system prompt

    hook = ctx.hooks["pre_llm_call"]
    first = hook(session_id="one")["context"]
    assert "Available modes: mode-abc (default off)." in first
    assert str(skill) not in first and "MODE mode-abc" not in first
    assert "Modes on: none." in first
    assert hook(session_id="one") is None
    reply = ctx.commands["mode-abc"]("on", session_id="one")
    assert "next" in reply.lower()
    injection = hook(session_id="one")["context"]
    assert "BEGIN MODE SWITCHER" in injection
    assert "mode-abc: on" in injection
    assert "Answer in short sentences." in injection
    assert "name: abc" not in injection  # frontmatter is dropped, never sent
    assert "Available modes" not in injection  # the list is sent once per process
    assert "END MODE SWITCHER" in injection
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


def test_invalid_default_on_mode_is_left_out_instead_of_blocking(plugin_module, tmp_path):
    ctx = make_plugin(plugin_module, tmp_path, {
        "mode-abc": {"skill": str(tmp_path / "missing.md"), "default": True},
    })
    assert ctx.hooks["pre_llm_call"](session_id="one") is None  # no valid modes: nothing to say
    assert "/mode-abc: off" in ctx.commands["mode-abc"]("status", session_id="one")
    assert "Unavailable:" in ctx.commands["mode-switcher"]("", session_id="one")


@pytest.mark.parametrize("name, text", [
    ("rules.txt", "Be concise."),
    ("rules.md", "---\nname: abc\ndescription: x\n---\n \n"),
    ("rules.md", " \n"),
])
def test_invalid_mode_files_are_not_included(plugin_module, tmp_path, name, text):
    bad = tmp_path / name
    bad.write_text(text, encoding="utf-8")
    good = tmp_path / "good.md"
    good.write_text("Be concise.", encoding="utf-8")
    ctx = make_plugin(plugin_module, tmp_path, {
        "bad": {"skill": str(bad), "default": True},
        "good": str(good),
    })
    first = ctx.hooks["pre_llm_call"](session_id="one")["context"]
    assert "Available modes: good (default off)." in first
    assert "bad" not in first
    assert "unchanged" in ctx.commands["bad"]("on", session_id="one")
    assert "/bad: off" in ctx.commands["bad"]("status", session_id="one")


def test_markdown_without_frontmatter_is_injected_whole(plugin_module, tmp_path):
    skill = tmp_path / "pirate.MD"
    text = "# Pirate\n\nTalk like a pirate.\n---\nSay aye.\n"
    skill.write_text(text, encoding="utf-8")
    ctx = make_plugin(plugin_module, tmp_path, {"pirate": {"skill": str(skill), "default": True}})
    assert text in ctx.hooks["pre_llm_call"](session_id="one")["context"]


@pytest.mark.parametrize("text, body", [
    ("---\nname: a\n---\nBody.", "Body."),
    ("---\nname: [unclosed\n...\nBody.", "Body."),  # contents are never parsed
    ("---\nno closing delimiter\nBody.", "---\nno closing delimiter\nBody."),
    ("Body.\n---\nmore", "Body.\n---\nmore"),
])
def test_strip_frontmatter(plugin_module, text, body):
    assert plugin_module.strip_frontmatter(text) == body


def test_mode_list_is_resent_after_restart_or_refresh(plugin_module, tmp_path):
    skill = tmp_path / "SKILL.md"
    skill.write_text("Be concise.", encoding="utf-8")
    modes = {"mode-abc": str(skill)}
    ctx = make_plugin(plugin_module, tmp_path, modes)
    assert "Available modes" in ctx.hooks["pre_llm_call"](session_id="one")["context"]
    assert ctx.hooks["pre_llm_call"](session_id="one") is None
    ctx.commands["mode-switcher"]("refresh", session_id="one")
    assert "Available modes" in ctx.hooks["pre_llm_call"](session_id="one")["context"]
    skill.write_text("", encoding="utf-8")  # broken while the thread was idle
    resumed = make_plugin(plugin_module, tmp_path, modes)
    assert resumed.hooks["pre_llm_call"](session_id="one") is None  # rechecked: not listed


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
    assert "update 1" in context
    assert "mode-a: on" in context
    assert "MODE mode-b" not in context  # on then off before any turn: nothing to send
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


def test_bare_command_toggles(plugin_module, tmp_path):
    skill = tmp_path / "SKILL.md"
    skill.write_text("Be concise.", encoding="utf-8")
    ctx = make_plugin(plugin_module, tmp_path, {"mode-abc": str(skill), "mode-def": {"skill": str(skill), "default": True}})
    assert "/mode-abc: on" in ctx.commands["mode-abc"]("", session_id="one")
    assert "/mode-abc: on" in ctx.commands["mode-abc"]("status", session_id="one")
    assert "/mode-abc: off" in ctx.commands["mode-abc"]("  ", session_id="one")
    assert "/mode-def: off" in ctx.commands["mode-def"]("", session_id="one")
    assert "/mode-def: on" in ctx.commands["mode-def"]("", session_id="one")
    # Toggling back before the next turn coalesces to nothing to send for that mode.
    context = ctx.hooks["pre_llm_call"](session_id="one")["context"]
    assert "mode-abc: on" not in context and "mode-def: on" in context
    skill.unlink()
    assert "unchanged" in ctx.commands["mode-abc"]("", session_id="one")
    assert "/mode-def: off" in ctx.commands["mode-def"]("", session_id="one")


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
    assert "Usage:" in ctx.commands["mode-switcher"]("maybe", session_id="one")
    assert "/mode-abc: off" in ctx.commands["mode-switcher"]("", session_id="one")
    empty = make_plugin(plugin_module, tmp_path, {})
    assert "No skill modes" in empty.commands["mode-switcher"]("")


@pytest.mark.parametrize("modes", [
    [], {"Bad Name": "abc"}, {"mode-switcher": "abc"}, {"mode-abc": " "},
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
    assert "--- MODE" not in old.hooks["pre_llm_call"](session_id="one")["context"]
    new = make_plugin(plugin_module, tmp_path, {
        "mode-abc": {"skill": str(skill), "default": True},
    })
    resumed = new.hooks["pre_llm_call"](session_id="one")["context"]
    assert "--- MODE" not in resumed and "Modes on: none." in resumed
    assert "mode-abc: on" in new.hooks["pre_llm_call"](session_id="two")["context"]


def test_unreadable_default_on_mode_can_be_disabled(plugin_module, tmp_path):
    ctx = make_plugin(plugin_module, tmp_path, {
        "mode-abc": {"skill": str(tmp_path / "missing.md"), "default": True},
    })
    assert "/mode-abc: off" in ctx.commands["mode-abc"]("off", session_id="one")
    # The default never applied, so turning it off needs no update.
    assert ctx.hooks["pre_llm_call"](session_id="one") is None


def test_optional_trigger_lists_are_normalized(plugin_module):
    modes = plugin_module.parse_modes({
        "brief": {"skill": "abc", "on_strings": [" Keep It Brief ", "keep it brief"],
                  "off_strings": ["Normal verbosity"]},
        "plain": "abc",
    })
    assert modes["brief"]["on_strings"] == ["keep it brief"]
    assert modes["brief"]["off_strings"] == ["normal verbosity"]
    assert modes["plain"]["on_strings"] == modes["plain"]["off_strings"] == []


@pytest.mark.parametrize("phrases", [None, "brief", [1], [""], [" \n"], ["a\nb"]])
def test_invalid_trigger_lists_are_rejected(plugin_module, phrases):
    with pytest.raises(ValueError, match="on_strings"):
        plugin_module.parse_modes({"brief": {"skill": "abc", "on_strings": phrases}})


@pytest.mark.parametrize("other", [
    {"brief": {"skill": "abc", "off_strings": [" KEEP IT BRIEF "]}},
    {"another": {"skill": "abc", "on_strings": ["KEEP IT BRIEF"]}},
])
def test_conflicting_triggers_are_rejected(plugin_module, other):
    modes = {"brief": {"skill": "abc", "on_strings": ["keep it brief"]}}
    for name, settings in other.items():
        modes.setdefault(name, {}).update(settings)
    with pytest.raises(ValueError, match="Conflicting trigger"):
        plugin_module.parse_modes(modes)


def test_text_triggers_share_slash_state_and_apply_on_same_turn(plugin_module, tmp_path):
    skill = tmp_path / "SKILL.md"
    skill.write_text("Be concise.", encoding="utf-8")
    modes = {"brief": {"skill": str(skill), "on_strings": ["keep it brief"],
                       "off_strings": ["normal verbosity"]}}
    ctx = make_plugin(plugin_module, tmp_path, modes)
    hook = ctx.hooks["pre_llm_call"]
    message = " Keep It Brief \nExplain SQLite."
    context = hook(session_id="one", user_message=message)["context"]
    assert "brief: on" in context and "Be concise." in context
    assert message == " Keep It Brief \nExplain SQLite."
    assert hook(session_id="one", user_message=message) is None
    assert "/brief: on" in ctx.commands["brief"]("status", session_id="one")
    restarted = make_plugin(plugin_module, tmp_path, modes)
    assert "/brief: on" in restarted.commands["brief"]("status", session_id="one")
    disabled = hook(session_id="one", user_message="normal verbosity")["context"]
    assert "brief: off" in disabled and "Be concise." not in disabled
    ctx.commands["brief"]("on", session_id="one")
    # The slash "on" and the message "off" cancel out before any turn sees them.
    assert hook(session_id="one", user_message="normal verbosity") is None
    assert "--- MODE" not in hook(session_id="two", user_message="ordinary task")["context"]


@pytest.mark.parametrize("message", [
    'Explain "keep it brief".', '"keep it brief"', "'keep it brief'", "`keep it brief`",
    "> keep it brief", "    keep it brief", "\tkeep it brief",
    "```text\nkeep it brief\n```", "~~~\nkeep it brief\n~~~",
    "````\n```\nkeep it brief\n```\n````", "```\nkeep it brief",
    "keep  it brief", "keep it brief!", "please keep it brief",
    None, [{"type": "text", "text": "keep it brief"}],
])
def test_text_triggers_ignore_non_directive_content(plugin_module, tmp_path, message):
    ctx = make_plugin(plugin_module, tmp_path, {
        "brief": {"skill": "unused", "on_strings": ["keep it brief"]},
    })
    assert ctx.hooks["pre_llm_call"](
        session_id="one", user_message=message,
        conversation_history=[{"role": "user", "content": "keep it brief"}],
    ) is None
    assert "/brief: off" in ctx.commands["brief"]("status", session_id="one")


def test_fence_closure_allows_later_directive(plugin_module, tmp_path):
    skill = tmp_path / "SKILL.md"
    skill.write_text("Be concise.", encoding="utf-8")
    ctx = make_plugin(plugin_module, tmp_path, {
        "brief": {"skill": str(skill), "on_strings": ["keep it brief"]},
    })
    message = "  ~~~text\nignored\n   ~~~~\n  keep it brief  "
    assert "brief: on" in ctx.hooks["pre_llm_call"](session_id="one", user_message=message)["context"]


def test_last_directive_wins_without_loading_superseded_on(plugin_module, tmp_path):
    ctx = make_plugin(plugin_module, tmp_path, {
        "brief": {"skill": "missing", "on_strings": ["brief on"], "off_strings": ["brief off"]},
        "review": {"skill": "missing", "default": True, "off_strings": ["review off"]},
    })
    # Neither mode was ever sent as on, so both final off states need no update.
    assert ctx.hooks["pre_llm_call"](
        session_id="one", user_message="brief on\nbrief off\nreview off",
    ) is None
    assert "/brief: off" in ctx.commands["brief"]("status", session_id="one")
    assert "/review: off" in ctx.commands["review"]("status", session_id="one")


def test_trigger_for_invalid_mode_is_skipped_and_turn_runs(plugin_module, tmp_path):
    skill = tmp_path / "SKILL.md"
    skill.write_text("Be concise.", encoding="utf-8")
    ctx = make_plugin(plugin_module, tmp_path, {
        "brief": {"skill": str(skill), "on_strings": ["brief on"]},
        "review": {"skill": "missing", "on_strings": ["review on"]},
    })
    hook = ctx.hooks["pre_llm_call"]
    context = hook(session_id="one", user_message="brief on\nreview on")["context"]
    assert "Available modes: brief (default off)." in context
    assert "--- MODE brief: on ---" in context and "Be concise." in context
    assert "--- MODE review: not available ---" in context
    assert "Modes on after this update: brief." in context
    assert "/brief: on" in ctx.commands["brief"]("status", session_id="one")
    assert "/review: off" in ctx.commands["review"]("status", session_id="one")
    assert hook(session_id="one") is None
    # Only a skipped switch: the model is still told, without an update number.
    alone = hook(session_id="one", user_message="review on")["context"]
    assert "review: not available" in alone and "(update" not in alone
    assert hook(session_id="child", parent_session_id="one", user_message="brief on") is None
    assert hook(user_message="brief on") is None


def test_updates_send_only_changed_modes(plugin_module, tmp_path):
    review = tmp_path / "review.md"
    review.write_text("Review carefully.", encoding="utf-8")
    pirate = tmp_path / "pirate.md"
    pirate.write_text("Talk like a pirate.", encoding="utf-8")
    ctx = make_plugin(plugin_module, tmp_path, {
        "review": {"skill": str(review), "default": True},
        "pirate": str(pirate),
        "concise": str(review),
    })
    hook = ctx.hooks["pre_llm_call"]
    first = hook(session_id="one")["context"]
    assert "Review carefully." in first
    assert "MODE pirate" not in first and "MODE concise" not in first  # never on: no stop lines
    assert "Modes on after this update: review." in first

    ctx.commands["pirate"]("on", session_id="one")
    second = hook(session_id="one")["context"]
    assert "Talk like a pirate." in second
    assert "Review carefully." not in second  # unchanged active mode is not repeated
    assert "Modes on after this update: review, pirate." in second

    ctx.commands["pirate"]("off", session_id="one")
    third = hook(session_id="one")["context"]
    assert "MODE pirate: off" in third and "MODE review" not in third
    assert "Modes on after this update: review." in third


def test_refresh_resends_active_modes(plugin_module, tmp_path):
    skill = tmp_path / "SKILL.md"
    skill.write_text("Be concise.", encoding="utf-8")
    ctx = make_plugin(plugin_module, tmp_path, {"mode-a": str(skill), "mode-b": str(skill)})
    hook = ctx.hooks["pre_llm_call"]
    ctx.commands["mode-a"]("on", session_id="one")
    hook(session_id="one")
    # Off then on before a turn cancels out, so it cannot be used to resend.
    ctx.commands["mode-a"]("off", session_id="one")
    ctx.commands["mode-a"]("on", session_id="one")
    assert hook(session_id="one") is None
    reply = ctx.commands["mode-switcher"]("refresh", session_id="one")
    assert "/mode-a: on. Applies on the next model turn." in reply
    assert "/mode-b: off" in reply and "/mode-b: off. Applies" not in reply
    context = hook(session_id="one")["context"]
    assert "MODE mode-a: on" in context and "Be concise." in context
    assert "MODE mode-b" not in context
    assert hook(session_id="one") is None
    assert "Start a conversation" in ctx.commands["mode-switcher"]("refresh")


def test_legacy_full_snapshot_rows_are_migrated(plugin_module, tmp_path):
    import json
    import sqlite3

    skill = tmp_path / "SKILL.md"
    skill.write_text("Be concise.", encoding="utf-8")
    conn = sqlite3.connect(tmp_path / "modes.db")
    conn.execute("CREATE TABLE mode_sessions (session_id TEXT PRIMARY KEY, states TEXT NOT NULL, "
                 "revision INTEGER NOT NULL, injected INTEGER NOT NULL)")
    on = {"mode-a": {"enabled": True, "content": "Be concise."},
          "mode-b": {"enabled": False, "content": ""}}
    conn.execute("INSERT INTO mode_sessions VALUES (?, ?, ?, ?)", ("sent", json.dumps(on), 2, 2))
    conn.execute("INSERT INTO mode_sessions VALUES (?, ?, ?, ?)", ("pending", json.dumps(on), 3, 2))
    conn.commit()
    conn.close()
    ctx = make_plugin(plugin_module, tmp_path, {"mode-a": str(skill), "mode-b": str(skill)})
    hook = ctx.hooks["pre_llm_call"]
    assert "--- MODE" not in hook(session_id="sent")["context"]
    pending = hook(session_id="pending")["context"]
    assert "MODE mode-a: on" in pending and "Be concise." in pending
    assert "update 4" in pending
    assert hook(session_id="pending") is None


def test_skill_text_is_stored_once_across_sessions(plugin_module, tmp_path):
    import sqlite3

    skill = tmp_path / "SKILL.md"
    skill.write_text("Be concise.", encoding="utf-8")
    ctx = make_plugin(plugin_module, tmp_path, {
        "mode-a": {"skill": str(skill), "default": True},
        "mode-b": str(skill),
    })
    for session in ("one", "two", "three"):
        assert "Be concise." in ctx.hooks["pre_llm_call"](session_id=session)["context"]
    ctx.commands["mode-b"]("on", session_id="one")  # same text under another mode
    assert "Be concise." in ctx.hooks["pre_llm_call"](session_id="one")["context"]
    conn = sqlite3.connect(tmp_path / "modes.db")
    assert conn.execute("SELECT text FROM skill_content").fetchall() == [("Be concise.",)]
    assert all("Be concise." not in states for (states,) in
               conn.execute("SELECT states FROM mode_sessions"))
    conn.close()

    skill.write_text("Be brief.", encoding="utf-8")
    ctx.commands["mode-b"]("off", session_id="two")
    ctx.commands["mode-b"]("on", session_id="two")
    assert "Be brief." in ctx.hooks["pre_llm_call"](session_id="two")["context"]
    conn = sqlite3.connect(tmp_path / "modes.db")
    assert conn.execute("SELECT COUNT(*) FROM skill_content").fetchone()[0] == 2
    conn.close()


def test_failed_switch_does_not_store_skill_text(plugin_module, tmp_path):
    import sqlite3

    skill = tmp_path / "SKILL.md"
    skill.write_text("Be concise.", encoding="utf-8")
    ctx = make_plugin(plugin_module, tmp_path, {
        "brief": {"skill": str(skill), "on_strings": ["brief on"]},
        "review": {"skill": "missing", "on_strings": ["review on"]},
    })
    assert "review: not available" in ctx.hooks["pre_llm_call"](
        session_id="one", user_message="review on")["context"]
    conn = sqlite3.connect(tmp_path / "modes.db")
    assert conn.execute("SELECT COUNT(*) FROM skill_content").fetchone()[0] == 0
    conn.close()


def test_rows_with_inline_content_and_sent_hash_are_migrated(plugin_module, tmp_path):
    import hashlib
    import json
    import sqlite3

    skill = tmp_path / "SKILL.md"
    skill.write_text("Changed on disk.", encoding="utf-8")
    key = hashlib.sha256(b"Be concise.").hexdigest()
    conn = sqlite3.connect(tmp_path / "modes.db")
    conn.execute("CREATE TABLE mode_sessions (session_id TEXT PRIMARY KEY, states TEXT NOT NULL, "
                 "revision INTEGER NOT NULL, injected INTEGER NOT NULL)")
    states = {"mode-a": {"enabled": True, "content": "Be concise.", "sent": key},
              "mode-b": {"enabled": False, "content": "", "sent": ""}}
    conn.execute("INSERT INTO mode_sessions VALUES (?, ?, ?, ?)", ("one", json.dumps(states), 1, 1))
    conn.commit()
    conn.close()
    ctx = make_plugin(plugin_module, tmp_path, {"mode-a": str(skill), "mode-b": str(skill)})
    hook = ctx.hooks["pre_llm_call"]
    assert "--- MODE" not in hook(session_id="one")["context"]  # already sent; frozen text is kept
    assert "/mode-a: on" in ctx.commands["mode-switcher"]("refresh", session_id="one")
    assert "Be concise." in hook(session_id="one")["context"]
