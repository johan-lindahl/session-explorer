"""Compact layout: a narrow explorer pane (phone over SSH) shows a flat list of
running sessions only. See docs/superpowers/specs/2026-12-03-compact-phone-layout-design.md."""
import json
import os

from _pkg import live, tui
from _pkg._vendor.rich.text import Text
from textual.widgets import Footer

NARROW = (40, 30)
WIDE = (120, 40)


def _session(name, project="/tmp/alpha", active="2026-12-01T10:00:00+00:00"):
    return {"name_cached": name, "project_label": os.path.basename(project),
            "project_path": project, "last_active_at": active,
            "tokens_estimate": 0, "tokens_window_pct": 0,
            "message_count": 3, "first_prompt": "hello"}


def _setup(tmp_path, sessions, live_states):
    path = str(tmp_path / "se-index.json")
    json.dump({"version": 2, "sessions": sessions}, open(path, "w"))
    (tmp_path / ".session-explorer.help-seen").write_text("")
    (tmp_path / ".session-explorer.retention-declined").write_text("")
    lp = live.default_path_for(path)
    for sid, state in live_states.items():
        live.record_event(lp, event="SessionStart", session_id=sid, pid=os.getpid())
        if state == "working":
            live.record_event(lp, event="UserPromptSubmit", session_id=sid)
        elif state == "needs_input":
            live.record_event(lp, event="Notification", session_id=sid,
                              kind="permission_prompt")
    return tui.SessionExplorerApp(index_path=path)


def _fixture_sessions():
    return {
        # Within a folder the tree lists newest first: a1 before a2.
        "a1": _session("storefront/zeta", active="2026-12-02T10:00:00+00:00"),
        "a2": _session("storefront/alpha"),
        "a3": _session("planning/idle-one"),
        "b1": _session("bugfix/beta", project="/tmp/bravo"),
    }


def _plain(label) -> str:
    return Text.from_markup(str(label)).plain


def _root_leaf_sids(app):
    return [c.data.get("sid") for c in app._tree.root.children]


def test_compact_row_label_fits_width_and_escapes():
    s = {"name_cached": "storefront/feature-[ADMIN] very long session name",
         "last_active_at": None}
    label = tui._compact_row_label(s, "  ", 35)
    assert "storefront" not in label
    assert "\\[ADMIN" in label
    assert Text.from_markup(label).cell_len <= 35


def test_compact_title_counts():
    assert tui._compact_title({"a": "idle", "b": "needs_input", "c": "working"}) \
        == "2 waiting · 1 working"
    assert tui._compact_title({}) == "no running sessions"


async def test_narrow_width_switches_to_flat_live_list(tmp_path):
    app = _setup(tmp_path, _fixture_sessions(),
                 {"a1": "working", "a2": "idle", "b1": "needs_input"})
    async with app.run_test(size=NARROW) as pilot:
        await pilot.pause()
        assert app._compact
        assert "-compact" in app.classes
        # Flat: every root child is a session leaf (no project/folder nodes),
        # in tree order: project label, folder path, then node order.
        assert _root_leaf_sids(app) == ["a1", "a2", "b1"]
        assert app.query_one("#extras").display is False or \
            app.query_one("#extras").styles.display == "none"
        assert app.query_one(Footer).styles.display == "none"
        assert app.title == "2 waiting · 1 working"


async def test_compact_ignores_view_mode_and_open_projects(tmp_path):
    sessions = _fixture_sessions()
    sessions["stub"] = {**_session(None, project="/tmp/charlie")}
    app = _setup(tmp_path, sessions, {"stub": "idle"})
    app._open_projects = lambda: ["/tmp/alpha"]   # charlie is not open
    async with app.run_test(size=NARROW) as pilot:
        await pilot.pause()
        app._view_mode = 0
        app._populate()
        await pilot.pause()
        assert _root_leaf_sids(app) == ["stub"]


async def test_resize_round_trip_restores_layout_and_cursor(tmp_path):
    app = _setup(tmp_path, _fixture_sessions(), {"a1": "working", "a2": "idle"})
    async with app.run_test(size=WIDE) as pilot:
        await pilot.pause()
        assert not app._compact
        app.action_preview()
        await pilot.pause()
        app._move_cursor_to(app._row_nodes["a2"][0])
        await pilot.pause()

        await pilot.resize_terminal(*NARROW)
        await pilot.pause()
        assert app._compact
        assert app._selected_sid() == "a2"

        await pilot.resize_terminal(*WIDE)
        await pilot.pause()
        assert not app._compact
        assert "-compact" not in app.classes
        assert any("project" in (c.data or {}) for c in app._tree.root.children)
        assert app._selected_sid() == "a2"
        assert app._preview.display
        assert app.title == "session-explorer"


async def test_compact_with_no_live_sessions_shows_empty_message(tmp_path):
    app = _setup(tmp_path, _fixture_sessions(), {})
    async with app.run_test(size=NARROW) as pilot:
        await pilot.pause()
        assert app._compact
        assert app._empty.display
        assert "no running sessions" in _plain(app._empty.render())
        assert not app._tree.display


async def test_relabel_and_spinner_keep_compact_labels(tmp_path):
    app = _setup(tmp_path, _fixture_sessions(), {"a1": "working"})
    async with app.run_test(size=NARROW) as pilot:
        await pilot.pause()
        app._tick_spinner()
        app._relabel_live_rows()
        await pilot.pause()
        leaf = app._row_nodes["a1"][0]
        text = _plain(leaf.label)
        assert "msgs" not in text
        assert "zeta" in text
        assert Text(text).cell_len <= NARROW[0]


async def test_round_trip_restores_cursor_on_stopped_session(tmp_path):
    # Review finding 1: at the Mac the cursor sits on a stopped session; the
    # phone attaching (compact) must not lose that place for the Mac.
    app = _setup(tmp_path, _fixture_sessions(), {"a1": "working", "b1": "idle"})
    async with app.run_test(size=WIDE) as pilot:
        await pilot.pause()
        app._move_cursor_to(app._row_nodes["a3"][0])
        await pilot.pause()
        await pilot.resize_terminal(*NARROW)
        await pilot.pause()
        await pilot.resize_terminal(*WIDE)
        await pilot.pause()
        assert app._selected_sid() == "a3"


async def test_round_trip_keeps_cursor_the_phone_moved_to(tmp_path):
    app = _setup(tmp_path, _fixture_sessions(), {"a1": "working", "b1": "idle"})
    async with app.run_test(size=WIDE) as pilot:
        await pilot.pause()
        app._move_cursor_to(app._row_nodes["a3"][0])
        await pilot.resize_terminal(*NARROW)
        await pilot.pause()
        # Browse on the phone to the live row the cursor did NOT land on.
        target = "b1" if app._selected_sid() != "b1" else "a1"
        app._move_cursor_to(app._row_nodes[target][0])
        await pilot.pause()
        await pilot.resize_terminal(*WIDE)
        await pilot.pause()
        assert app._selected_sid() == target


async def test_width_change_within_compact_refits_labels(tmp_path):
    # Review finding 2: rotating the phone (45 → 25 cols) must refit rows.
    app = _setup(tmp_path, _fixture_sessions(), {"a1": "working"})
    async with app.run_test(size=(45, 30)) as pilot:
        await pilot.pause()
        await pilot.resize_terminal(25, 30)
        await pilot.pause()
        text = _plain(app._row_nodes["a1"][0].label)
        assert Text(text).cell_len <= 25 - 4
