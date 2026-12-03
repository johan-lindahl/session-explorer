# Compact Phone Layout Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When the explorer pane is narrow (phone over SSH), show a flat list of running agents with a distinct "needs permission" state; full layout unchanged otherwise.

**Architecture:** A new live state `needs_input` flows hook → `live.record_event` → `live.poll` (which demotes it back to `working` once the transcript grows). The TUI derives a `_compact` flag from its own width on resize; `_populate` renders a flat list of live sessions in compact mode, and a CSS class hides the extras container and Footer.

**Tech Stack:** Python 3.11+, vendored Textual, bash hooks, pytest (+ pytest-asyncio), bats.

**Spec:** `docs/superpowers/specs/2026-12-03-compact-phone-layout-design.md` (also SPEC.md — authoritative; update it in Task 5).

## Global Constraints

- `COMPACT_WIDTH = 50` — compact iff app width `< 50` columns.
- Live state string: `"needs_input"`; constant `live.NEEDS_INPUT`.
- Notification matcher string: `permission_prompt` (alongside existing `idle_prompt`).
- Needs-input glyph: `[yellow]![/] ` (2 cells, like every `_glyph` result).
- Compact title format: `"{w} waiting · {k} working"` where waiting = idle + needs_input; with nothing live: `"no running sessions"`.
- No per-tool hook (no PostToolUse/PermissionRequest registration).
- Hooks never block and always exit 0; hook event set stays in sync across `.claude-plugin/plugin.json`, `install.sh`, `bin/_pkg/uninstall.py`.
- All user text in compact rows goes through `_esc` after truncation/padding (CLAUDE.md markup rule).
- Do not run BATS install/uninstall suites against the live tmux server (see memory); pytest is safe.
- No version bump in this plan — the release (cutting-a-release skill) happens after the user tests the end state.

## Review Focus

1. Window resized back and forth across 50 cols (phone ↔ Mac) — cursor stays on the same session, panels restore to the user's toggles (preview on/off, queues on/off), title returns to `session-explorer`. → test in Task 4.
2. Compact with zero live sessions — shows the empty message, not a blank pane or a crash. → test in Task 4.
3. Session names containing `[` (e.g. `feature/51010-[ADMIN] …`) in compact rows — no MarkupError. → test in Task 4.
4. `needs_input` entry whose transcript is missing/unreadable — stays `needs_input`, poll never raises. → test in Task 1.
5. Spinner tick / live-meta relabel while compact — rows keep the compact label, not the full-width one. → test in Task 4.

---

### Task 1: `needs_input` live state

**Files:**
- Modify: `bin/_pkg/live.py` (`record_event`, `poll`, constants)
- Modify: `bin/_pkg/cli.py` (`live` subparser + `_cmd_live`)
- Test: `test/test_live.py`, `test/test_cli.py`

**Interfaces:**
- Produces: `live.NEEDS_INPUT = "needs_input"`; `record_event(..., kind: Optional[str] = None)`; entry field `needs_input_at` (iso8601); `poll()` may return `"needs_input"`; CLI `session-explorer live --event Notification --kind permission_prompt ...`.

- [ ] **Step 1: Write failing tests** in `test/test_live.py`:

```python
def test_permission_notification_sets_needs_input(tmp_path):
    lp = str(tmp_path / "live.json")
    live.record_event(lp, event="SessionStart", session_id="s1", pid=os.getpid(), now=T0)
    live.record_event(lp, event="Notification", session_id="s1",
                      kind="permission_prompt", transcript_path=str(tmp_path / "t.jsonl"), now=T0)
    e = live.load(lp)["sessions"]["s1"]
    assert e["state"] == "needs_input"
    assert e["needs_input_at"] == T0.isoformat()
    assert e["transcript_path"] == str(tmp_path / "t.jsonl")

def test_idle_notification_kind_still_sets_idle(tmp_path):  # kind="idle_prompt" and kind=None → "idle"

def test_stop_and_prompt_clear_needs_input(tmp_path):  # Stop → "idle"; UserPromptSubmit → "working"

def test_poll_demotes_needs_input_when_transcript_grew(tmp_path):
    # transcript mtime set (os.utime) to T0 + 5s, needs_input_at = T0 → poll(...) == {"s1": "working"}

def test_poll_keeps_needs_input_when_transcript_unchanged(tmp_path):
    # mtime = T0 - 5s → "needs_input"

def test_poll_keeps_needs_input_when_transcript_missing(tmp_path):
    # transcript path does not exist → "needs_input", no exception
```

And in `test/test_cli.py`: `session-explorer live --event Notification --kind permission_prompt --sid s1` (subprocess, same pattern as existing `live` CLI tests) leaves state `needs_input`.

- [ ] **Step 2: Run** `python3 -m pytest test/test_live.py test/test_cli.py -q` — expect the new tests to FAIL (unexpected kwarg `kind` / unknown arg `--kind`).

- [ ] **Step 3: Implement.** `record_event` gains `kind: Optional[str] = None`; `Notification` with `kind == "permission_prompt"` sets `NEEDS_INPUT`, `needs_input_at = ts`, and stores `transcript_path` if given; any other Notification → `IDLE` (unchanged). Every other event drops `needs_input_at`. In `poll`, after the liveness check: a `needs_input` survivor is reported as `WORKING` when `os.path.getmtime(transcript_path) > needs_input_at` (parse with `datetime.fromisoformat`, compare as UTC timestamps); any `OSError`/`ValueError` keeps `needs_input`. `poll` does not write the demotion back to disk. CLI: `live_p.add_argument("--kind", default=None)` passed through `_cmd_live`; update the `--event` help to mention `--kind`.

- [ ] **Step 4: Run** `python3 -m pytest test/test_live.py test/test_cli.py -q` — expect PASS.

- [ ] **Step 5: Commit** `feat(live): needs_input state for permission prompts`.

### Task 2: Hook wiring for `permission_prompt`

**Files:**
- Modify: `hooks/session-live.sh` (payload parse + `--kind`)
- Modify: `.claude-plugin/plugin.json` (Notification matcher)
- Modify: `install.sh` (Notification `matchers`)
- Test: `test/test_install.py`, `test/test_plugin_manifest.py`, `test/hook.bats`, `test/install.bats`

**Interfaces:**
- Consumes: CLI `--kind` from Task 1.

- [ ] **Step 1: Write failing tests.**
  - `test_install.py`: change the existing assertion to `hooks["Notification"][0]["matchers"] == ["idle_prompt", "permission_prompt"]`.
  - `test_plugin_manifest.py`: new `test_notification_matcher_covers_permission_prompt` — the Notification group's `matcher` is exactly `"idle_prompt|permission_prompt"`.
  - `hook.bats`: new test feeding `{"hook_event_name":"Notification","notification_type":"permission_prompt","session_id":"s1","transcript_path":"/x.jsonl","cwd":"/x"}` to `hooks/session-live.sh` with `HOME` in a temp dir and a stub CLI that records its argv; assert argv contains `--kind permission_prompt`. Follow the file's existing stub-CLI pattern.
  - `install.bats`: extend the existing "Notification hook carries the idle_prompt matcher" test to also require `permission_prompt`.

- [ ] **Step 2: Run** `python3 -m pytest test/test_install.py test/test_plugin_manifest.py -q` and `bats test/hook.bats` — expect FAIL. (install.bats: run only in CI / a sandboxed HOME, never against the live server.)

- [ ] **Step 3: Implement.** In `session-live.sh`, extend the python one-liner to also print `d.get('notification_type','')` and read it into `NTYPE`; append `--kind "${NTYPE}"` to `ARGS` when non-empty. `plugin.json`: `"matcher": "idle_prompt|permission_prompt"`. `install.sh`: `{"matchers": ["idle_prompt", "permission_prompt"], ...}` and update the comment above it. `uninstall.py` needs no change (event set unchanged) — confirm with grep.

- [ ] **Step 4: Run** the Step 2 commands — expect PASS.

- [ ] **Step 5: Commit** `feat(hooks): record permission prompts as needs_input`.

### Task 3: Needs-input glyph in the full layout

**Files:**
- Modify: `bin/_pkg/tui.py` (`_glyph`, `_help_text` legend near line 396, `_live_states` comment near line 1305)
- Test: `test/test_tui_live.py`

**Interfaces:**
- Produces: `NEEDS_INPUT_GLYPH = "!"`; `_glyph("needs_input", frame, ours)` → `"[yellow]![/] "` for every `ours` value.

- [ ] **Step 1: Write failing tests:** `test_glyph_needs_input_is_yellow_bang` (all three `ours` values), and extend `test_glyph_is_always_glyph_w_cells_wide` to include `"needs_input"`; `test_help_text_mentions_needs_input_glyph` — `"!"` and `"permission"` appear in `tui._help_text()` (use the existing help-text accessor in test_tui.py).

- [ ] **Step 2: Run** `python3 -m pytest test/test_tui_live.py -q` — expect FAIL.

- [ ] **Step 3: Implement** the branch in `_glyph` before the idle branch; add help legend line `[yellow]![/] = waiting for your permission`. The spinner tick already skips non-`working` states — no change there.

- [ ] **Step 4: Run** `python3 -m pytest test/test_tui_live.py test/test_tui.py -q` — expect PASS.

- [ ] **Step 5: Commit** `feat(tui): yellow ! glyph for sessions waiting on a permission prompt`.

### Task 4: Compact layout

**Files:**
- Modify: `bin/_pkg/tui.py` — constants, `compose` (wrap preview+queues), app `CSS` (line ~1230), `on_mount`, new `on_resize`, `_populate`, `_relabel_live_rows`, `_tick_spinner`, `_set_worktree_state`
- Create: `test/test_tui_compact.py`

**Interfaces:**
- Consumes: `live.NEEDS_INPUT`/glyph from Tasks 1 and 3.
- Produces:
  - `COMPACT_WIDTH = 50`
  - `_compact_row_label(s: dict, glyph: str, width: int) -> str` (pure): glyph + display name (folder prefix dropped, `sid[:8]` fallback) padded/truncated with `…` to `width - GLYPH_W - 5` + space + `fmt_age` right-aligned in 4; `_esc` applied last.
  - `_compact_title(states: dict) -> str` (pure): per Global Constraints.
  - `SessionExplorerApp._compact: bool` (init `False`) and `_leaf_label(self, sid, data, depth, glyph, wt_state) -> str` — returns `_compact_row_label(data, glyph, self.size.width)` when compact, else `_row_label(...)`. Every leaf-label call site (`_populate` render, `_relabel_live_rows`, `_tick_spinner`, `_set_worktree_state`) goes through it.
  - `_set_compact(self, on: bool) -> None` — no-op if unchanged; else sets `_compact`, `self.set_class(on, "-compact")`, title (`_compact_title(...)` when on, `"session-explorer"` when off), then `_populate()` preserving cursor (use `_repopulate_preserving_cursor`).

- [ ] **Step 1: Write failing tests** in `test/test_tui_compact.py` (index/app helpers as in `test_tui_live.py`; sessions in two projects and nested folders; `_live_states` set directly):

```python
def test_compact_row_label_fits_width_and_escapes():
    s = {"name_cached": "storefront/feature-[ADMIN] very long session name", "last_active_at": None}
    label = tui._compact_row_label(s, "  ", 35)
    assert "storefront" not in label and "\\[ADMIN" in label
    assert cell_len(Text.from_markup(label).plain) <= 35   # vendored rich, as in test_tui_live

def test_compact_title_counts():
    assert tui._compact_title({"a": "idle", "b": "needs_input", "c": "working"}) == "2 waiting · 1 working"
    assert tui._compact_title({}) == "no running sessions"

async def test_narrow_width_switches_to_flat_live_list(tmp_path):
    # run_test(size=(40, 30)); live = 2 of 4 sessions across 2 projects/folders
    # → app._compact; root children are exactly the 2 live leaves (no project/folder nodes),
    #   in tree order (project label, folder path, name); "-compact" in app.classes;
    #   #extras and Footer not displayed (widget.display / styles.display == "none")

async def test_compact_ignores_view_mode_and_open_projects(tmp_path):
    # _view_mode = 0 with an unnamed live stub, open_projects excludes its project → stub still listed

async def test_resize_round_trip_restores_layout_and_cursor(tmp_path):
    # start wide (120, 40) with preview toggled on; cursor on live session X
    # pilot.resize_terminal(40, 30) → compact, cursor on X
    # pilot.resize_terminal(120, 40) → not compact, tree has project nodes again,
    #   cursor on X, preview displayed, app.title == "session-explorer"

async def test_compact_with_no_live_sessions_shows_empty_message(tmp_path):
    # size (40, 30), _live_states = {} → empty-state Static displayed with text containing "no running sessions"

async def test_relabel_and_spinner_keep_compact_labels(tmp_path):
    # compact, one "working" session: _tick_spinner() and _relabel_live_rows() →
    # leaf label plain text has no "msgs" (full-layout marker) and fits the width
```

- [ ] **Step 2: Run** `python3 -m pytest test/test_tui_compact.py -q` — expect FAIL.

- [ ] **Step 3: Implement.**
  - `compose`: `Vertical(self._preview, self._queues, id="extras")` inside `#treepane` (preview/queues keep their own inline `display` toggles, untouched). CSS: `App.-compact #extras, App.-compact Footer { display: none; }` (CSS on the wrapper because inline `display` on preview/queues would override a stylesheet rule).
  - `on_resize(self, event)`: `self._set_compact(event.size.width < COMPACT_WIDTH)`; also evaluate once at the end of `on_mount`.
  - `_populate` compact branch (early, after `data`/`live_ids` are loaded): build `build_nested_tree(data, fs_data, include_unnamed=True, live_ids=live_ids, live_only=True)`, skip `filter_open_projects`, walk it in the same order the normal render uses (projects by label, folders sorted, sessions in node order) and `root.add_leaf(...)` each session with `_leaf_label`, same leaf `data` shape, depth `0`; `_colheader.display = False`; empty → `_empty` shows `"no running sessions"` and tree hidden; set `self.title = _compact_title(self._live_states)`, `sub_title = ""`; then the existing cursor-restore tail. The non-compact path is unchanged apart from `_leaf_label`.
  - `_poll_live`: when compact, any change in `set(new_states)` repopulates (membership is purely liveness, like view mode 1 — extend `_visibility_changed` with `if self._compact: return set(old) != set(new)`), and the title is refreshed on every state change.

- [ ] **Step 4: Run** `python3 -m pytest test/ -q` — expect full suite PASS.

- [ ] **Step 5: Commit** `feat(tui): compact layout for narrow panes (phone over SSH)`.

### Task 5: Docs and real-device check

**Files:**
- Modify: `SPEC.md` (TUI layout section: compact mode; live-state section: `needs_input` + hook matcher), `README.md` (short "Monitoring from a phone" note: attach over SSH with `tmux -L session-explorer attach -t explorer`; compact layout kicks in automatically), `CLAUDE.md` load-bearing list (one bullet: compact mode is width-derived, never a persisted setting; `needs_input` demotion lives in `live.poll`, no per-tool hook).

- [ ] **Step 1:** Write the doc changes above.
- [ ] **Step 2:** Run `python3 -m pytest test/ -q` and `bats test/hook.bats` — expect PASS.
- [ ] **Step 3:** Real check (user, on the phone, landscape): attach; confirm the flat list, title counts, browsing docks each agent; trigger a permission prompt in one agent (wait > 6 s) → yellow `!`; approve → spinner returns; touch the Mac → full layout returns. Tune `COMPACT_WIDTH` if needed.
- [ ] **Step 4: Commit** `docs: compact phone layout and needs_input state`.
