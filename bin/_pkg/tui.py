"""Textual TUI for session-explorer.

Loaded lazily — importing this module triggers the Textual import, which is
several MB of code. Only happens when the user actually runs `tui`/`launch`.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import uuid

from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Checkbox, Footer, Header, Input, Label, OptionList, ProgressBar, Static, TextArea, Tree
from textual.widgets.option_list import Option

from . import __version__
from . import index as _index
from . import snapshot as _snapshot
from . import tmux as _tmux
from . import usage as _usage
from . import worktree
from .format import fmt_age, fmt_pct, fmt_tokens
from .markup import escape as _esc
from . import expiry as _expiry
from .tree_model import (build_nested_tree, filter_open_projects, launch_root,
                         project_catalog, split_path, session_root)


LAUNCH_CHECK_DELAY = 1.5  # seconds after a new-session launch to verify it stuck


def _launch_err_path(sid: str) -> str:
    """Per-sid temp file capturing a new session's startup stderr."""
    return os.path.join(tempfile.gettempdir(), f"session-explorer-launch-{sid}.err")


def _summarize_launch_error(raw: str) -> str:
    """One-line summary of captured startup stderr for a toast/preview. Prefers
    the line that names the failure ('Error creating worktree…'); else the first
    non-empty line. Truncated. Blank in → blank out."""
    lines = [ln.strip() for ln in (raw or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    chosen = next((ln for ln in lines if "Error creating worktree" in ln), None)
    chosen = chosen or next((ln for ln in lines if "worktree" in ln.lower()
                             or ln.lower().startswith("error")), None)
    chosen = chosen or lines[0]
    return chosen[:200]


def _log_line(msg: str) -> None:
    """Best-effort append to ~/.claude/session-explorer.log. Never raises."""
    try:
        from datetime import datetime, timezone
        log = os.path.expanduser("~/.claude/session-explorer.log")
        with open(log, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now(timezone.utc).isoformat()}] {msg}\n")
    except Exception:
        pass


# `claude -w` rejects worktree names over 64 chars ("Invalid worktree name:
# must be 64 characters or fewer"), failing the session at launch.
WORKTREE_NAME_MAX = 64


def worktree_slug(name: str) -> str:
    """Slug a session name into a git-worktree name (spec §9).

    Uses the display portion after the last '/'; lowercases; turns spaces,
    underscores and dots into '-'; drops anything outside [a-z0-9-]; collapses
    and trims dashes; caps at WORKTREE_NAME_MAX. Blank in → blank out (so a
    temporary unnamed session leaves the worktree name empty, i.e. a bare
    `-w`).
    """
    import re
    display = name.rsplit("/", 1)[-1].strip().lower()
    display = re.sub(r"[ _.]+", "-", display)
    display = re.sub(r"[^a-z0-9-]+", "", display)
    display = re.sub(r"-{2,}", "-", display).strip("-")
    return display[:WORKTREE_NAME_MAX].rstrip("-")


def _transcript_on_disk(transcript_path: "str | None") -> bool:
    """True when the session's transcript file actually exists.

    The SessionStart hook records `transcript_path` as soon as claude starts,
    but claude only creates the file (and its project directory) on the first
    message — so a just-created session carries a dangling path. Any code that
    writes to or resumes from the transcript must check the disk, not the
    index field."""
    return bool(transcript_path) and os.path.exists(transcript_path)


QUEUE_EXPERIMENTAL = ("Experimental — enforced for Claude tool calls only; it "
                      "cannot stop a non-Claude process from touching the "
                      "resource. Don't rely on it for safety.")

# The one resource shape the setup dialog writes (leased-ground spec): the
# overlay-and-restore mutex on the shared installed root. The engine still
# understands the other kinds/strategies for back-compat configs; they are
# just no longer a UI surface.
SHARED_ROOT_DEFAULTS = {
    "kind": "root-dir", "acquire": "command", "release": "command",
    "run_in": "root",
    "command_acquire": "session-explorer queue-overlay in",
    "command_release": "session-explorer queue-overlay out",
    "release_required": False,
}


def _index_path() -> str:
    return os.environ.get("SESSION_EXPLORER_INDEX") or os.path.expanduser(
        "~/.claude/session-explorer-index.json"
    )


# Layout constants. The stat columns must begin at the same absolute screen
# column for every leaf regardless of tree depth, so the Static header (which
# has no tree prefix) can label them. NAME_W is the base name-field width for a
# folder-grouped leaf; an ungrouped leaf sits one level shallower, so its name
# field is widened by GUIDE_DEPTH to push the stats back to the same column.
NAME_W = 24
GUIDE_DEPTH = 4  # cells Textual indents per tree level (Tree.guide_depth)
GLYPH_W = 2  # leading cells reserved on every row for the live-state glyph
WT_W = 4  # display width of the worktree-indicator column (after the name field)
SPINNER_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
IDLE_GLYPH = "○"   # idle, peek-only (running in a separate terminal)
OURS_GLYPH = "●"   # idle, accessible (running in our tmux — Enter to jump in)
NEEDS_INPUT_GLYPH = "!"  # blocked on a permission prompt (live.NEEDS_INPUT)
WT_GLYPH = "⎇"  # marks a git-worktree session (blank = normal "root" checkout)
SPINNER_INTERVAL = 0.2   # seconds between spinner frames
LIVE_POLL_INTERVAL = 2.0  # seconds between registry polls
USAGE_POLL_INTERVAL = 300.0  # seconds between usage-bar refreshes (5 min)
SNAPSHOT_POLL_INTERVAL = 1.0  # seconds between preview snapshot refreshes
RECONCILE_POLL_INTERVAL = 60.0  # seconds between relocated-transcript heals
EXPIRY_POLL_INTERVAL = 3600.0   # seconds between folder-expiry-rule passes
SUMMARY_MIN_MSGS = 8  # skip auto-summaries for sessions shorter than this
LIVE_PREVIEW_LINES = 24  # max lines of live snapshot shown below the metadata
COMPACT_WIDTH = 50  # below this many columns the explorer goes compact: a flat
                    # list of running sessions (phone over SSH). Derived from
                    # the live width on every resize — never a stored setting.
DOCK_SYNC_DEBOUNCE = 0.2  # seconds the tree cursor must settle before the
                          # docked pane follows it (coalesces hold-scroll churn)


def _glyph(state: "str | None", frame: int, ours: "bool | None" = None) -> str:
    """A GLYPH_W-wide leading cell for a row's live state. Returns Textual
    console markup (rendered by Tree.process_label). Pure for unit testing.

    `ours` distinguishes a session running in *our* tmux (accessible — press
    Enter to jump in) from one running in a separate terminal (peek-only). All
    live glyphs are green (visible); the SHAPE carries the distinction:
      None  → legacy non-tmux look: green spinner / dim ○
      True  → accessible: green spinner / solid green ● (jump in)
      False → elsewhere:  green spinner / hollow green ○ (peek-only)

    Display width is always GLYPH_W cells after markup is stripped (the markup
    glyph is 1 cell + 1 separating space), so stat columns stay aligned."""
    if state == "working":
        ch = SPINNER_FRAMES[frame % len(SPINNER_FRAMES)]
        return f"[green]{ch}[/] "
    if state == "needs_input":
        return f"[yellow]{NEEDS_INPUT_GLYPH}[/] "  # same for ours / elsewhere
    if state == "idle":
        if ours is True:
            return f"[green]{OURS_GLYPH}[/] "      # accessible: solid ●
        if ours is False:
            return f"[green]{IDLE_GLYPH}[/] "      # elsewhere: hollow ○ (visible)
        return f"[dim]{IDLE_GLYPH}[/] "            # legacy non-tmux: unchanged
    return " " * GLYPH_W


def _wt_glyph(state: "str | None") -> str:
    """Inner markup for the worktree column: dark-green glyph for a live
    worktree, dark red for a deleted one, a single space for a root checkout.
    Always one display cell wide after markup is stripped. Pure for unit testing."""
    if state == "live":
        return f"[dark_green]{WT_GLYPH}[/]"
    if state == "dead":
        return f"[dark_red]{WT_GLYPH}[/]"
    return " "


def _wt_cell(state: "str | None") -> str:
    """A WT_W-wide column cell: one space of gap, the worktree glyph, then
    padding out to WT_W. Inserted between the name field and the stat block."""
    return " " + _wt_glyph(state) + " " * (WT_W - 2)


def _stat_suffix(age: str, tok: str, pct: str, msgs: str, msgs_unit: str, prompt: str) -> str:
    """Render the stat block after the name field. Used for both data rows and
    the header line so the columns line up by construction."""
    return f" {age:>4}  {tok:>6} {pct:>5}  {msgs:>4} {msgs_unit}   {prompt}"


def _row_label(sid: str, s: dict, depth: int, glyph: str = "  ", wt_state: "str | None" = None) -> str:
    """Leaf row. `depth` is the number of tree levels above the leaf
    (project = 1 level above ungrouped leaves; folder above that = 2 levels;
    etc.). Used to choose the name_field width so stat columns align.
    `glyph` is a GLYPH_W-wide live-state prefix (see _glyph); default is blank
    so non-live rows and existing callers are unaffected."""
    _, display = split_path(s.get("name_cached"))
    display = display or sid[:8]
    # Each level of indent steals GUIDE_DEPTH cells from the name field.
    # In practice depth=2 (ungrouped, direct project child) is the shallowest
    # leaf and gets the widest field (= NAME_W + 0); depth=3 (one folder deep)
    # → minus 1*G; depth=4 (two folders deep) → minus 2*G; and so on.
    name_w = max(8, NAME_W + 2 * GUIDE_DEPTH - depth * GUIDE_DEPTH)
    if len(display) > name_w:
        display = display[: name_w - 1] + "…"
    age = fmt_age(s.get("last_active_at"))
    st = s.get("expiry")
    if (st and st.get("kind") == "expires" and st.get("remaining") is not None
            and st["remaining"] <= _expiry.WARN_SECONDS and not st.get("skip_reason")):
        # Last warning before a folder expiry rule deletes it: pad, then tint
        # (markup is zero-width, so the column stays aligned).
        age = f"[red]{age:>4}[/]"
    tokens = fmt_tokens(s.get("tokens_estimate", 0))
    pct = fmt_pct(s.get("tokens_window_pct", 0))
    msgs = str(s.get("message_count", 0))
    prompt = (s.get("first_prompt") or "").replace("\n", " ")[:40]
    # Pad first, escape second — see _esc: backslashes are zero-width, so the
    # column width computed on the raw name is what actually renders.
    return glyph + _esc(f"{display:<{name_w}}") + _wt_cell(wt_state) + _stat_suffix(
        age, tokens, pct, msgs, "msgs", _esc(prompt))


def _column_header() -> str:
    """Header line whose labels sit above the stat columns. Pads to a depth-2
    leaf's absolute stat offset (GLYPH_W glyph cells + 2 levels of guide ×
    GUIDE_DEPTH + NAME_W)."""
    name_region = NAME_W + 2 * GUIDE_DEPTH
    return " " * GLYPH_W + f"{'NAME':<{name_region}}" + " " * WT_W + _stat_suffix("AGE", "~TOK", "CTX", "MSGS", "    ", "FIRST PROMPT")


def _compact_row_label(s: dict, glyph: str, width: int) -> str:
    """Compact-layout leaf row: glyph + display name (folder prefix dropped) +
    age, fitted to `width` cells. Pad/truncate on the raw name, escape last
    (backslashes are zero-width — see _esc)."""
    _, display = split_path(s.get("name_cached"))
    display = display or (s.get("sid") or "")[:8]
    name_w = max(4, width - GLYPH_W - 5)
    if len(display) > name_w:
        display = display[: name_w - 1] + "…"
    age = fmt_age(s.get("last_active_at"))
    return glyph + _esc(f"{display:<{name_w}}") + f" {age:>4}"


def _compact_title(states: dict) -> str:
    """Header title in the compact layout: what the phone glance is for."""
    if not states:
        return "no running sessions"
    working = sum(1 for st in states.values() if st == "working")
    return f"{len(states) - working} waiting · {working} working"


def _leaf_worktree_state(s: dict) -> "str | None":
    """Worktree glyph state for a session row (live / dead / None)."""
    wt = _worktree_state(s.get("project_path"))
    if wt is None and s.get("worktree_leaf") and s.get("project_path"):
        # Relocated worktree-born session: project_path is the root, so derive
        # the glyph from its reconstructed worktree path (dead until resume
        # rebuilds it).
        wt = _worktree_state(os.path.join(
            s["project_path"], ".claude", "worktrees", s["worktree_leaf"]))
    return wt


def _summary_header(s: dict) -> str:
    """'Summary' header, tagged when the summary is a live snapshot (regenerated
    on exit) or has gone stale since it was generated."""
    from . import summary as _summary
    if s.get("summary") and s.get("provisional"):
        return "[b]Summary[/] [dim](live snapshot — refreshes on exit)[/]"
    if s.get("summary") and _summary.is_stale(
            {"msg_count": s.get("summary_msg_count") or 0}, s.get("message_count") or 0):
        return "[b]Summary (may be stale)[/]"
    return "[b]Summary[/]"


def _preview_text(s: dict) -> str:
    """Markup for the preview pane of a session `data` dict. Pure so it can be
    unit-tested without spinning up the app.

    The headline is the full display segment — the grid truncates the name to a
    fixed column width, so the preview is where you see it whole. The folder
    path, project, and the rest of the metadata follow as labelled fields."""
    segments, display = split_path(s.get("name_cached"))
    sid = s.get("sid") or ""
    headline = display or (sid[:8] if sid else "(unnamed)")
    context = f"{fmt_tokens(s.get('tokens_estimate', 0))} {fmt_pct(s.get('tokens_window_pct', 0))}"

    def field(label: str, value: str) -> str:
        return f"[b]{label:<10}[/]{_esc(value)}"

    lines = [
        f"[b]{_esc(headline)}[/]",
        "",
        field("Project", s.get("project_display") or s.get("project_label") or "(unknown)"),
        field("Path", s.get("project_path") or "(unknown)"),
    ]
    if s.get("worktree_size"):
        lines.append(field("Worktree", f"{s['worktree_size']} on disk"))
    lines += [
        field("Folder", "/".join(segments) or "(none)"),
        field("Branch", s.get("branch") or "(none)"),
        field("Active", fmt_age(s.get("last_active_at"))),
    ]
    st = s.get("expiry")
    if st and st.get("kind") != "none":
        lines.append(field("Expires", _expiry.preview_line(
            st, s.get("project_display") or s.get("project_label") or "")))
    lines += [
        field("Created", (s.get("created_at") or "")[:10] or "—"),
        field("Messages", str(s.get("message_count", 0))),
        field("Context", context),
        field("Model", s.get("model") or "(unknown)"),
        field("Session", sid or "—"),
    ]
    if s.get("last_launch_error"):
        lines += ["", "[b]Launch[/]", f"failed: {_esc(s['last_launch_error'])}"]
    lines += [
        "",
        "[b]Notes[/]",
        _esc(s.get("notes") or "(no notes)"),
        "",
        _summary_header(s),
        ("[dim]⏳ Summarising… (takes a few seconds)[/]" if s.get("summarizing")
         else _esc(s.get("summary") or "(no summary — press u to generate)")),
        "",
        "[b]First prompt[/]",
        _esc(s.get("first_prompt") or "(no first prompt recorded)"),
        "",
        "[b]Transcript[/]",
        _esc(s.get("transcript_path") or "(unknown path)"),
    ]
    return "\n".join(lines)


def _folder_has_sessions(index_data: dict, project: str, folder_segments: list) -> bool:
    """True if any session in `project` (a repo root) lives under the folder
    `folder_segments` (its name's folder path has them as a prefix). Pure, so it
    can be unit-tested. Unnamed sessions have no folder and never count."""
    n = len(folder_segments)
    for s in index_data.get("sessions", {}).values():
        if session_root(s) != project:
            continue
        name = s.get("name_cached")
        if not name:
            continue
        segs, _ = split_path(name)
        if segs[:n] == folder_segments:
            return True
    return False


def _empty_state_text(total_indexed: int, visible: int, unnamed_hidden: int,
                      filter_active: bool, scanned: bool,
                      view_mode: int = 0,
                      projects_filtered: bool = False) -> "str | None":
    """Message for the tree pane when no rows are visible, else None.

    Pure so it can be unit-tested. Branch order is deliberate: an active filter
    explains itself first (the user is mid-search), then the active-only mode,
    then hidden-unnamed, then the empty-index prompts — split by whether a
    rescan has already run, so a fruitless scan doesn't keep telling the user
    to "press F5"."""
    if visible > 0:
        return None
    if filter_active:
        return "No sessions match the current filter.\nPress Esc to clear it."
    if view_mode == 1:
        return "No active sessions right now.\nPress Tab to show all sessions."
    if unnamed_hidden > 0:
        return (f"{unnamed_hidden} unnamed session(s) hidden.\n"
                "Press Tab to cycle views, then r to name one.")
    if projects_filtered and total_indexed > 0:
        return ("No sessions in your open projects.\n"
                "Press o to choose which projects to show.")
    if total_indexed == 0:
        if scanned:
            return "No sessions found under ~/.claude/projects/."
        return ("No sessions indexed yet.\n"
                "Press F5 to scan ~/.claude/projects/ for your sessions.")
    return None


def _help_text() -> str:
    """Markup for the help overlay. Pure so it can be unit-tested. Explains the
    two non-obvious concepts (slash-folders, named-only visibility) and lists
    every keybinding, then credits the author."""

    def key(k: str, desc: str) -> str:
        return f"  [b]{k:<7}[/]{desc}"

    return "\n".join([
        "[b]session-explorer — help[/]",
        "",
        "[b]Naming & folders[/]",
        "A session's name doubles as its folder path. Slashes split it: the last",
        "segment is the display name, everything before it is the folder tree.",
        "  [b]team/planning/sprint14[/]  →  folders [b]team/planning[/], shown as [b]sprint14[/]",
        "Rename (r) or move (m) to re-file a session — there are no separate tags.",
        "",
        "[b]What you see[/]",
        "Only named (renamed) sessions show by default. Press [b]Tab[/] to cycle",
        "the view: named+active → active only → all (incl. unnamed) → back.",
        "",
        "[b]Open projects[/]",
        "The tree shows only the projects you've opened. Press [b]o[/] to choose",
        "them (or tick [b]All projects[/]). A running session in a closed project",
        "still shows, marked [dim]· not open[/], so you can always reach it.",
        "",
        "[b]Expiry rules[/]",
        "Press [b]t[/] on a folder (or project) to set how long its sessions live:",
        "keep forever, or [b]delete after N days idle[/]. Subfolders inherit. Where",
        "you file a session decides its fate — move it ([b]m[/]) to keep it. Running",
        "sessions and worktrees with uncommitted changes are never deleted.",
        "",
        "[b]Search[/]",
        "Press [b]f[/] to full-text search the current project's conversations —",
        "it reads the transcripts and lists sessions whose messages match, with",
        "snippets. [b]ctrl+u[/] includes unnamed sessions. (The [b]/[/] filter still",
        "matches names, notes, the first prompt and summaries only.)",
        "",
        "[b]Live sessions[/]",
        "Sessions running right now are flagged in the left column:",
        "  [green]⠿[/] spinner = working    [green]●[/] = idle, started here (Enter to jump in)",
        "  [green]○[/] = idle, running in another terminal (peek-only via Space)",
        "  [yellow]![/] = waiting for your permission (a tool-approval prompt)",
        "The subtitle shows [b]● N active[/]. Live rows refresh from their",
        "transcript about every 2s, so the first prompt, message count, tokens",
        "and context % fill in and tick up as the agent works. Live sessions",
        "show even when unnamed.",
        "",
        "[b]Worktrees[/]",
        "A [dark_green]⎇[/] after the name marks a session running in a git",
        "worktree; it turns [dark_red]⎇[/] if that worktree directory was deleted.",
        "Plain (no glyph) means a normal checkout. Updated on rescan ([b]F5[/]).",
        "Press [b]w[/] to reclaim a stopped worktree's directory — resume rebuilds it.",
        "Deleting a session ([b]d[/]) also removes its worktree and safe-deletes the",
        "merged branch (an unmerged branch, or a dirty tree, is kept).",
        "",
        "[b]Summaries[/]",
        "Named sessions can carry a short AI summary of what they were about,",
        "shown in the preview pane ([b]Space[/]). Turn on auto-summaries-on-exit in",
        "Settings ([b],[/]), or press [b]u[/] to summarise the selected session now —",
        "including a [b]running[/] one (a snapshot so far, refreshed when it exits).",
        "",
        "[b]Running sessions in tmux[/]",
        "When launched with tmux, the explorer stays in the left pane and the",
        "session you resume docks in a pane on the right:",
        "  • [b]Enter[/] (or double-click) docks a session beside the tree and",
        "    puts you in it; Enter on another session swaps it in (the previous",
        "    one keeps running in the background).",
        "  • [b]F9[/] (or click a pane) switches focus between tree and session.",
        "  • [b]F12[/] zooms the focused pane fullscreen; press again to restore.",
        "  • [b]Space[/] peeks a live snapshot of any session without docking it.",
        "  • [b]x[/] with sessions running asks whether to shut them all down or",
        "    leave them running (reattach next time you open the explorer).",
        "",
        "[b]Keys[/]",
        key("↑ ↓", "Move between rows"),
        key("← →", "Collapse / expand a folder or project"),
        key("Enter", "Resume: start & switch into the session (flip into a running one)"),
        key("2×click", "Same as Enter on a session row"),
        key("Space", "Peek a live snapshot / toggle the preview pane"),
        key("F9", "Switch focus between the explorer tree and the session"),
        key("F12", "Zoom the focused pane fullscreen (toggle)"),
        key("r / F2", "Rename a session (re-files it) or a folder (renames its subtree)"),
        key("m", "Move a session, or re-parent a whole folder, to another path"),
        key("n", "New folder under the current project/folder"),
        key("c", "New session (blank name → temporary unnamed; optional worktree)"),
        key("d", "Delete the selected session (+ its worktree), or an empty folder (confirms)"),
        key("w", "Remove the selected worktree's directory (branch + transcript kept)"),
        key("e", "Edit notes (Ctrl+S to save)"),
        key("u", "Summarise (or refresh) the selected session"),
        key("Tab", "Cycle view: named+active → active only → all"),
        key("z", "Collapse the tree to project roots (toggle)"),
        key("F5", "Rescan ~/.claude/projects/ — import pre-existing sessions"),
        key("/", "Live filter across name, notes, first prompt, summary"),
        key("o", "Open projects — choose which projects the tree shows"),
        key("t", "Expiry rule for the folder/project: inherit, keep, or delete after N days idle"),
        key("h", "Show this help"),
        key("Esc", "Close the preview, filter, or this help"),
        key("q", "Toggle the Queues pane (shared-resource leases)"),
        key("s", "Toggle shared-root queueing for the selected project"),
        key(",", "Settings — auto-summaries, retention, usage, queues, projects, tmux"),
        key("x", "Exit"),
        "",
        "[dim]Esc, q, h, or Space closes this help.[/]",
        "",
        f"[b]session-explorer v{__version__}[/]  ·  Made by Johan Lindahl  <johan.lindahl@snojken.com>",
        '[link="https://github.com/johan-lindahl/session-explorer"]https://github.com/johan-lindahl/session-explorer[/link]',
    ])


# Session names in the narrow Queues pane are truncated so a long title can't
# line-wrap and break the column alignment.
_QUEUE_NAME_MAX = 20


def _trunc(name: str, limit: int = _QUEUE_NAME_MAX) -> str:
    return name if len(name) <= limit else name[:limit - 1] + "…"


def _render_queue_rows(rows: list) -> str:
    """Render queue_view.snapshot() rows as pane markup (spec §9 mockup)."""
    lines = ["[b]Queues[/] [dim]— experimental[/]"]
    for r in rows:
        # Project/resource/holder names are user text — escape AFTER truncating
        # and padding (see _esc). A holder named `…-[ADMIN] …` used to take the
        # whole explorer down from here.
        label = f"{_basename(r['project'])} / {r['resource']}"
        name = _esc(f"{label:<26}")
        if r["live_root_block"]:
            who = _esc(_trunc(r["live_root_block"].get("name", "?")))
            lines.append(f"  {name}⛔ held by live session ‹{who}›")
            continue
        if r["holder"]:
            h = r["holder"]
            lines.append(
                f"  {name}● holder: ‹{_esc(_trunc(h['name']))}› ({_esc(h['elapsed'])})")
            if r["waiting"]:
                waits = " · ".join(f"‹{_esc(_trunc(w['name']))}› ({_esc(w['pos'])})"
                                   for w in r["waiting"])
                lines.append(f"  {'':<26}waiting: {waits}")
        else:
            lines.append(f"  {name}○ free")
    lines.append("[dim]press [b]s[/] to set up sharing · "
                 "guide: docs/queue-guide.md[/]")
    return "\n".join(lines)


def _basename(path: str) -> str:
    return os.path.basename(path.rstrip("/")) or path


class _PanelScreen(ModalScreen):
    """Base for the modal dialogs (rename, move, new folder, delete, notes, rescan progress): a centered rounded panel on a dimmed,
    translucent backdrop so the session tree shows through (matches the help
    overlay). Subclasses wrap their widgets in `Vertical(..., id="panel")` with a
    bold `.dialog-title` Label first and a dim `.dialog-hint` Label last. Each
    subclass keeps its own Esc binding/return value (unchanged behavior)."""

    DEFAULT_CSS = """
    _PanelScreen { align: center middle; background: $surface-darken-1 60%; }
    _PanelScreen #panel {
        width: auto; max-width: 80%; height: auto; max-height: 90%;
        padding: 1 2; border: round $accent; background: $surface;
    }
    _PanelScreen #panel Input,
    _PanelScreen #panel OptionList,
    _PanelScreen #panel TextArea { width: 60; }
    _PanelScreen #panel TextArea { min-height: 8; }
    _PanelScreen .dialog-title { text-style: bold; }
    _PanelScreen .dialog-hint { color: $text-muted; }
    """


class RenameScreen(_PanelScreen):
    """Prompt for a new session name. Returns the entered string or '' on cancel."""

    BINDINGS = [Binding("escape", "dismiss('')", "Cancel")]

    def __init__(self, current: str, title: str = "Rename session") -> None:
        super().__init__()
        self._current = current
        self._title = title

    def compose(self) -> ComposeResult:
        yield Vertical(
            Label(self._title, classes="dialog-title"),
            Input(value=self._current, id="rename-input"),
            Label("enter save · esc cancel", classes="dialog-hint"),
            id="panel",
        )

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value.strip())


class MoveScreen(_PanelScreen):
    """Pick or type a folder path (e.g. 'planning/sprint14').

    Returns "" to ungroup, the chosen/typed path string, or None on cancel.
    """

    BINDINGS = [Binding("escape", "dismiss(None)", "Cancel")]

    def __init__(self, project: str, existing_paths: list[str], current: str) -> None:
        super().__init__()
        self._project = project
        self._existing = sorted(set(existing_paths))
        self._current = current

    def compose(self) -> ComposeResult:
        opts = [Option("(ungroup)", id="__none__")] + [
            Option(p, id=p) for p in self._existing
        ]
        yield Vertical(
            Label(f"Move within '{_esc(self._project)}'  "
                  f"(current: {_esc(self._current or '(none)')})",
                  classes="dialog-title"),
            OptionList(*opts, id="move-list"),
            Input(placeholder="…or type a new path (e.g. team/planning)", id="move-input"),
            Label("enter / select to move · esc cancel", classes="dialog-hint"),
            id="panel",
        )

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        opt_id = event.option.id
        self.dismiss("" if opt_id == "__none__" else opt_id)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value.strip())


class NewFolderScreen(_PanelScreen):
    """Prompt for a folder path. The Input is prefilled with `prefix` (which
    ends in '/' when creating a child of an existing folder)."""

    BINDINGS = [Binding("escape", "dismiss('')", "Cancel")]

    def __init__(self, project: str, prefix: str = "") -> None:
        super().__init__()
        self._project = project
        self._prefix = prefix

    def compose(self) -> ComposeResult:
        yield Vertical(
            Label(f"New folder under '{_esc(self._project)}' (use / to nest)",
                  classes="dialog-title"),
            Input(value=self._prefix, id="newfolder-input"),
            Label("enter create · esc cancel", classes="dialog-hint"),
            id="panel",
        )

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value.strip())


class NewSessionScreen(_PanelScreen):
    """Create a new Claude session. Returns
    {name, cwd, worktree: bool, worktree_name: str} or None on cancel.

    The name Input prefills with the folder prefix (ends in '/') so the session
    nests in the current folder; a slash-path is folder placement exactly like
    rename/move. Enter from any Input gathers all fields and submits."""

    BINDINGS = [Binding("escape", "dismiss(None)", "Cancel")]

    def __init__(self, project: str, name_prefix: str = "", cwd: str = "",
                 *, root_is_shared: bool = False) -> None:
        super().__init__()
        self._project = project
        self._name_prefix = name_prefix
        self._cwd = cwd
        self._root_is_shared = root_is_shared
        self._wt_manual = False  # set once the user edits the worktree field

    def compose(self) -> ComposeResult:
        yield Vertical(
            Label(f"New session in '{_esc(self._project)}' (use / to nest)",
                  classes="dialog-title"),
            Input(value=self._name_prefix, placeholder="session name", id="ns-name"),
            Input(value=self._cwd, placeholder="working directory", id="ns-cwd"),
            Checkbox("Create git worktree (-w)", value=self._root_is_shared, id="ns-wt"),
            Input(value=(worktree_slug(self._name_prefix) if self._root_is_shared else ""),
                  placeholder="worktree name (optional)", id="ns-wtname",
                  disabled=not self._root_is_shared),
            Label("enter create · esc cancel", classes="dialog-hint"),
            id="panel",
        )

    def on_mount(self) -> None:
        # Textual selects all text on first focus, which would replace the
        # prefilled folder prefix on the first keystroke. Move the cursor to
        # the end so typing appends rather than overwrites.
        inp = self.query_one("#ns-name", Input)
        inp.cursor_position = len(inp.value)

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if event.checkbox.id == "ns-wt":
            wt = self.query_one("#ns-wtname", Input)
            wt.disabled = not event.value
            if event.value and not self._wt_manual and not wt.value:
                wt.value = worktree_slug(self.query_one("#ns-name", Input).value)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "ns-name" and not self._wt_manual:
            if self.query_one("#ns-wt", Checkbox).value:
                # Programmatic auto-fill: happens while #ns-name has focus, so
                # the resulting #ns-wtname Changed below sees an unfocused field
                # and is NOT treated as a manual edit.
                self.query_one("#ns-wtname", Input).value = worktree_slug(event.value)
        elif event.input.id == "ns-wtname":
            # A *user* edit requires #ns-wtname to be focused (the user is typing
            # in it); our auto-fill writes it while #ns-name is focused. Using
            # focus — not value comparison — correctly handles a user retyping the
            # SAME slug, which a value check (value == slug(name)) would miss.
            if event.input.has_focus:
                self._wt_manual = True

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(self._result())

    def _result(self) -> dict:
        return {
            "name": self.query_one("#ns-name", Input).value.strip(),
            "cwd": self.query_one("#ns-cwd", Input).value.strip(),
            "worktree": self.query_one("#ns-wt", Checkbox).value,
            "worktree_name": (self.query_one("#ns-wtname", Input)
                              .value.strip()[:WORKTREE_NAME_MAX]),
        }


class ConfirmScreen(_PanelScreen):
    """Yes/no confirmation modal. Returns True iff the user confirmed."""

    BINDINGS = [
        Binding("escape", "dismiss(False)", "Cancel"),
        Binding("y", "dismiss(True)", "Yes", show=False),
        Binding("n", "dismiss(False)", "No", show=False),
    ]

    def __init__(self, prompt: str, detail: str = "") -> None:
        super().__init__()
        self._prompt = prompt
        self._detail = detail

    def compose(self) -> ComposeResult:
        children = [Label(self._prompt, classes="dialog-title")]
        if self._detail:
            children.append(Label(self._detail, classes="dialog-hint"))
        children.append(Label("y yes · n / esc cancel", classes="dialog-hint"))
        yield Vertical(*children, id="panel")


class QuitScreen(_PanelScreen):
    """Exit guard when sessions are still running. Returns 'shutdown',
    'background', or None (cancel)."""

    BINDINGS = [
        Binding("s", "dismiss('shutdown')", "Shut down all", show=False),
        Binding("b", "dismiss('background')", "Leave running", show=False),
        Binding("escape", "dismiss(None)", "Cancel"),
        Binding("c", "dismiss(None)", "Cancel", show=False),
    ]

    def __init__(self, names: list) -> None:
        super().__init__()
        self._names = names

    def compose(self) -> ComposeResult:
        listing = "\n".join(f"  • {_esc(n)}" for n in self._names)
        yield Vertical(
            Label(f"{len(self._names)} Claude session(s) still running:\n{listing}",
                  classes="dialog-title"),
            Label("s shut down all · b leave running · esc/c cancel",
                  classes="dialog-hint"),
            id="panel",
        )


class SettingsScreen(_PanelScreen):
    """Persisted-preferences screen. ↑/↓ move · Enter/Space toggle · Esc close.
    Rows and their activation live on the app (_settings_rows/_settings_activate)
    so they're unit-testable; this screen is a thin re-rendering shell."""

    BINDINGS = [
        Binding("escape", "dismiss()", "Close"),
        Binding("enter", "toggle", "Toggle", show=False),
        Binding("space", "toggle", "Toggle", show=False),
    ]

    def compose(self) -> ComposeResult:
        yield Vertical(
            Label("Settings", classes="dialog-title"),
            OptionList(id="settings-list"),
            Label("↑↓ move · enter/space toggle · esc close", classes="dialog-hint"),
            id="panel",
        )

    def on_mount(self) -> None:
        self._rebuild()

    def on_screen_resume(self) -> None:
        # A row can push its own dialog (projects picker, retention days);
        # reflect its result when we're back on top.
        self._rebuild()

    def _rebuild(self) -> None:
        ol = self.query_one("#settings-list", OptionList)
        highlighted = ol.highlighted
        ol.clear_options()
        for rid, label in self.app._settings_rows():
            ol.add_option(Option(label, id=rid))
        if highlighted is not None and highlighted < ol.option_count:
            ol.highlighted = highlighted

    def action_toggle(self) -> None:
        ol = self.query_one("#settings-list", OptionList)
        if ol.highlighted is None:
            return
        rid = ol.get_option_at_index(ol.highlighted).id
        self.app._settings_activate(rid)
        self._rebuild()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.app._settings_activate(event.option.id)
        self._rebuild()


class NotesScreen(_PanelScreen):
    """Multi-line editor. Returns the new notes (may be empty) or None on cancel."""

    BINDINGS = [
        Binding("escape", "dismiss(None)", "Cancel"),
        Binding("ctrl+s", "save", "Save"),
    ]

    def __init__(self, current: str) -> None:
        super().__init__()
        self._current = current

    def compose(self) -> ComposeResult:
        self._ta = TextArea(self._current)
        yield Vertical(
            Label("Notes", classes="dialog-title"),
            self._ta,
            Label("ctrl-s save · esc cancel", classes="dialog-hint"),
            id="panel",
        )

    def action_save(self) -> None:
        self.dismiss(self._ta.text)


QUEUE_GUIDE_URL = ("https://github.com/johan-lindahl/session-explorer"
                   "/blob/main/docs/queue-guide.md")

# The resource id a fresh share is written under. An existing root-dir resource
# keeps its own id on re-share (so a legacy resource migrates in place).
SHARED_ROOT_RESOURCE_ID = "root"


def _existing_root_resource(config_path: str, project_id: str) -> tuple:
    """The project's `root-dir` resource as `(rid, resource)`, or `(None, {})`.

    There is at most one in practice; the lowest-sorted id wins if several."""
    from . import queue_config as _qc
    resources = _qc.list_resources(config_path, project_id)
    rid = next((r for r in sorted(resources)
                if resources[r].get("kind") == "root-dir"), None)
    return rid, (resources.get(rid, {}) if rid else {})


def _share_enable_detail() -> str:
    """The explainer shown in the enable-sharing confirm dialog — what enabling
    does, the experimental caveat, and the copyable guide URL."""
    return ("Worktree sessions are then blocked from touching the installed "
            "root directly; their work runs through `queue-run -- <cmd>` "
            "(overlay in → run → restore).\n"
            f"{QUEUE_EXPERIMENTAL}\n"
            f"Guide: {QUEUE_GUIDE_URL}")


class RescanScreen(_PanelScreen):
    """Progress panel for the F5 rescan. A centered _PanelScreen (matching the
    other dialogs) holding an indeterminate-then-determinate bar and an X/N
    status line. The app owns the scan worker and feeds this via
    `update_progress`; it dismisses the screen when the scan finishes. No
    bindings — the scan can't be cancelled, so Esc is intentionally inert."""

    BINDINGS: list = []

    DEFAULT_CSS = """
    RescanScreen #scanbar { width: 60; margin-top: 1; }
    """

    def compose(self) -> ComposeResult:
        self._status = Label("Scanning ~/.claude/projects/…", classes="dialog-hint")
        self._progress = ProgressBar(show_eta=False, id="scanbar")
        yield Vertical(
            Label("Rescanning", classes="dialog-title"),
            self._progress,
            self._status,
            id="panel",
        )

    def on_mount(self) -> None:
        # Indeterminate until the worker's pre-count lands the first total.
        self._progress.update(total=None, progress=0)

    def update_progress(self, done: int, total: int) -> None:
        self._status.update(f"Scanning ~/.claude/projects/…  {done}/{total}")
        self._progress.update(total=total or None, progress=done)


class HelpScreen(ModalScreen[None]):
    """Read-only help overlay. Any of Esc / q / h / Space closes it."""

    BINDINGS = [
        Binding("escape", "dismiss", "Close"),
        Binding("q", "dismiss", "Close", show=False),
        Binding("h", "dismiss", "Close", show=False),
        Binding("space", "dismiss", "Close", show=False),
    ]

    def compose(self) -> ComposeResult:
        yield VerticalScroll(Static(_help_text(), id="help-body"), id="help")


class ExpiryRuleScreen(_PanelScreen):
    """Choose the expiry rule for one folder/project node. Dismisses with
    "inherit" | "keep" | "days" (the app then asks for N) or None."""

    # Enter is bound on the screen (like SettingsScreen): the app's priority
    # Enter→resume binding is vetoed under a modal and never reaches the list.
    BINDINGS = [
        Binding("escape", "dismiss(None)", "Cancel"),
        Binding("enter", "choose", "Choose", show=False),
    ]

    def action_choose(self) -> None:
        ol = self.query_one("#expiry-list", OptionList)
        if ol.highlighted is not None:
            self.dismiss(ol.get_option_at_index(ol.highlighted).id)

    def __init__(self, where: str, effective: str, own) -> None:
        super().__init__()
        self._where = where
        self._effective = effective
        self._own = own

    def compose(self) -> ComposeResult:
        ol = OptionList(id="expiry-list")
        mark = lambda on: "●" if on else " "
        own = self._own or {}
        ol.add_option(Option(f"{mark(not own)} Inherit from parent", id="inherit"))
        ol.add_option(Option(f"{mark(bool(own.get('keep')))} Keep forever", id="keep"))
        days = own.get("expire_days")
        ol.add_option(Option(
            f"{mark(bool(days))} Delete after N days idle…" + (f"  (now {days}d)" if days else ""),
            id="days"))
        yield Vertical(
            Label(f"Expiry rule — {_esc(self._where)}", classes="dialog-title"),
            Label(f"Now: {_esc(self._effective)}", classes="dialog-hint"),
            ol,
            Label("Sessions idle longer than the rule are deleted; subfolders inherit.\n"
                  "Running sessions and dirty worktrees are never deleted.",
                  classes="dialog-hint"),
            Label("↑↓ move · enter choose · esc cancel", classes="dialog-hint"),
            id="panel",
        )

    def on_mount(self) -> None:
        ol = self.query_one("#expiry-list", OptionList)
        ol.highlighted = 0
        ol.focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)


class _PickerInput(Input):
    """Filter box for ProjectPickerScreen. Space ticks the highlighted row
    instead of typing: the app's priority Space→preview binding is vetoed by
    check_action while a modal is up, after which Textual hands the key to the
    focused Input (a screen-level priority binding never sees it)."""

    async def _on_key(self, event) -> None:
        if event.key == "space":
            event.stop()
            event.prevent_default()
            self.screen.action_toggle()
            return
        await super()._on_key(event)


class ProjectPickerScreen(_PanelScreen):
    """Choose which projects the tree shows (spec: "Open projects (`o`)").

    Focus stays in the filter input: typing narrows the list, ↑/↓ move, Space
    ticks, ctrl+a ticks/unticks every visible row, Enter confirms, Esc cancels.
    The first row is *All projects*. Dismisses with "*" (all), a list of root
    paths, or None (cancelled). Confirming with nothing ticked is refused."""

    ALL_ID = "__all__"

    BINDINGS = [
        Binding("escape", "dismiss(None)", "Cancel"),
        # priority: these keys must beat the focused filter Input (Space is
        # handled by _PickerInput — see its docstring).
        Binding("ctrl+a", "toggle_visible", "Toggle all", show=False, priority=True),
        Binding("up", "move(-1)", "Up", show=False, priority=True),
        Binding("down", "move(1)", "Down", show=False, priority=True),
    ]

    DEFAULT_CSS = """
    ProjectPickerScreen #picker-list { height: auto; max-height: 24; }
    ProjectPickerScreen #panel Input, ProjectPickerScreen #panel OptionList { width: 76; }
    """

    def __init__(self, catalog, current=None, title: str = "Open projects") -> None:
        super().__init__()
        self._catalog = list(catalog)
        self._title = title
        self._all = current == "*"
        known = {p["root"] for p in self._catalog}
        self._ticked: set = (set(current) & known) if isinstance(current, (list, set, tuple)) else set()

    def compose(self) -> ComposeResult:
        self._input = _PickerInput(placeholder="type to filter projects…", id="picker-filter")
        self._list = OptionList(id="picker-list")
        self._list.can_focus = False
        self._status = Label("", classes="dialog-hint", id="picker-status")
        yield Vertical(
            Label(self._title, classes="dialog-title"),
            self._input,
            self._list,
            self._status,
            Label("↑↓ move · space tick · ctrl+a tick shown · enter open · esc cancel",
                  classes="dialog-hint"),
            id="panel",
        )

    def on_mount(self) -> None:
        self._rebuild()
        self._input.focus()

    # -- rendering ---------------------------------------------------------
    def _visible(self) -> list:
        needle = self._input.value.strip().lower() if hasattr(self, "_input") else ""
        if not needle:
            return self._catalog
        return [p for p in self._catalog
                if needle in p["label"].lower() or needle in p["root"].lower()]

    def _row_text(self, p: dict):
        from rich.text import Text
        box = "[x]" if (self._all or p["root"] in self._ticked) else "[ ]"
        label = p["label"]
        if len(label) > 40:
            label = label[:39] + "…"
        t = Text(f"{box} {label:<40} ")
        t.append(f"{p['named']:>4} named  ", style="dim")
        t.append(f"{fmt_age(p['last_active']):>5}", style="dim")
        if p["live"]:
            t.append("  ●", style="green")
        return t

    def _rebuild(self) -> None:
        from rich.text import Text
        hl = self._list.highlighted
        self._list.clear_options()
        self._list.add_option(Option(Text(f"{'[x]' if self._all else '[ ]'} All projects "
                                          "(including new ones)"), id=self.ALL_ID))
        for p in self._visible():
            self._list.add_option(Option(self._row_text(p), id=p["root"]))
        n = self._list.option_count
        self._list.highlighted = min(hl if hl is not None else (1 if n > 1 else 0), n - 1)
        if self._all:
            self._status.update("All projects — every project shows, new ones too.")
        else:
            self._status.update(f"{len(self._ticked)} of {len(self._catalog)} projects ticked")

    # -- actions -----------------------------------------------------------
    def on_input_changed(self, event: Input.Changed) -> None:
        self._list.highlighted = None
        self._rebuild()

    def action_move(self, delta: int) -> None:
        n = self._list.option_count
        if not n:
            return
        cur = self._list.highlighted or 0
        self._list.highlighted = max(0, min(n - 1, cur + delta))

    def _toggle_id(self, oid) -> None:
        if oid == self.ALL_ID:
            self._all = not self._all
        elif oid:
            if self._all:
                # Leaving "all" by unticking one project: start from everything
                # except it, which is what the screen was showing.
                self._all = False
                self._ticked = {p["root"] for p in self._catalog}
            self._ticked ^= {oid}
        self._rebuild()

    def action_toggle(self) -> None:
        hl = self._list.highlighted
        if hl is None:
            return
        self._toggle_id(self._list.get_option_at_index(hl).id)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        # Mouse click on a row ticks it (keyboard Enter goes to the input → confirm).
        self._toggle_id(event.option.id)

    def action_toggle_visible(self) -> None:
        roots = {p["root"] for p in self._visible()}
        if self._all:
            self._all = False
            self._ticked = {p["root"] for p in self._catalog} - roots
        elif roots <= self._ticked:
            self._ticked -= roots
        else:
            self._ticked |= roots
        self._rebuild()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.action_confirm()

    def action_confirm(self) -> None:
        if self._all:
            self.dismiss("*")
        elif self._ticked:
            self.dismiss(sorted(self._ticked))
        else:
            self._status.update("[b]Tick at least one project[/b] (or All projects).")


class SearchScreen(ModalScreen):
    """Full-text search over one project's transcripts (spec 2026-07-01).
    Type a term in the search box, press Enter to scan. Matches are listed as
    sessions with in-context snippets; the results list stays hidden until a
    scan returns something, so there's no empty box to Tab into. Focus stays on
    the input after a search (edit + Enter to refine); Tab moves into the
    populated results, arrows navigate, Enter opens, Esc cancels. ctrl+u toggles
    including unnamed sessions.

    A per-project scan reads the JSONL bodies live (~1.4s for a 200-session
    project), so search is Enter-driven, not live-as-you-type."""

    BINDINGS = [
        Binding("escape", "dismiss(None)", "Cancel"),
        # priority so it fires before the focused Input, whose own ctrl+u would
        # otherwise "delete to line start" and swallow the toggle.
        Binding("ctrl+u", "toggle_unnamed", "Incl. unnamed", priority=True),
    ]

    def __init__(self, rows, project_label):
        super().__init__()
        self._rows = list(rows)            # all (sid, s) for the project
        self._project_label = project_label
        self.include_unnamed = False
        self._searched_once = False
        self._search_gen = 0               # bumped per search; stale renders drop
        self._results_by_sid = {}          # sid -> result, for the preview handoff

    def compose(self) -> ComposeResult:
        self._input = Input(placeholder="type a word, then press Enter…",
                            id="search-input")
        self._status = Label("", id="search-status")
        self._results = OptionList(id="search-results")
        yield Vertical(self._input, self._status, self._results, id="search-panel")

    def on_mount(self) -> None:
        self._input.border_title = f"Search {_esc(self._project_label)}"
        self._results.display = False       # no empty box to Tab into pre-search
        self._update_status_idle()
        self._input.focus()

    def _update_status_idle(self) -> None:
        toggle = "on" if self.include_unnamed else "off"
        self._status.update(
            f"[dim]Enter to search · ctrl+u include unnamed: [b]{toggle}[/b][/dim]")

    def action_toggle_unnamed(self) -> None:
        self.include_unnamed = not self.include_unnamed
        # Re-run if a query is present so the result set reflects the toggle;
        # otherwise just reflect the new state in the status line.
        if self._input.value.strip():
            self.run_worker(self._run_search())
        else:
            self._update_status_idle()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input is self._input:
            self.run_worker(self._run_search())

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list is self._results and event.option.id:
            sid = event.option.id
            # Hand the match to the app so the preview can show it in context
            # ("go to the find" — a resumed live session can't be scrolled).
            r = self._results_by_sid.get(sid)
            self.app._search_match = ({
                "sid": sid, "needle": self._input.value.strip(),
                "snippets": r["snippets"]} if r else None)
            self.dismiss(sid)

    async def _run_search(self) -> None:
        """Scan in a thread, then render on the UI thread. Awaitable so tests can
        drive it deterministically; guarded so a scan failure can't kill the app
        (see _summarize_tick / CLAUDE.md worker rule)."""
        from . import search as _search
        from textual.worker import WorkerCancelled
        needle = self._input.value.strip()
        if not needle:
            return
        self._search_gen += 1
        gen = self._search_gen
        self._status.update("[dim]searching…[/dim]")

        def progress(done, total):
            self.app.call_from_thread(
                self._status.update, f"[dim]searching… {done}/{total}[/dim]")

        def scan():
            return _search.search_project(
                self._rows, needle, include_unnamed=self.include_unnamed,
                progress=progress)

        # NOT exclusive: the scan runs inside this coroutine's own worker, so an
        # exclusive scan would cancel its own parent (→ WorkerCancelled). A
        # generation token discards a superseded search's results instead.
        try:
            results = await self.run_worker(scan, thread=True).wait()
        except WorkerCancelled:
            return                          # superseded/cancelled — not a failure
        except Exception:
            import traceback
            _log_line("conversation search failed (skipped):\n" + traceback.format_exc())
            self._status.update("[dim]search failed (see ~/.claude/session-explorer.log)[/dim]")
            return
        if gen != self._search_gen:
            return                          # a newer search superseded this one
        self._show_results(needle, results)

    def _show_results(self, needle, results) -> None:
        from . import search as _search
        from rich.text import Text
        self._searched_once = True
        self._results.clear_options()
        searched = sum(
            1 for _sid, s in self._rows
            if (self.include_unnamed or s.get("name_cached")))
        toggle = "on" if self.include_unnamed else "off"
        if not results:
            self._results.display = False   # nothing to Tab into
            self._status.update(
                _search.empty_state(needle, self._project_label, searched,
                                    self.include_unnamed))
            return
        self._results_by_sid = {r["sid"]: r for r in results}
        for r in results:
            markup = _search.format_session(r, needle)
            # Trailing blank line separates each session card from the next.
            self._results.add_option(Option(Text.from_markup(markup + "\n"), id=r["sid"]))
        self._results.display = True
        # Keep focus on the input so the query stays editable (edit + Enter to
        # refine); Tab moves into the now-populated list to pick.
        self._status.update(
            f"[dim]{len(results)} sessions ({searched} searched) · Tab to pick · "
            f"Enter to open · ctrl+u unnamed: [b]{toggle}[/b][/dim]")


class SessionExplorerApp(App):
    CSS = """
    #treepane { width: 1fr; }
    #extras { height: auto; max-height: 60%; }
    /* Compact layout (narrow pane): hide the extras wrapper rather than the
       preview/queues themselves — their inline display toggles would beat a
       stylesheet rule, and must survive the round trip untouched. */
    App.-compact #extras, App.-compact Footer { display: none; }
    #colheader { height: 1; padding: 0 1; color: $accent; text-style: bold; }
    #empty-state { padding: 2 2; color: $text-muted; }
    #queues { height: auto; max-height: 40vh; padding: 0 1; border-top: solid $accent; }
    Tree { padding: 0 1; width: 1fr; }
    #preview { height: auto; max-height: 40vh; padding: 0 1; border-top: solid $accent; }
    HelpScreen { align: center middle; }
    #help { width: 78; max-width: 90%; height: auto; max-height: 90%;
            padding: 1 2; border: round $accent; background: $surface; }
    SearchScreen { align: center middle; }
    #search-panel { width: 90; max-width: 95%; height: auto; max-height: 90%;
                    padding: 1 2; border: round $accent; background: $surface; }
    #search-input { border: round $accent; }
    #search-input:focus { border: round $accent; }
    #search-results { height: auto; max-height: 80%; }
    #search-status { color: $text-muted; padding: 0 1 1 1; }
    """

    BINDINGS = [
        Binding("enter", "resume", "Resume", priority=True),
        Binding("r", "rename", "Rename"),
        Binding("f2", "rename", "Rename", key_display="F2", show=False),
        Binding("m", "move", "Move"),
        Binding("n", "new_folder", "New folder"),
        Binding("c", "new_session", "New session"),
        Binding("d", "delete", "Delete"),
        Binding("w", "remove_worktree", "Remove worktree"),
        Binding("e", "notes", "Edit notes"),
        Binding("u", "update_summary", "Summarise"),
        Binding("tab", "cycle_view", "Cycle view", key_display="Tab", priority=True),
        Binding("z", "toggle_collapse", "Collapse tree"),
        Binding("g", "toggle_usage", "Usage bar"),
        Binding("f5", "rescan", "Rescan", key_display="F5"),
        Binding("space", "preview", "Preview", priority=True),
        Binding("slash", "filter", "Filter"),
        Binding("f", "search", "Search"),
        Binding("h", "help", "Help"),
        Binding("q", "toggle_queues", "Queues"),
        Binding("comma", "settings", "Settings"),
        Binding("o", "open_projects", "Projects", show=False),
        Binding("t", "expiry_rule", "Expiry rule", show=False),
        Binding("x", "quit", "Exit"),
        Binding("s", "resource_setup", "Shared resources", show=False),
        Binding("escape", "close_preview", "Close preview", show=False),
        # The Tree's own toggle keys (enter/space) are taken over by resume and
        # preview above, and this Textual version has no left/right binding, so
        # bind them explicitly or keyboard expand/collapse wouldn't work at all.
        Binding("right", "expand_node", "Expand", show=False),
        Binding("left", "collapse_node", "Collapse", show=False),
    ]

    def __init__(self, index_path: str | None = None,
                 projects_root: str | None = None) -> None:
        super().__init__()
        self._index_path = index_path or _index_path()
        # None → index.reindex/backfill use the default ~/.claude/projects.
        # Injected in tests to point the rescan at a fixture tree.
        self._projects_root = projects_root
        # One-shot guard for the legacy basename→root folder-store re-key.
        self._fs_keys_migrated: bool = False
        self._resume_target: str | None = None
        self._resume_cwd: str | None = None
        self._resume_worktree: str | None = None  # -w <leaf> for a re-isolate
        self._new_session_argv: list[str] | None = None
        self._new_session_cwd: str | None = None
        self._filter_needle: str = ""
        # Display mode cycled by Tab: 0 = named + active (default),
        # 1 = active only, 2 = all (incl. unnamed).
        self._view_mode: int = 0
        self._compact: bool = False   # narrow-pane layout; see _set_compact
        self._pane_width: "int | None" = None  # last Resize width (self.size lags it)
        # Flips after the first rescan so the empty-state can switch from
        # "press F5 to scan" to "no sessions found".
        self._scanned: bool = False
        # The live rescan progress modal while a scan runs, else None.
        self._rescan_screen: RescanScreen | None = None
        # Live-session state: sid -> "working"|"idle"|"needs_input", refreshed by _poll_live.
        self._live_states: dict[str, str] = {}
        self._spinner_frame: int = 0
        self._wt_size_cache: dict[str, str] = {}   # sid -> human size, lazy
        self._offered_cleanup: set[str] = set()     # sids already asked to clean
        self._summarizing: set[str] = set()          # sids with a summary in flight
        # sid -> (TreeNode, child_depth) for in-place glyph updates without a
        # full rebuild. Rebuilt by _populate.
        self._row_nodes: dict[str, tuple] = {}
        # sid to move the cursor to on the next populate where its row exists
        # (set after creating a new session). Cleared once honored.
        self._pending_select_sid: str | None = None
        # Same, for a folder/project node: (project, segments) of a folder that
        # was just moved/renamed, so the cursor follows it to its new path.
        self._pending_select_node: "tuple[str, tuple[str, ...]] | None" = None
        # Widget the previous click landed on (see on_click): a double-click
        # resumes only when BOTH of its clicks hit the tree.
        self._last_click_widget = None
        # Collapse-to-roots view: when on, projects/folders render collapsed
        # except those the user has drilled into (tracked in _expanded by key).
        # Stale keys (renamed/deleted nodes) are benign — they never match and
        # accumulate at most O(projects × folder-depth) per session.
        self._collapse_mode: bool = False
        self._expanded: set[str] = set()
        # sid -> reason a session past its folder expiry rule was kept (dirty
        # worktree); filled by _apply_expiry_result, shown in the preview.
        self._expiry_skips: dict = {}
        # tmux-hosted interaction layer (spec §1). The launcher sets
        # SESSION_EXPLORER_TMUX=1 when it wrapped us in the dedicated server;
        # _detect_tmux_hosted also recognises "running inside the dedicated
        # server" via $TMUX, so a lost env var can't flip us into the no-tmux
        # mode whose resume/new-session paths execvp the explorer's own pane
        # into claude and destroy the explorer window.
        self._tmux_enabled: bool = _detect_tmux_hosted()
        # sids that are live windows in *our* tmux server (accessible via flip),
        # refreshed by _poll_live. Distinct from sessions live in other terminals.
        self._our_windows: set = set()
        # Split-pane docking (spec 2026-06-02-split-pane-explorer-claude):
        # our own tmux pane id (from $TMUX_PANE), and the sid currently docked
        # as the right pane (None when only the explorer is shown).
        self._self_pane: str | None = os.environ.get("TMUX_PANE")
        self._docked_sid: str | None = None
        # Debounce timer for cursor-follow docking; reset on every cursor move.
        self._sync_timer = None
        # Usage-bar refresh timer (5-min interval); None when the bar is off.
        self._usage_timer = None
        # Queues pane (shared-resource leases). Visibility persists globally;
        # _queue_hint_forced shows a one-line activation hint after an explicit
        # `q` press even when nothing is configured (cleared on next toggle-off).
        self._queue_visible: bool = False
        self._queue_hint_forced: bool = False
        # Last search pick: {sid, needle, snippets} so the preview can show the
        # match in context after a search selection. Cleared implicitly — the
        # block only renders while the cursor is on that sid.
        self._search_match: "dict | None" = None

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        # App-level bindings (especially priority ones like Enter→resume) must
        # not fire while a modal screen is up; otherwise the modal's own Enter
        # handler (e.g. Input submit) never runs.
        if action in ("resume", "rename", "move", "new_folder", "new_session", "delete", "notes", "update_summary", "preview", "close_preview", "filter", "search", "cycle_view", "toggle_collapse", "toggle_usage", "rescan", "help", "expand_node", "collapse_node", "quit", "toggle_queues", "resource_setup", "settings", "open_projects", "expiry_rule") and isinstance(self.screen, ModalScreen):
            return False
        # While the filter Input is focused, never let `q`/`x`/`f` fire the global
        # Queues-toggle, Exit, or Search bindings — the keystrokes belong in the text.
        if action in ("quit", "toggle_queues", "search", "open_projects", "expiry_rule") and getattr(self, "_filter", None) is not None and self._filter.has_focus:
            return False
        # Tab is a priority binding (it must beat Textual's focus traversal), so
        # explicitly suppress it while the filter Input is focused — there, Tab
        # should not cycle the view.
        if action == "cycle_view" and getattr(self, "_filter", None) is not None and self._filter.has_focus:
            return False
        # The usage bar only exists in the tmux-hosted layout.
        if action == "toggle_usage" and not self._tmux_enabled:
            return False
        # `s` (shared-resource setup) is only meaningful with a project selected.
        if action == "resource_setup":
            proj, _ = self._project_and_prefix_for_cursor()
            return proj is not None
        return True

    def on_click(self, event) -> None:
        # Double-click on a session row == pressing Enter on it. The single click
        # that precedes it has already moved the tree cursor to that row, so
        # action_resume acts on the right session. Scoped to the tree so clicks
        # elsewhere (preview pane, etc.) don't resume.
        #
        # Both clicks must hit the tree: Textual chains clicks by screen cell +
        # time alone, so double-clicking an option in a modal (e.g. a folder in
        # the Move dialog) dismisses it on click 1 and click 2 lands on the tree
        # beneath as chain=2 — resuming whatever stopped session is under the
        # mouse.
        prev, self._last_click_widget = self._last_click_widget, event.widget
        if (getattr(event, "chain", 1) == 2 and event.widget is self._tree
                and prev is self._tree):
            node = self._tree.cursor_node
            if node and node.data and "sid" in node.data:
                self.action_resume()

    def on_key(self, event) -> None:
        # Hide the filter on Esc and refocus the tree. Stopping the event here
        # keeps the global Esc→close_preview binding from also firing.
        if event.key == "escape" and self._filter.has_focus:
            self._filter.value = ""
            self._filter_needle = ""
            self._filter.display = False
            self._filter.disabled = True
            self._tree.focus()
            self._populate()
            event.stop()

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)
        self._colheader = Static(_column_header(), id="colheader")
        self._tree: Tree[dict] = Tree("sessions")
        self._tree.show_root = False  # root is redundant with the Header title
        self._tree.guide_depth = GUIDE_DEPTH
        self._preview = Static("", id="preview")
        self._preview.display = False
        self._empty = Static("", id="empty-state")
        self._empty.display = False
        self._queues = Static("", id="queues")
        self._queues.display = False
        # The preview sits under the tree (above the queues pane), not to the
        # right: the explorer is the left tmux pane, so a right-side preview gets
        # squeezed against a docked session. Vertical stacking suits the narrow
        # left pane. See 2026-07-01 session-summaries design.
        yield Vertical(self._colheader, self._tree,
                       Vertical(self._preview, self._queues, id="extras"),
                       self._empty, id="treepane")
        self._filter = Input(placeholder="filter…", id="filter")
        self._filter.display = False
        self._filter.disabled = True  # also prevents focus while hidden
        yield self._filter
        yield Footer()

    def _claude_dir(self) -> str:
        return os.path.dirname(os.path.abspath(self._index_path))

    def _live_path(self) -> str:
        from . import live as _live
        return os.environ.get("SESSION_EXPLORER_LIVE") or _live.default_path_for(self._index_path)

    def _ui_path(self) -> str:
        from . import ui_state as _ui
        return _ui.default_path_for(self._index_path)

    def _queue_config_path(self) -> str:
        from . import queue_config as _qc
        return os.environ.get("SESSION_EXPLORER_QUEUE_CONFIG") or _qc.default_path_for(self._index_path)

    def _queues_root(self) -> str:
        return os.environ.get("SESSION_EXPLORER_QUEUES_ROOT") or os.path.join(self._claude_dir(), "session-explorer-queues")

    def on_mount(self) -> None:
        self.title = "session-explorer"
        # Mark our own pane remain-on-exit=failed (tmux >= 3.2; best-effort):
        # a crashed TUI then leaves a dead pane with the traceback on screen
        # instead of closing — which handed the window to the docked claude
        # pane, the "/open reattaches into a fullscreen claude" failure. The
        # launcher respawns the dead pane on the next /open.
        if self._tmux_enabled and self._self_pane:
            try:
                _tmux.set_remain_on_exit(self._self_pane)
            except Exception:
                pass
            # A fresh/respawned TUI can inherit a docked claude pane from a
            # previous process lifetime (crash-respawn, or a manual restart
            # while docked). We have no _docked_sid for it, so a later dock
            # would stack a second pane. Break any leftover out to its own
            # background window so we start single-paned (it keeps running,
            # re-dockable from the tree). Safe no-op unless our pane is really
            # in this window — see tmux.reclaim_explorer_panes.
            try:
                _tmux.reclaim_explorer_panes(self._self_pane)
            except Exception:
                pass
        self._populate()
        from . import ui_state as _ui
        self._queue_visible = bool(_ui.load(self._ui_path()).get("queue_pane_visible"))
        self._render_queues()  # content-gated; renders nothing if empty
        # Belt-and-braces: ensure preview is hidden after first compose pass.
        self._preview.display = False
        # Read the live registry before any first-run dialog: the open-projects
        # picker pre-ticks (and marks ●) projects with a running session, and
        # would otherwise see none on the very first frame.
        self._poll_live()
        # Opt-in retention: neutralising cleanupPeriodDays modifies the user's
        # settings.json, so ask once on first launch rather than have the hook
        # do it silently. Then (after the choice) pop the first-run help.
        from . import retention
        cd = self._claude_dir()
        if not retention.is_decided(cd):
            def after(ok: bool) -> None:
                if ok:
                    retention.enable(cd)
                else:
                    retention.decline(cd)
                self._maybe_pick_projects(self._maybe_open_help)
            self.push_screen(
                ConfirmScreen(
                    "Let session-explorer manage session retention?\n\n"
                    "This sets Claude Code's cleanupPeriodDays to 36500 (your "
                    "current value is backed up) so old sessions expire on the "
                    "plugin's schedule instead of Claude's. Restored on uninstall.\n"
                    "Choose No to leave Claude's native cleanup in charge."
                ),
                after,
            )
        else:
            self._maybe_pick_projects(self._maybe_open_help)
        # Live-session indicator: animate working rows (first poll ran above).
        self.set_interval(LIVE_POLL_INTERVAL, self._poll_live)
        self.set_interval(SPINNER_INTERVAL, self._tick_spinner)
        self.set_interval(SNAPSHOT_POLL_INTERVAL, self._refresh_preview)
        # Heal sessions Claude Code relocated out of a removed worktree (their
        # index row's transcript_path dangles, so they'd vanish from the tree).
        # Once at launch, then on a slow timer to catch out-of-band relocations
        # (a native `/resume` in another terminal) while the explorer is open.
        self._reconcile_relocated()
        self.set_interval(RECONCILE_POLL_INTERVAL, self._reconcile_relocated)
        # Folder expiry rules: one pass at launch, then hourly.
        self._expiry_pass()
        self.set_interval(EXPIRY_POLL_INTERVAL, self._expiry_pass)
        # Usage bar: restore it if the user left it enabled, but only in the
        # tmux-hosted layout (it has nowhere to render otherwise).
        if self._tmux_enabled and self._usage_enabled():
            self._start_usage()
        # Compact layout if we start narrow (e.g. launched/attached from a phone).
        self._set_compact(self.size.width < COMPACT_WIDTH)

    def _tmux_decline_marker(self) -> str:
        return os.path.join(self._claude_dir(), ".session-explorer.tmux-declined")

    def _maybe_offer_tmux(self) -> None:
        # Only when NOT tmux-hosted (tmux was absent at /open) and not already
        # declined. Mirrors the retention one-time prompt.
        # Escape hatch for automated/non-interactive runs (CI, scripted launch):
        # SESSION_EXPLORER_TMUX_NO_OFFER=1 suppresses the install nag entirely.
        if os.environ.get("SESSION_EXPLORER_TMUX_NO_OFFER"):
            return
        if self._tmux_enabled or os.path.exists(self._tmux_decline_marker()):
            return
        if _tmux.available():       # present now but launch wasn't wrapped; skip
            return

        def after(ok: bool) -> None:
            if not ok:
                open(self._tmux_decline_marker(), "a").close()
            else:
                import platform
                from . import tmux_install
                cmd = tmux_install.install_command(platform.system()) \
                    or "see https://github.com/tmux/tmux/wiki/Installing"
                self.push_screen(ConfirmScreen(
                    f"Run this, then re-open the explorer:\n\n  {cmd}\n\n(y/esc)"))
        self.push_screen(ConfirmScreen(
            "Run multiple sessions and monitor them live inside the explorer?\n"
            "This needs tmux, which isn't installed. Set it up? (y = how, n = no)"),
            after)

    # -- open projects (spec "Open projects (`o`)") ------------------------
    def _open_projects(self):
        """The saved selection: None (unset), "*" (all) or a list of roots."""
        from . import ui_state as _ui
        try:
            return _ui.get_open_projects(self._ui_path())
        except Exception:
            return None

    def _launch_cwd(self) -> "str | None":
        try:
            with open(os.path.join(self._claude_dir(),
                                   ".session-explorer.launch-cwd")) as f:
                return f.read().strip() or None
        except OSError:
            return None

    def _project_catalog(self) -> list:
        from . import folder_store as _fs
        data = _index.load(self._index_path)
        fs_data = _fs.load(_fs.default_path_for(self._index_path))
        return project_catalog(data, fs_data, set(self._live_states))

    def _open_project_picker(self, first_run: bool = False, then=None) -> None:
        from . import ui_state as _ui
        catalog = self._project_catalog()
        current = self._open_projects()
        if current is None:
            # First run: pre-tick projects with a running session and the
            # project /open was invoked from.
            pre = {p["root"] for p in catalog if p["live"]}
            lr = launch_root([p["root"] for p in catalog], self._launch_cwd())
            if lr:
                pre.add(lr)
            current = sorted(pre)

        def after(val) -> None:
            if val is not None:
                try:
                    _ui.set_open_projects(self._ui_path(), val)
                except Exception:
                    import traceback
                    _log_line("saving open projects failed:\n" + traceback.format_exc())
                self._populate()
            if then is not None:
                then()

        title = ("Which projects do you want to open?" if first_run
                 else "Open projects")
        self.push_screen(ProjectPickerScreen(catalog, current, title=title), after)

    def _maybe_pick_projects(self, then) -> None:
        """Every launch with no saved selection shows the picker (Esc skips it
        for this run only). Suppressible for non-interactive runs / tests."""
        if (self._open_projects() is not None
                or os.environ.get("SESSION_EXPLORER_PROJECTS_NO_PROMPT")):
            then()
            return
        self._open_project_picker(first_run=True, then=then)

    def action_open_projects(self) -> None:
        self._open_project_picker()

    def _maybe_open_help(self) -> None:
        self._maybe_offer_tmux()
        # First run only: pop the help overlay so newcomers learn the slash-
        # folder naming and the named-only default. The marker is written up
        # front so a crash mid-session still counts as "seen".
        if not os.path.exists(self._help_marker_path()):
            self._mark_help_seen()
            self.action_help()
        self._maybe_prompt_summaries()

    def _maybe_prompt_summaries(self) -> None:
        """One-time discoverability nudge: introduce summaries + offer auto-on-exit,
        then reveal the preview pane once. Only when there's ≥1 named session so a
        brand-new empty install isn't nagged (it'll appear on a later launch)."""
        # Escape hatch for automated/non-interactive runs (CI, scripted launch,
        # the test suite): suppress the one-time nag entirely. Mirrors
        # SESSION_EXPLORER_TMUX_NO_OFFER.
        if os.environ.get("SESSION_EXPLORER_SUMMARY_NO_PROMPT"):
            return
        from . import summary as _summary
        cd = self._claude_dir()
        if _summary.prompted(cd):
            return
        try:
            sessions = _index.load(self._index_path).get("sessions", {})
        except Exception:
            return
        if not any(s.get("name_cached") for s in sessions.values()):
            return

        def after(ok: bool) -> None:
            _summary.set_auto(cd, bool(ok))
            _summary.mark_prompted(cd)
            self._preview.display = True   # reveal so the user sees where summaries live
            self._refresh_preview()

        self.push_screen(ConfirmScreen(
            "session-explorer can summarise what each session was about — shown in the "
            "details pane (Space).",
            detail="Auto-summarise sessions when you leave them? "
                   "(You can also press u to summarise the selected one anytime.)"),
            after)

    def _help_marker_path(self) -> str:
        return os.path.join(
            os.path.dirname(os.path.abspath(self._index_path)),
            ".session-explorer.help-seen",
        )

    def _mark_help_seen(self) -> None:
        try:
            open(self._help_marker_path(), "a").close()
        except OSError:
            pass

    def _matches(self, sid: str, s: dict) -> bool:
        if not self._filter_needle:
            return True
        n = self._filter_needle
        haystacks = [
            s.get("name_cached") or "",
            s.get("notes") or "",
            s.get("first_prompt") or "",
            s.get("summary") or "",
            sid,
        ]
        return any(n in h.lower() for h in haystacks)

    def _populate(self) -> None:
        from . import folder_store as _fs
        # The cursor is an identity (a session, or a project/folder node), not a
        # line number: Tree.clear() keeps cursor_line, so without this a rebuild
        # that shifts rows (a move, a rename, a new session above) silently
        # leaves the cursor on whichever row now occupies that line —
        # cursor-follow then closes the docked pane and the next Enter resumes
        # that stranger. Re-applied at the end of the rebuild.
        prev_cursor = self._cursor_identity()
        self._tree.clear()
        self._row_nodes = {}
        if not self._fs_keys_migrated:
            # One-shot: re-key any legacy basename-keyed folder store to repo
            # roots before the first render so it lines up with the root-keyed
            # tree (see index.migrate_folder_store_keys). Idempotent + cheap.
            _index.migrate_folder_store_keys(
                self._index_path, _fs.default_path_for(self._index_path))
            self._fs_keys_migrated = True
        data = _index.load(self._index_path)
        # Merge stored summaries into the in-memory session dicts so the preview
        # and the `/` filter (which already searches s["summary"]) see them,
        # without bloating the on-disk index.
        from . import summary as _summary
        _sums = _summary.load(_summary.default_path_for(self._index_path)).get("summaries", {})
        for _sid, _s in data.get("sessions", {}).items():
            _se = _sums.get(_sid)
            if _se:
                _s["summary"] = _se.get("text")
                _s["summary_msg_count"] = _se.get("msg_count")
        fs_data = _fs.load(_fs.default_path_for(self._index_path))
        live_ids = set(self._live_states)
        if self._compact:
            self._populate_compact(data, fs_data, live_ids)
            self._restore_after_populate(prev_cursor)
            return
        from datetime import datetime as _dt, timezone as _tz
        _now = _dt.now(_tz.utc)
        _rules_cache: dict = {}

        def rules_for(project):
            r = _rules_cache.get(project)
            if r is None:
                r = _rules_cache[project] = _expiry.project_rules(fs_data, project)
            return r
        full_tree = build_nested_tree(
            data, fs_data,
            include_unnamed=(self._view_mode == 2),
            live_ids=live_ids,
            live_only=(self._view_mode == 1),
        )
        # Open-project selection (spec "Open projects (`o`)"): applied at the
        # project level before the view mode / filter / collapse act within it.
        open_sel = self._open_projects()
        tree = filter_open_projects(full_tree, open_sel, live_ids)
        selected = set(open_sel) if isinstance(open_sel, list) else None
        # Only mode 0 hides unnamed stubs; surface the count so the subtitle and
        # empty-state can advertise the Tab cycle. Counted within the open
        # projects only — hidden projects' stubs aren't the user's concern.
        unnamed_hidden = 0
        if self._view_mode == 0:
            unnamed_hidden = sum(
                1 for s in data.get("sessions", {}).values()
                if not s.get("name_cached")
                and (selected is None or session_root(s) in selected)
            )
        root = self._tree.root
        root.expand()

        def count(node):
            return len(node["_sessions"]) + sum(count(c) for c in node["_folders"].values())

        total = sum(count(p) for p in tree.values())
        projects = (f"{len(tree)} of {len(full_tree)} projects (o)"
                    if selected is not None else f"{len(tree)} projects")
        active = len(self._live_states)
        active_suffix = f" · ● {active} active" if active else ""
        if self._view_mode == 1:
            # In active-only mode `total` already counts only live sessions, so
            # active_suffix would just repeat it — omit it here.
            self.sub_title = f"Active only — {total} sessions (Tab)"
        elif self._view_mode == 2:
            self.sub_title = (f"All sessions incl. unnamed — {total} across "
                              f"{projects}{active_suffix} (Tab)")
        elif unnamed_hidden:
            self.sub_title = (f"{total} sessions across {projects} · "
                              f"{unnamed_hidden} unnamed hidden (Tab){active_suffix}")
        else:
            self.sub_title = f"{total} sessions across {projects}{active_suffix}"

        # Empty-state: when no session rows would render (after the filter),
        # show an actionable message in place of the tree instead of blank space.
        def visible_count(node):
            n = sum(1 for sid, s in node["_sessions"] if self._matches(sid, s))
            return n + sum(visible_count(c) for c in node["_folders"].values())

        visible = sum(visible_count(p) for p in tree.values())
        msg = _empty_state_text(
            total_indexed=len(data.get("sessions", {})),
            visible=visible,
            unnamed_hidden=unnamed_hidden,
            filter_active=bool(self._filter_needle),
            scanned=self._scanned,
            view_mode=self._view_mode,
            projects_filtered=(selected is not None and len(tree) < len(full_tree)),
        )
        if msg is None:
            self._empty.display = False
            self._tree.display = True
            self._colheader.display = True
        else:
            self._empty.update(msg)
            self._empty.display = True
            self._tree.display = False
            self._colheader.display = False

        # `child_depth` is the tree depth (number of guide levels) of any leaf
        # or folder added at this level. With show_root=False, a session that
        # sits directly under a project node is at tree depth 1; one under a
        # folder is at depth 2; and so on. `_row_label` uses the same number
        # to choose name-field width so stat columns land at a constant
        # absolute screen column.
        # `child_depth` is the tree depth (number of guide levels) of any leaf
        # or folder added at this level. With show_root=False, a session that
        # sits directly under a project node is at tree depth 1; one under a
        # folder is at depth 2; and so on. `_row_label` uses the same number
        # to choose name-field width so stat columns land at a constant
        # absolute screen column.
        #
        # We also attach structured `data` to every project and folder node so
        # `_project_and_prefix_for_cursor` can read the project root and folder
        # segments directly instead of reverse-parsing the rendered label.
        # `project` carries the repo *root* (stable node identity); `label` is
        # the disambiguated display name shown to the user.
        def render(parent, project, label, segments, node, child_depth):
            for sid, s in node["_sessions"]:
                if self._matches(sid, s):
                    glyph = _glyph(self._live_states.get(sid), self._spinner_frame,
                                   self._ours_flag(sid))
                    wt = _leaf_worktree_state(s)
                    rules = rules_for(project)
                    st = _expiry.status(s, rules, _now) if rules else None
                    if st and _expiry.is_expired(st) and sid in self._expiry_skips:
                        st["skip_reason"] = self._expiry_skips[sid]
                    s = {**s, "expiry": st}
                    leaf = parent.add_leaf(
                        self._leaf_label(sid, s, child_depth, glyph, wt),
                        data={"sid": sid, **s, "worktree_state": wt,
                              "project_display": label})
                    self._row_nodes[sid] = (leaf, child_depth)
            for name in sorted(node["_folders"]):
                child = node["_folders"][name]
                child_segs = segments + [name]
                fkey = self._node_key(project, child_segs)
                fbadge = _expiry.badge(rules_for(project).get("/".join(child_segs)))
                folder_node = parent.add(
                    f"{_esc(name)}/" + (f" [dim]{fbadge}[/]" if fbadge else ""),
                    expand=self._should_expand(fkey),
                    data={"project": project, "segments": child_segs},
                )
                render(folder_node, project, label, child_segs, child, child_depth + 1)

        for project in sorted(tree, key=lambda r: tree[r]["_label"].lower()):
            node = tree[project]
            label = node["_label"]
            suffix = " [dim]· not open[/]" if node.get("_not_open") else ""
            pbadge = _expiry.badge(rules_for(project).get(""))
            if pbadge:
                suffix = f" [dim]{pbadge}[/]" + suffix
            proj_node = root.add(
                f"{_esc(label)} ({count(node)}){suffix}",
                expand=self._should_expand(project),
                data={"project": project, "segments": []},
            )
            # Project sits at tree depth 0 (show_root=False); its direct
            # children — both ungrouped sessions and top-level folders — are at
            # tree depth 1.
            render(proj_node, project, label, [], node, child_depth=1)

        self._restore_after_populate(prev_cursor)

    def _restore_after_populate(self, prev_cursor: "tuple | None") -> None:
        """Tail of every rebuild (full or compact)."""
        # Honor a pending select (a just-created / just-moved session, or a
        # just-moved folder) once its row exists: open its ancestors so it is
        # visible, then put the cursor on it. Otherwise keep the cursor on the
        # same session/folder it was on before the rebuild.
        if self._pending_select_sid and self._pending_select_sid in self._row_nodes:
            leaf = self._row_nodes[self._pending_select_sid][0]
            self._reveal(leaf)
            self._move_cursor_to(leaf)
            self._pending_select_sid = None
        elif (self._pending_select_node
              and (fnode := self._find_node(*self._pending_select_node)) is not None):
            self._reveal(fnode)
            self._move_cursor_to(fnode)
            self._pending_select_node = None
        else:
            self._apply_cursor_identity(prev_cursor)

    def _apply_cursor_identity(self, prev_cursor: "tuple | None") -> None:
        """Put the cursor back on a _cursor_identity() result, if it still has
        a row (a session) or node (a project/folder)."""
        if prev_cursor is not None:
            kind, *key = prev_cursor
            if kind == "sid":
                self._restore_cursor_to_sid(key[0])
            else:
                fnode = self._find_node(key[0], key[1])
                if fnode is not None:
                    self._move_cursor_to(fnode)

    def _populate_compact(self, data: dict, fs_data: dict, live_ids: set) -> None:
        """Compact layout body of _populate: a flat list of every running
        session — regardless of view mode (Tab/u) and open projects (o), since
        on a phone the question is only "which agents are running / waiting".
        Order follows the full tree (project label, then each node's sessions
        before its sorted folders) so the list is stable while browsing."""
        tree = build_nested_tree(data, fs_data, include_unnamed=True,
                                 live_ids=live_ids, live_only=True)
        root = self._tree.root
        root.expand()
        self._colheader.display = False
        self.title = _compact_title(self._live_states)
        self.sub_title = ""
        added = 0

        def walk(node: dict, label: str) -> None:
            nonlocal added
            for sid, s in node["_sessions"]:
                if not self._matches(sid, s):
                    continue
                wt = _leaf_worktree_state(s)
                leaf_data = {"sid": sid, **s, "worktree_state": wt,
                             "project_display": label}
                glyph = _glyph(self._live_states.get(sid), self._spinner_frame,
                               self._ours_flag(sid))
                leaf = root.add_leaf(self._leaf_label(sid, leaf_data, 0, glyph, wt),
                                     data=leaf_data)
                self._row_nodes[sid] = (leaf, 0)
                added += 1
            for name in sorted(node["_folders"]):
                walk(node["_folders"][name], label)

        for project in sorted(tree, key=lambda r: tree[r]["_label"].lower()):
            walk(tree[project], tree[project]["_label"])
        self._empty.update("no running sessions")
        self._empty.display = added == 0
        self._tree.display = added > 0

    def _leaf_label(self, sid: str, data: dict, depth: int, glyph: str,
                    wt_state: "str | None") -> str:
        """The one place a session row's label is built, so every relabel
        path (spinner, live refresh, worktree flip) honours the layout."""
        if self._compact:
            # Tree padding (2) + scrollbar room (2) come out of the pane width.
            width = self._pane_width or self.size.width
            return _compact_row_label({"sid": sid, **data}, glyph, max(10, width - 4))
        return _row_label(sid, data, depth, glyph, wt_state)

    def _set_compact(self, on: bool) -> None:
        """Switch layout. No-op unless the mode actually flips.

        The Mac and the phone take turns on one window, so the round trip must
        not cost the Mac its place: entering compact remembers where the cursor
        was (often a stopped session or a folder, which have no compact row) and
        prefers the already-docked session so cursor-follow doesn't swap the
        dock; leaving compact puts the cursor back there — unless the user
        browsed to another agent on the phone, which then wins."""
        if on == self._compact:
            return
        if on:
            self._compact_saved = self._cursor_identity()
            self._compact = True
            self.set_class(True, "-compact")
            self._compact_entry_sid = None
            self._populate()
            # Tree resolves cursor_node lazily: read where the rebuild left the
            # cursor only after the refresh, or it still reports the old row.
            self.call_after_refresh(self._after_enter_compact)
        else:
            here = self._selected_sid()
            browsed = here != getattr(self, "_compact_entry_sid", None)
            self._compact = False
            self.set_class(False, "-compact")
            self.title = "session-explorer"
            self._populate()
            if browsed:
                self._restore_cursor_to_sid(here)
            else:
                self._apply_cursor_identity(getattr(self, "_compact_saved", None))

    def _after_enter_compact(self) -> None:
        if not self._compact:
            return
        docked = getattr(self, "_docked_sid", None)
        if (self._cursor_identity() != self._compact_saved
                and docked in self._row_nodes):
            self._move_cursor_to(self._row_nodes[docked][0])
            self.call_after_refresh(self._record_compact_entry)
        else:
            self._record_compact_entry()

    def _record_compact_entry(self) -> None:
        self._compact_entry_sid = self._selected_sid()

    def on_resize(self, event) -> None:
        self._pane_width = event.size.width
        narrow = event.size.width < COMPACT_WIDTH
        if narrow and self._compact:
            self._relabel_live_rows()   # e.g. phone rotated: refit the rows
        self._set_compact(narrow)

    def _cursor_identity(self) -> "tuple | None":
        """What the cursor is on, independent of line: ("sid", sid) for a
        session row, ("node", project, segments) for a project/folder node."""
        node = self._tree.cursor_node
        d = (node.data or {}) if node is not None else {}
        if d.get("sid"):
            return ("sid", d["sid"])
        if "project" in d:
            return ("node", d["project"], tuple(d.get("segments") or ()))
        return None

    def _find_node(self, project: str, segments: "tuple[str, ...]"):
        """The project (segments == ()) or folder node for `project`/`segments`
        in the current tree, or None."""
        want = tuple(segments)
        stack = list(self._tree.root.children)
        while stack:
            n = stack.pop()
            d = n.data or {}
            if "sid" in d or "project" not in d:
                continue
            if d["project"] == project and tuple(d.get("segments") or ()) == want:
                return n
            stack.extend(n.children)
        return None

    def _reveal(self, node) -> None:
        """Expand every ancestor of `node` (recording them as user-opened so a
        collapse-mode rebuild keeps them open) so its row is visible."""
        anc = node.parent
        while anc is not None and anc is not self._tree.root:
            anc.expand()
            d = anc.data or {}
            if "project" in d:
                self._expanded.add(self._node_key(d["project"], d.get("segments") or []))
            anc = anc.parent

    def _move_cursor_to(self, node) -> None:
        """Put the cursor on `node`, or — if it sits inside a collapsed
        project/folder and so has no line — on its nearest visible ancestor.
        (move_cursor on a line-less node would reset the cursor to -1.)"""
        try:
            # A fresh _populate() clears the tree's line cache, leaving every
            # TreeNode._line at -1 until the next layout pass. move_cursor reads
            # node._line, so force the line cache to rebuild first. Accessing
            # _tree_lines triggers _build(), which assigns _line to every
            # *visible* node; nodes under a collapsed parent stay at -1.
            self._tree._tree_lines  # noqa: B018  (property access rebuilds the cache)
            while (node is not None and node is not self._tree.root
                   and node._line < 0):
                node = node.parent
            if node is None or node is self._tree.root:
                return
            self._tree.move_cursor(node)
        except Exception:
            pass

    def action_expand_node(self) -> None:
        node = self._tree.cursor_node
        if node is not None and node.allow_expand:
            node.expand()

    def action_collapse_node(self) -> None:
        node = self._tree.cursor_node
        if node is not None and node.allow_expand:
            node.collapse()

    def _undock_current(self) -> None:
        """Break the docked claude pane back out to a background window so it
        keeps running off-screen. No-op when nothing is docked."""
        if not self._docked_sid:
            return
        pane = _tmux.docked_pane(self._self_pane)
        if pane:
            _tmux.undock(pane, self._docked_sid)
        self._docked_sid = None

    def _join_docked(self, sid: str, *, focus: bool = True) -> None:
        """Join `sid` into the explorer as the right pane, recording it as the
        dock **only** when join-pane succeeds. A failed join must not leave a
        phantom `_docked_sid` — that would lie to the refocus path (Enter on
        the "docked" row would select a pane that isn't there) and hide the
        failure. The session still runs as a background window, so surface the
        problem and leave it re-dockable on the next Enter. `focus=False` keeps
        focus in the explorer tree (cursor-follow sync)."""
        if _tmux.dock(sid, focus=focus) == 0:
            self._docked_sid = sid
        else:
            self.notify("Could not dock the session (tmux join-pane failed); "
                        "it's running in the background.", severity="warning")

    def _dock(self, sid: str, cwd: "str | None", label: "str | None",
              *, already_running: bool, focus: bool = True,
              worktree: "str | None" = None) -> None:
        """Make `sid` the docked right pane. If it is already docked, just
        refocus it (when `focus`); otherwise undock whatever is docked, (re)start
        the session as a background window when needed, and join it in. With
        `focus=False` the explorer tree keeps focus (cursor-follow sync).

        `worktree` (a leaf) re-isolates a relocated worktree-born session via
        `claude -w <leaf>` when starting it (see build_start_window)."""
        if self._docked_sid == sid:
            # Refocus claude (Enter on the already-docked row). The cursor-follow
            # sync never reaches here — it early-returns on sid == _docked_sid —
            # so the `focus=False` case of this branch is only a defensive guard.
            if focus:
                pane = _tmux.docked_pane(self._self_pane)
                if pane:
                    _tmux.select_pane(pane)        # refocus claude
            return
        self._undock_current()
        if not already_running:
            _tmux.start_window(sid, cwd, label, worktree)  # background window
        self._join_docked(sid, focus=focus)        # join into the explorer

    def _schedule_dock_sync(self) -> None:
        """Queue a cursor-follow dock sync, debounced: every cursor move resets
        the timer, so holding an arrow to scroll past several running sessions
        coalesces to where the cursor settles instead of re-parenting the live
        claude pane on every keypress."""
        if not self._tmux_enabled:
            return
        if self._sync_timer is not None:
            self._sync_timer.stop()
        self._sync_timer = self.set_timer(
            DOCK_SYNC_DEBOUNCE, self._sync_dock_to_cursor)

    def _sync_dock_to_cursor(self) -> None:
        """Keep the docked pane in step with the tree cursor: show the selected
        session when it's a running, dockable session of ours; otherwise close
        the pane. Never starts a stopped session (that's Enter) and never steals
        focus from the tree — so you can navigate and have the pane follow.

        A docked session is a pane (absent from `session_windows()`); a
        re-dockable running session is one of our background windows. Anything
        else — a stopped session, a session live in another terminal (we can't
        host a second claude on its transcript), or a folder/project node —
        closes the pane."""
        if not self._tmux_enabled:
            return
        sid = self._selected_sid()
        if sid and sid == self._docked_sid:
            return                                 # already shown; leave focus
        if sid and sid in _tmux.session_windows():
            self._dock(sid, None, None, already_running=True, focus=False)
        else:
            self._undock_current()

    def _relocated_worktree_leaf(self, data: dict) -> "str | None":
        """The origin worktree leaf iff `data` is a worktree-born session that
        Claude Code relocated to the shared root (worktree removed → transcript
        moved out of the worktree). Such a session must resume via
        `claude -w <leaf>` to re-isolate; a normal worktree session — its
        project_path is still under /.claude/worktrees/ — uses the existing
        recreate path instead. `worktree_leaf` is stamped by
        index.reconcile_relocated."""
        leaf = data.get("worktree_leaf")
        pp = data.get("project_path")
        if leaf and pp and worktree.MARKER not in pp:
            return leaf
        return None

    def action_resume(self) -> None:
        node = self._tree.cursor_node
        if not node or not node.data or "sid" not in node.data:
            self.bell()
            return
        data = node.data
        sid = data["sid"]
        # A transcript-less stub has no conversation to --resume (its first turn
        # never happened, e.g. `claude -w` failed at startup). The stub signal
        # is "no messages and no transcript file ON DISK": the hook records
        # transcript_path at SessionStart, but claude only creates the file on
        # the first message, so the index field alone can be a dangling path
        # (--resume on it would fail). A running stub (claude open, first
        # message not yet sent) is NOT restarted — it falls through to the
        # dock/live handling below; only a stopped stub starts fresh (reusing
        # the seeded id + name).
        if (not data.get("message_count")
                and not _transcript_on_disk(data.get("transcript_path"))):
            try:
                running = _tmux.session_windows() if self._tmux_enabled else []
            except OSError:
                running = []   # no/broken tmux → nothing of ours is running
            if not (sid == self._docked_sid or sid in running
                    or sid in self._live_states):
                self._start_stub_fresh(sid, data)
                return
        project_path = data.get("project_path")
        # Human label for the tmux status bar (the window name stays the sid).
        _, _display = split_path(data.get("name_cached"))
        label = _display or sid[:8]

        # No tmux → today's behaviour: exit and execvp claude (handled in run()).
        if not self._tmux_enabled:
            self._exit_to_resume(sid, project_path,
                                 self._relocated_worktree_leaf(data))
            return

        running = _tmux.session_windows()
        # Already docked, or a running background window → (re)dock it. _dock
        # refocuses if it is the current dock, else undocks-current and joins.
        if sid == self._docked_sid or sid in running:
            self._dock(sid, None, label, already_running=True)
            self._poll_live()
            return
        if sid in self._live_states:
            # Live in another terminal, not one of ours: never start a second
            # claude on the same transcript (spec §5).
            self.push_screen(ConfirmScreen(
                "This session is already running in another terminal.\n"
                "Showing its progress here; press space to peek. (y/esc)"))
            return
        # Stopped → start it as a background window and dock it beside the tree.
        # Relocated worktree-born session first: Claude Code moved its transcript
        # to the shared root when the worktree was removed, so a plain --resume
        # would run it IN the root and block the lease queue. Re-isolate it with
        # `claude -w <leaf>`, which rebuilds the worktree and resumes there.
        reloc_leaf = self._relocated_worktree_leaf(data)
        if reloc_leaf:
            cwd = project_path if (project_path and os.path.isdir(project_path)) \
                else os.path.expanduser("~")
            self.notify(f"Rebuilding worktree '{_esc(reloc_leaf)}' to keep this "
                        "session isolated from the shared root…")
            self._dock(sid, cwd, label, already_running=False, worktree=reloc_leaf)
            self._poll_live()
            return
        if _dead_worktree_repo(project_path):
            def after(ok: bool) -> None:
                if ok:
                    cwd = _resolve_resume_cwd(project_path) or os.path.expanduser("~")
                    # The worktree was just recreated on disk — repaint the
                    # indicator (green if it's now a real worktree) right away.
                    self._set_worktree_state(sid, _worktree_state(project_path))
                    self._dock(sid, cwd, label, already_running=False)
                    self._poll_live()
            self.push_screen(ConfirmScreen(
                "This session is from a deleted git worktree.\n"
                "Recreate the worktree and resume?\n"
                f"{project_path}"), after)
        else:
            cwd = _resolve_resume_cwd(project_path) or os.path.expanduser("~")
            self._dock(sid, cwd, label, already_running=False)
            self._poll_live()

    def _exit_to_resume(self, sid: str, project_path: "str | None",
                        worktree: "str | None" = None) -> None:
        def proceed() -> None:
            self._resume_target = sid
            self._resume_cwd = project_path
            self._resume_worktree = worktree
            self.exit()
        if _dead_worktree_repo(project_path):
            self.push_screen(ConfirmScreen(
                "This session is from a deleted git worktree.\n"
                "Recreate the worktree and resume?\n"
                f"{project_path}"), lambda ok: proceed() if ok else None)
        else:
            proceed()

    def _folder_node_target(self) -> "tuple[str, list[str]] | None":
        """If the cursor sits on a folder node (project + segments, no sid),
        return (project, segments). Project nodes (empty segments) and session
        leaves return None."""
        node = self._tree.cursor_node
        data = node.data if (node and node.data) else {}
        if "sid" in data:
            return None
        segments = data.get("segments") or []
        project = data.get("project")
        if project and segments:
            return (project, list(segments))
        return None

    def _folder_paths(self, project: str) -> "set[str]":
        """All folder paths in `project`: the store ∪ folders implied by indexed
        session names. Shared by session-move and folder-move candidate lists."""
        from . import folder_store as _fs
        paths = set(_fs.list_paths(_fs.default_path_for(self._index_path), project))
        data = _index.load(self._index_path)
        for s in data.get("sessions", {}).values():
            if session_root(s) != project:
                continue
            segs, _ = split_path(s.get("name_cached"))
            for i in range(1, len(segs) + 1):
                paths.add("/".join(segs[:i]))
        return paths

    def action_rename(self) -> None:
        node = self._tree.cursor_node
        data = node.data if (node and node.data) else {}

        # Folder node: rename its last segment in place, cascading to contents.
        if "sid" not in data:
            target = self._folder_node_target()
            if target is None:
                self.bell()
                return
            project, segments = target
            parent, leaf = segments[:-1], segments[-1]

            def after_folder(new_leaf: "str | None") -> None:
                typed = [seg for seg in (new_leaf or "").split("/") if seg.strip()]
                if not typed:
                    return
                new_segs = parent + typed
                if new_segs == segments:
                    return
                self._relabel_folder(project, segments, new_segs, verb="Rename")

            self.push_screen(RenameScreen(leaf, title="Rename folder"), after_folder)
            return

        sid = data["sid"]
        current = data.get("name_cached") or ""
        transcript = data.get("transcript_path")

        def after(new_name: str | None) -> None:
            if not new_name or new_name == current:
                return
            # Only append when the transcript file exists on disk — see the
            # dangling-transcript_path note in action_move.after.
            if _transcript_on_disk(transcript):
                from .rename import append_custom_title
                append_custom_title(transcript, session_id=sid, new_name=new_name)
            # Record the rename as authoritative: a live session re-emits its old
            # in-memory title every turn, so set_name shadows the prior title(s)
            # to stop the next re-emit reverting the name (see index.set_name).
            from . import index as _index
            _index.set_name(self._index_path, sid, new_name, transcript)
            # Follow the renamed row (a slash-rename can move it to another,
            # possibly collapsed, folder).
            self._pending_select_sid = sid
            self._populate()

        self.push_screen(RenameScreen(current), after)

    def _relabel_folder(self, project: str, old_segs: "list[str]",
                        new_segs: "list[str]", verb: str) -> None:
        """Cascade a folder rename/move: rewrite every session whose name lives
        under `old_segs` (appending a custom-title event to its JSONL), re-prefix
        the folder store subtree, and refresh the tree — all behind a single
        confirmation that names the affected session count."""
        from . import folder_store as _fs
        from .rename import append_custom_title
        from .tree_model import replace_folder_prefix

        old_path, new_path = "/".join(old_segs), "/".join(new_segs)
        data = _index.load(self._index_path)
        affected = []  # (sid, transcript_path, new_name)
        for sid, s in data.get("sessions", {}).items():
            if session_root(s) != project:
                continue
            new_name = replace_folder_prefix(s.get("name_cached"), old_segs, new_segs)
            if new_name is not None:
                affected.append((sid, s.get("transcript_path"), new_name))

        def do() -> None:
            for sid, transcript, new_name in affected:
                # Skip transcripts not on disk (dangling hook-recorded paths);
                # see the dangling-transcript_path note in action_move.after.
                if _transcript_on_disk(transcript):
                    append_custom_title(transcript, session_id=sid, new_name=new_name)
            # set_name per session so each shadows its own prior title(s); this
            # keeps a live session's re-emit from reverting the cascade rename.
            for sid, transcript, new_name in affected:
                _index.set_name(self._index_path, sid, new_name, transcript)
            # An empty folder lives only in the store; populated ones are implied
            # by their (now-rewritten) session names. rename_subtree handles both
            # by moving any store entries under the old path.
            _fs.rename_subtree(_fs.default_path_for(self._index_path),
                               project, old_path, new_path)
            self._pending_select_node = (project, tuple(new_segs))  # follow it
            self._populate()

        n = len(affected)
        plural = "session" if n == 1 else "sessions"
        msg = f"{verb} folder '{old_path}' → '{new_path}'?\nUpdates {n} {plural}."

        def after(ok: bool) -> None:
            if ok:
                do()

        self.push_screen(ConfirmScreen(msg), after)

    def action_move(self) -> None:
        from . import folder_store as _fs
        node = self._tree.cursor_node
        data = node.data if (node and node.data) else {}

        # Folder node: re-parent the whole subtree, keeping its leaf name.
        if "sid" not in data:
            target = self._folder_node_target()
            if target is None:
                self.bell(); return
            project, segments = target
            self._move_folder(project, segments)
            return

        sid = data["sid"]
        name = data.get("name_cached") or ""
        transcript = data.get("transcript_path")
        project = session_root(data)  # repo root = folder-store key for this repo
        if not project:
            self.bell(); return
        segments, display = split_path(name)
        current_folder = "/".join(segments)

        fs_path = _fs.default_path_for(self._index_path)
        paths = self._folder_paths(project)

        def after(target: "str | None") -> None:
            if target is None:
                return
            # Normalise the typed path: drop empty/whitespace segments from
            # `foo//bar`, `/foo/bar`, `foo/bar/`, etc., before persisting or
            # joining with the leaf name.
            if target:
                target = "/".join(seg for seg in target.split("/") if seg.strip())
            leaf = display or sid[:8]
            new_name = leaf if not target else f"{target}/{leaf}"
            # Append the rename event only when the transcript file actually
            # exists: the hook records transcript_path at SessionStart, but
            # claude creates the file (and its project dir) on the first
            # message — writing it ourselves would crash on the missing dir
            # and pre-empt claude's own file. Until then the rename lives in
            # the index alone (set_name shadows the replaced name, so claude's
            # later re-emit of its `-n` title can't revert it).
            if _transcript_on_disk(transcript):
                from .rename import append_custom_title
                append_custom_title(transcript, session_id=sid, new_name=new_name)
            if target:
                _fs.add(fs_path, project, target)
            # Authoritative rename (shadows the prior title so a live re-emit
            # can't revert the move — see index.set_name).
            _index.set_name(self._index_path, sid, new_name, transcript)
            # The cursor follows the moved session into its new folder (opening
            # it if collapsed). Left on its old line it would sit on another —
            # usually stopped — session: cursor-follow closes the docked pane
            # and the next Enter resumes that stranger.
            self._pending_select_sid = sid
            self._populate()

        self.push_screen(MoveScreen(project, sorted(paths), current_folder), after)

    def _move_folder(self, project: str, segments: "list[str]") -> None:
        """Re-parent folder `segments` (keeping its leaf) under a chosen path.
        Candidate parents exclude the folder itself and its descendants, so a
        folder can't be moved inside its own subtree."""
        leaf = segments[-1]
        old_path = "/".join(segments)
        current_parent = "/".join(segments[:-1])
        parents = sorted(
            p for p in self._folder_paths(project)
            if p != old_path and not p.startswith(old_path + "/")
        )

        def after(target: "str | None") -> None:
            if target is None:
                return
            parent_segs = [seg for seg in target.split("/") if seg.strip()]
            new_segs = parent_segs + [leaf]
            if new_segs == segments:  # same parent → no-op
                return
            # Guard against re-parenting into self/a descendant.
            if parent_segs[:len(segments)] == segments:
                self.notify(
                    f"Cannot move '{old_path}' into itself.", severity="warning",
                )
                return
            self._relabel_folder(project, segments, new_segs, verb="Move")

        self.push_screen(MoveScreen(project, parents, current_parent), after)

    def action_new_folder(self) -> None:
        from . import folder_store as _fs
        project, prefix = self._project_and_prefix_for_cursor()
        if not project:
            self.bell(); return

        def after(path: str) -> None:
            if not path:
                return
            # Normalize: collapse repeated/leading/trailing slashes; drop empty segs.
            segs = [seg.strip() for seg in path.split("/") if seg.strip()]
            if not segs:
                return
            _fs.add(_fs.default_path_for(self._index_path), project, "/".join(segs))
            self._populate()

        self.push_screen(NewFolderScreen(project, prefix), after)

    def action_resource_setup(self) -> None:
        """Toggle shared-root queueing for the selected project (leased-ground
        spec). No parameters to set, so this is a confirm, not a dialog: a
        current overlay resource → stop sharing; otherwise → enable (writing the
        overlay shape, which also migrates a legacy non-overlay resource in
        place, keeping its id)."""
        from . import project_id as _pid
        project, _ = self._project_and_prefix_for_cursor()
        if not project:
            self.bell(); return
        pid = _pid.project_id(project)
        if pid is None:
            self.notify("This project is not a git repository — shared resources "
                        "need a repo.", severity="warning")
            return
        cfg = self._queue_config_path()
        rid, existing = _existing_root_resource(cfg, pid)
        if rid and existing.get("acquire") == "command":
            self._confirm_unshare_root(cfg, pid, rid)
        else:
            self._confirm_share_root(cfg, pid, project, rid)

    def _confirm_share_root(self, cfg: str, pid: str, project: str,
                            rid: "str | None") -> None:
        from . import project_id as _pid
        # The shared root is the repo's MAIN working tree, never the selected
        # node (which can be a worktree shown as its own project).
        root_path = _pid.main_root(project) or project
        name = _basename(project)
        prompt = (f"Re-save shared root '{rid}' as the safe overlay shape?"
                  if rid else f"Enable shared-root queueing for {name}?")

        def after(ok: bool) -> None:
            if not ok:
                return
            from . import queue_config as _qc
            res = dict(SHARED_ROOT_DEFAULTS)
            res["path"] = root_path
            try:
                _qc.add_resource(cfg, project_id=pid, display_path=project,
                                 resource_id=rid or SHARED_ROOT_RESOURCE_ID,
                                 resource=res)
            except ValueError as e:
                self.notify(_esc(str(e)), severity="error")
                return
            self.notify(f"Sharing the installed root of {_esc(name)}.")
            self._render_queues()

        self.push_screen(ConfirmScreen(prompt, detail=_share_enable_detail()),
                         after)

    def _confirm_unshare_root(self, cfg: str, pid: str, rid: str) -> None:
        def after(ok: bool) -> None:
            if not ok:
                return
            from . import queue_config as _qc
            _qc.remove_resource(cfg, pid, rid)
            self.notify(f"Stopped sharing the installed root ('{_esc(rid)}').")
            self._render_queues()

        self.push_screen(
            ConfirmScreen(f"Stop sharing the installed root ('{_esc(rid)}')?",
                          detail="Queue config only — no files are touched."),
            after)

    def _project_root_is_shared(self, cwd: str) -> bool:
        """True if the project containing `cwd` has a `root-dir` shared resource
        configured — so a new session there should default to a worktree."""
        from . import project_id as _pid, queue_config as _qc
        pid = _pid.project_id(cwd)
        return bool(pid and any(
            r.get("kind") == "root-dir"
            for r in _qc.list_resources(self._queue_config_path(), pid).values()))

    def action_new_session(self) -> None:
        project, prefix = self._project_and_prefix_for_cursor()
        if not project:
            self.bell(); return
        sessions = _index.load(self._index_path).get("sessions", {})
        default_cwd = _derive_project_cwd(sessions, project) or os.path.expanduser("~")
        root_is_shared = self._project_root_is_shared(project)

        def after(result: "dict | None") -> None:
            if not result:
                return
            if root_is_shared and not result["worktree"]:
                def confirmed(ok: bool) -> None:
                    if ok:
                        self._finish_new_session(project, result)
                self.push_screen(
                    ConfirmScreen("This project's root is a shared sandbox; a "
                                  "plain root session can be clobbered by a lease. "
                                  "Create it anyway?"),
                    confirmed)
                return
            self._finish_new_session(project, result)

        self.push_screen(
            NewSessionScreen(project, prefix, default_cwd,
                             root_is_shared=root_is_shared),
            after)

    def _finish_new_session(self, project: str, result: dict) -> None:
        name = result["name"].strip()
        cwd = result["cwd"].strip() or os.path.expanduser("~")
        # worktree tri-state: None (off), "" (bare -w), or a name (-w name).
        worktree = (result["worktree_name"] or "") if result["worktree"] else None
        sid = _new_sid()

        # A blank name starts a *temporary* unnamed session: claude writes no
        # custom-title, so it stays unnamed (hidden by default) and --gc reaps
        # it on the retention schedule. Don't seed a name in that case.
        if name:
            # Seed the chosen name now: claude writes no transcript (and thus
            # no custom-title) until the first turn, so without this the
            # session shows under (unnamed) until then. claude -n persists the
            # identical title later, so there's no divergence.
            _index.seed_new_session(self._index_path, sid, name, cwd)

        # Remember the new sid so the cursor jumps to its row once it
        # appears in the tree (consumed by _populate; see select-on-create).
        self._pending_select_sid = sid

        # No tmux → exit and execvp claude (handled in run()).
        if not self._tmux_enabled:
            self._new_session_argv = _new_session_argv(sid, name, worktree)
            self._new_session_cwd = cwd
            self.exit()
            return

        _, display = split_path(name)
        label = display or sid[:8]
        self._do_new_session(sid, cwd, name, worktree, label)

    def _do_new_session(self, sid: str, cwd: str, name: str,
                        worktree: "str | None", label: "str | None") -> None:
        """Start a fresh claude session as a background window and dock it as
        the right pane, swapping out whatever was docked. A short-delay liveness
        check surfaces a startup failure (e.g. `claude -w` could not create its
        worktree) instead of letting it vanish into a closed window."""
        self._undock_current()
        err_path = _launch_err_path(sid)
        _tmux.start_new_session_window(sid, cwd, name, worktree, label,
                                       err_path=err_path)
        self._join_docked(sid)
        self._populate()           # show the newly-named session immediately
        self._poll_live()
        # Textual cancels pending timers on app exit, so quitting within the
        # delay window simply skips the check (the errfile is left in tmp).
        self.set_timer(LAUNCH_CHECK_DELAY,
                       lambda: self._check_launch(sid, err_path, name))

    def _check_launch(self, sid: str, err_path: str, name: str) -> None:
        """~1.5 s after a new-session launch, verify it actually stuck. If the
        window died at startup (claude exited — e.g. `claude -w` failed), read
        the captured stderr, surface it, log it, and stamp the stub so the row
        explains itself. Alive → just clean up the errfile."""
        docked = sid == self._docked_sid
        if docked and _tmux.docked_pane(self._self_pane) is None:
            # Phantom dock: join-pane succeeded but claude died inside the
            # delay window, closing the pane. Counting the stale _docked_sid
            # as alive would silence the failure (no toast, no log, errfile
            # deleted) — exactly the launch the user most needs explained.
            self._docked_sid = None
            docked = False
        alive = (sid in _tmux.session_windows()
                 or docked
                 or sid in self._live_states)
        if not alive:
            raw = ""
            try:
                with open(err_path, encoding="utf-8", errors="replace") as f:
                    raw = f.read()
            except OSError:
                pass
            msg = _summarize_launch_error(raw) or "Session failed to start."
            _log_line(f"launch failed sid={sid} name={name!r}: {raw!r}")
            self.notify(f"Couldn't start “{_esc(name or sid[:8])}”: {_esc(msg)}",
                        severity="warning", timeout=10)
            _index.set_launch_error(self._index_path, sid, msg)
            self._populate()
        try:
            os.remove(err_path)
        except OSError:
            pass

    def _start_stub_fresh(self, sid: str, data: dict) -> None:
        """Launch a transcript-less stub as a fresh session, reusing its sid and
        name. Worktree defaults exactly as `c` does for the project: a
        shared-resource root → `-w <slug>`, else no worktree."""
        name = data.get("name_cached") or ""
        cwd = data.get("project_path") or os.path.expanduser("~")
        root_is_shared = self._project_root_is_shared(cwd)
        slug = worktree_slug(name)
        worktree = slug if (root_is_shared and slug) else None
        _, display = split_path(name)
        label = display or sid[:8]
        self._pending_select_sid = sid
        if not self._tmux_enabled:
            self._new_session_argv = _new_session_argv(sid, name, worktree)
            self._new_session_cwd = cwd
            self.exit()
            return
        self._do_new_session(sid, cwd, name, worktree, label)

    def _project_and_prefix_for_cursor(self) -> "tuple[str | None, str]":
        """Return (project, prefix), where `project` is the repo root (the
        folder-store key). prefix ends in '/' when the cursor sits on a folder
        so child creation is one segment away from done.

        Reads structured `data` attached to project and folder nodes by
        `_populate` — we used to reverse-parse rendered labels, which coupled
        this function to the rendering convention.
        """
        node = self._tree.cursor_node
        if node is None or node is self._tree.root:
            return (None, "")
        # Treat a session leaf as its containing folder/project node.
        if node.data and "sid" in node.data:
            node = node.parent
            if node is None or node is self._tree.root:
                return (None, "")
        data = node.data if node is not None else None
        if not data or "project" not in data:
            return (None, "")
        project = data["project"]
        segments = data.get("segments") or []
        prefix = "/".join(segments) + "/" if segments else ""
        return (project, prefix)

    def action_delete(self) -> None:
        node = self._tree.cursor_node
        data = node.data if (node and node.data) else {}

        # Session leaf: delete the session + its JSONL (with confirmation).
        if "sid" in data:
            sid = data["sid"]
            name = data.get("name_cached") or sid[:8]

            def after(ok: bool) -> None:
                if not ok:
                    return
                from .delete import delete_session
                delete_session(self._index_path, sid)
                self._populate()

            self.push_screen(
                ConfirmScreen(f"Delete '{_esc(name)}'? This removes the JSONL too."), after
            )
            return

        # Folder node (has segments, no sid): delete it only if empty.
        segments = data.get("segments") or []
        project = data.get("project")
        if project and segments:
            self._delete_folder(project, segments)
            return

        # Project node or non-selectable row.
        self.bell()

    def _delete_folder(self, project: str, segments: list) -> None:
        from . import folder_store as _fs
        folder_path = "/".join(segments)
        if _folder_has_sessions(_index.load(self._index_path), project, segments):
            self.notify(
                f"Cannot delete '{folder_path}': folder is not empty.",
                severity="warning",
            )
            return

        def after(ok: bool) -> None:
            if not ok:
                return
            _fs.remove_subtree(_fs.default_path_for(self._index_path), project, folder_path)
            self._populate()

        self.push_screen(
            ConfirmScreen(f"Delete empty folder '{_esc(folder_path)}'?"), after)

    def action_remove_worktree(self) -> None:
        """Reclaim the selected session's worktree directory (keeps branch +
        transcript; resume rebuilds it). Refuses live sessions; git refuses dirty
        ones."""
        node = self._tree.cursor_node
        data = node.data if (node and node.data) else {}
        sid = data.get("sid")
        path = data.get("project_path") or ""
        if not sid or worktree.MARKER not in path:
            self.bell()
            return
        # _running_sids() already unions in the docked pane when tmux is on; the
        # explicit _docked_sid check is belt-and-suspenders for the tmux-off path.
        running = set(self._running_sids()) if self._tmux_enabled else set()
        if sid in self._live_states or sid in running or sid == self._docked_sid:
            self.notify("Stop the session before removing its worktree.",
                        severity="warning")
            return
        if not os.path.isdir(path):
            self.notify("Worktree directory is already gone.", severity="warning")
            return
        size = self._wt_size_cache.get(sid) or worktree.size(path)
        self.push_screen(ConfirmScreen(
            f"Remove this worktree to free {size}?\n{path}\n"
            f"(The branch and transcript are kept; resume rebuilds it.)"),
            lambda ok: self._apply_worktree_removal(sid, path, size) if ok else None)

    def action_update_summary(self) -> None:
        """(Re)generate the selected session's summary now. Works on live sessions
        too (the transcript is read tolerant of mid-write partial lines); a live
        summary is a snapshot of the conversation so far, marked provisional so it
        is regenerated when the session exits. Repeatable — press again for a fresh
        one. Bypasses the auto message threshold since it's an explicit action."""
        node = self._tree.cursor_node
        data = node.data if (node and node.data) else {}
        sid = data.get("sid")
        if not sid:
            self.bell()
            return
        if sid in self._summarizing:
            self.notify("Already summarising this session…")
            return
        tp = data.get("transcript_path")
        if not tp or not os.path.exists(tp):
            self.notify("No transcript on disk to summarise yet.", severity="warning")
            return
        running = set(self._running_sids()) if self._tmux_enabled else set()
        live = sid in self._live_states or sid in running or sid == self._docked_sid
        self.notify("Summarising the conversation so far…" if live else "Summarising…")
        # Open the preview so the persistent "Summarising…" state (and the result)
        # is visible — otherwise the only signal is the auto-dismissing toast.
        self._preview.display = True
        self._start_summarize(sid, tp, data.get("message_count") or 0, provisional=live)

    def action_notes(self) -> None:
        node = self._tree.cursor_node
        if not node or not node.data or "sid" not in node.data:
            self.bell()
            return
        sid = node.data["sid"]
        current = node.data.get("notes") or ""

        def after(new_notes: str | None) -> None:
            if new_notes is None:
                return
            from .notes import set_notes
            set_notes(self._index_path, sid, new_notes)
            self._populate()

        self.push_screen(NotesScreen(current), after)

    def action_preview(self) -> None:
        self._preview.display = not self._preview.display
        self._refresh_preview()

    def action_close_preview(self) -> None:
        # Esc hides the preview when it's open; otherwise it does nothing.
        # (Quit moved to `q` only — Esc no longer kills the explorer.)
        if self._preview.display:
            self._preview.display = False

    def action_help(self) -> None:
        self.push_screen(HelpScreen())

    def _gating_rows(self) -> list:
        """The rows that justify showing the pane AND are rendered in it (spec
        §9): every *active* queue across all projects, plus all resources of the
        currently-selected project (so its idle ones are visible). An idle,
        unrelated resource is in neither set, so it never opens the pane and is
        never rendered."""
        from . import project_id as _pid, queue_view as _qv
        try:
            rows = _qv.snapshot(self._queue_config_path(), self._queues_root(),
                                self._live_path(), index_path=self._index_path)
        except Exception:
            rows = []
        sel_proj, _ = self._project_and_prefix_for_cursor()
        sel_pid = _pid.project_id(sel_proj) if sel_proj else None
        return [r for r in rows
                if r["active"] or (sel_pid is not None and r["project_id"] == sel_pid)]

    def action_toggle_queues(self) -> None:
        from . import ui_state as _ui
        self._queue_visible = not self._queue_visible
        _ui.set_queue_pane_visible(self._ui_path(), self._queue_visible)
        # Force the one-line hint ONLY when turning the pane on with nothing to
        # show — so the keypress isn't a silent no-op on an unconfigured project.
        # Never force when there is real content (else the pane stays stuck open
        # as a "hint" if that content later disappears this session).
        self._queue_hint_forced = self._queue_visible and not self._gating_rows()
        self._render_queues()

    def _render_queues(self) -> None:
        """Content-gated render (spec §9). The gating set and the rendered set are
        the SAME filtered rows, so the pane never shows an unrelated idle resource
        — when that set is empty it shows the activation hint (or nothing, if the
        hint wasn't forced this session)."""
        gating = self._gating_rows()
        show = self._queue_visible and (bool(gating) or self._queue_hint_forced)
        self._queues.display = show
        if not show:
            return
        if not gating:
            self._queues.update(
                "[b]Queues[/] [dim]— experimental[/]  ·  this project is not "
                "using shared resources\n"
                "[dim]Select a project and press [b]s[/] to set up · "
                "guide: docs/queue-guide.md[/]")
            return
        self._queues.update(_render_queue_rows(gating))

    def _running_sids(self) -> list:
        """All sessions running in our server: background windows plus the
        currently-docked session. The docked session is a *pane* in the
        explorer window, not a window of its own, so `session_windows()` misses
        it — callers that reason about "what's running" (the quit-guard, the
        liveness-accessibility flag) must union it back in. Snapshots are the
        deliberate exception: a docked pane can't be captured by window name,
        so the live preview keeps using `session_windows()` and falls through
        to the transcript tail (the docked session is already visible live)."""
        sids = _tmux.session_windows()
        if self._docked_sid and self._docked_sid not in sids:
            sids.append(self._docked_sid)
        return sids

    def action_quit(self) -> None:
        if not self._tmux_enabled:
            self.exit()
            return
        running = self._running_sids()
        if not running:
            _tmux.set_status_left("")
            self.exit()
            return

        def after(choice) -> None:
            if choice == "shutdown":
                _tmux.set_status_left("")
                _tmux.kill_server()
                self.exit()
            elif choice == "background":
                # Persist-by-default: detaching leaves the server running; the
                # next /open reattaches. (Equivalent to an abrupt close now.)
                _tmux.set_status_left("")
                _tmux.detach_client()
            # None → cancel: stay in the explorer.
        self.push_screen(QuitScreen(running), after)

    def action_cycle_view(self) -> None:
        self._view_mode = (self._view_mode + 1) % 3
        self._populate()

    @staticmethod
    def _node_key(project: str, segments: "list[str]") -> str:
        # `project` is the repo root. \x00 cannot appear in a path or folder
        # segment, so it is a safe separator for "<root>\x00<seg/seg>" keys.
        return project if not segments else \
            project + "\x00" + "/".join(segments)

    def _should_expand(self, key: str) -> bool:
        """A node renders expanded unless we're collapsed and it isn't one of
        the keys the user drilled into."""
        return not self._collapse_mode or key in self._expanded

    def action_toggle_collapse(self) -> None:
        self._collapse_mode = not self._collapse_mode
        if self._collapse_mode:
            self._expanded.clear()  # collapse everything to project roots
        self._populate()

    def _usage_marker(self) -> str:
        return os.path.join(self._claude_dir(), ".session-explorer.usage-bar")

    def _usage_enabled(self) -> bool:
        return os.path.exists(self._usage_marker())

    def action_toggle_usage(self) -> None:
        if not self._tmux_enabled:
            return
        if self._usage_enabled():
            try:
                os.remove(self._usage_marker())
            except OSError:
                pass
            self._stop_usage()
            self.notify("Usage bar off")
        else:
            with open(self._usage_marker(), "a"):
                pass
            self._start_usage()
            self.notify("Usage bar on — checking…")

    def _start_usage(self) -> None:
        # Enabling fires one probe immediately so the bar appears within seconds;
        # toggling g off then on is therefore the manual "check now" path.
        self._refresh_usage()
        if self._usage_timer is None:
            self._usage_timer = self.set_interval(
                USAGE_POLL_INTERVAL, self._refresh_usage)

    def _stop_usage(self) -> None:
        if self._usage_timer is not None:
            self._usage_timer.stop()
            self._usage_timer = None

    def action_settings(self) -> None:
        self.push_screen(SettingsScreen())

    def _tmux_installed(self) -> bool:
        from . import tmux as _tmux
        try:
            return bool(_tmux.available()) or self._tmux_enabled
        except Exception:
            return self._tmux_enabled

    def _settings_rows(self) -> "list[tuple[str, str]]":
        """(row_id, label) for the Settings screen, reflecting current state.
        The usage row only appears in the tmux-hosted layout (that's the only
        place the bar exists); tmux is status/set-up only, never a disable."""
        from . import summary as _summary
        from . import retention
        from . import ui_state as _ui
        cd = self._claude_dir()

        def box(on):
            return "[x]" if on else "[ ]"

        ret_on = retention.is_enabled(cd)
        days = _ui.get_retention_days(self._ui_path())
        rows = [
            ("auto_summary", f"{box(_summary.auto_enabled(cd))} Auto-summarise sessions on exit"),
            ("retention", f"{box(ret_on)} Auto-delete unnamed sessions"),
            ("retention_days",
             f"      after {days} days" + ("" if ret_on else "  (enable above first)")),
        ]
        if self._tmux_enabled:
            rows.append(("usage", f"{box(self._usage_enabled())} Usage bar"))
        rows.append(("queues", f"{box(self._queue_visible)} Queues pane"))
        sel = self._open_projects()
        if isinstance(sel, list):
            known = {p["root"] for p in self._project_catalog()}
            proj = f"{len(set(sel) & known)} of {len(known)} open"
        else:
            proj = "all"
        rows.append(("projects", f"    Projects: {proj}  — Enter to choose"))
        if self._tmux_installed():
            rows.append(("tmux", "    tmux hosting: on"))
        else:
            rows.append(("tmux", "    tmux hosting: not set up  — Enter to set up"))
        return rows

    def _settings_activate(self, row_id: str) -> None:
        from . import summary as _summary
        from . import retention
        from . import ui_state as _ui
        cd = self._claude_dir()
        if row_id == "auto_summary":
            _summary.set_auto(cd, not _summary.auto_enabled(cd))
        elif row_id == "retention":
            if retention.is_enabled(cd):
                retention.disable(cd)
            else:
                retention.enable(cd)
        elif row_id == "retention_days":
            def after(val: str) -> None:
                try:
                    n = int((val or "").strip())
                except (ValueError, AttributeError):
                    return
                if n > 0:
                    _ui.set_retention_days(self._ui_path(), n)
            self.push_screen(
                RenameScreen(str(_ui.get_retention_days(self._ui_path())),
                             title="Auto-delete after how many days?"), after)
        elif row_id == "usage":
            self.action_toggle_usage()
        elif row_id == "queues":
            self.action_toggle_queues()
        elif row_id == "projects":
            self._open_project_picker()
        elif row_id == "tmux":
            if not self._tmux_installed():
                marker = self._tmux_decline_marker()
                if os.path.exists(marker):
                    os.unlink(marker)
                self._maybe_offer_tmux()
        _tmux.set_status_left("")

    @work(thread=True, exclusive=True, group="usage")
    def _refresh_usage(self) -> None:
        """Off-thread: scrape /usage (spawns a hidden claude, ~seconds), then push
        the rendered bar on the UI thread. `exclusive` so a slow scrape can't
        stack across the 5-min interval."""
        self._usage_tick()

    def _usage_tick(self) -> None:
        """Guarded body of the usage worker — same contract as _live_meta_tick:
        a failed scrape/apply logs and skips the tick (the bar keeps its last
        value), never exits the app via the worker's exit_on_error default."""
        try:
            info = _usage.scrape_usage(self._claude_dir())
            self.call_from_thread(self._apply_usage, info)
        except Exception:
            import traceback
            _log_line("usage refresh failed (tick skipped):\n"
                      + traceback.format_exc())

    def _apply_usage(self, info) -> None:
        if info is not None:
            _tmux.set_status_left(_usage.render_bar(info))
        # On a miss we leave the previous bar in place (transient blip) rather
        # than blanking it; an explicit `g` off clears it.

    def _poll_live(self) -> None:
        """Refresh live-session state from the registry (called on a timer).

        Liveness changes update glyphs (or repopulate on a visibility change);
        then, regardless, live sessions' metadata is refreshed off-thread so
        first_prompt / msgs / tokens fill in and tick as the agent works.
        """
        from . import live as _live
        prev_live = set(self._live_states)
        try:
            new_states = _live.poll(self._live_path())
        except Exception:
            return  # never let the indicator break the UI
        # Which live sessions are *our* tmux windows (accessible) vs elsewhere.
        new_ours: set = set()
        if self._tmux_enabled:
            try:
                # Include the docked session: it's a pane, not a window, but it
                # is one of *ours* (you can F9 into it), so the glyph must show
                # accessible (●), not peek-only (○).
                new_ours = set(self._running_sids())
            except Exception:
                new_ours = self._our_windows  # keep last good on a tmux hiccup
        states_changed = new_states != self._live_states
        ours_changed = new_ours != self._our_windows
        if states_changed or ours_changed:
            old = self._live_states
            self._live_states = new_states
            self._our_windows = new_ours
            if states_changed and self._visibility_changed(old, new_states):
                # A pending select (just-created session not yet visible) wins
                # over preserving the old cursor, so the jump isn't clobbered
                # when the new row first surfaces on this very poll.
                sid = self._pending_select_sid or self._selected_sid()
                self._populate()
                self._restore_cursor_to_sid(sid)
            else:
                self._relabel_live_rows()
            if self._compact:
                self.title = _compact_title(self._live_states)
        ended = prev_live - set(new_states)
        if ended:
            self._maybe_offer_worktree_cleanup(ended)
            self._maybe_summarize(ended)
        # Always refresh live metadata (stats change even when liveness doesn't).
        if self._live_states:
            self._refresh_live_metadata()
        # Keep the Queues pane current on the same cadence (cheap when hidden).
        if self._queue_visible:
            self._render_queues()

    def _ours_flag(self, sid: str) -> "bool | None":
        """For _glyph: None when not tmux-hosted (no accessibility distinction),
        else True if `sid` is one of our tmux windows, False if live elsewhere."""
        if not self._tmux_enabled:
            return None
        return sid in self._our_windows

    def _selected_sid(self) -> "str | None":
        """The sid of the currently-selected row, or None if on a non-session node."""
        node = self._tree.cursor_node
        data = node.data if node and node.data else {}
        return data.get("sid")

    def _restore_cursor_to_sid(self, sid: "str | None") -> None:
        """Move the tree cursor back to a session's row after a rebuild.

        Safe no-op when sid is None (cursor was on a project/folder node) or
        the session no longer has a row (it was hidden/deleted)."""
        if not sid:
            return
        node = self._row_nodes.get(sid)
        if node is None:
            return
        self._move_cursor_to(node[0])

    def _visibility_changed(self, old: dict, new: dict) -> bool:
        """True if a live-set change alters which rows are visible.

        Mode 1 (active only) is purely liveness-driven, so any flip matters.
        Mode 2 (all) always shows every session, so liveness never changes
        membership. Mode 0 only conditionally shows *unnamed* live sessions, so
        only an unnamed flip matters (a named session is always present)."""
        if self._compact:
            return set(old) != set(new)   # compact lists live sessions only
        if self._view_mode == 2:
            return False
        if self._view_mode == 1:
            return set(old) != set(new)
        data = _index.load(self._index_path)
        sessions = data.get("sessions", {})
        flipped = set(old) ^ set(new)  # sids that entered or left the live set
        for sid in flipped:
            s = sessions.get(sid)
            if s is not None and not s.get("name_cached"):
                return True  # an unnamed session entered/left -> membership change
        return False

    def _relabel_live_rows(self) -> None:
        """Rewrite glyphs for all rows currently tracked, without rebuilding."""
        for sid, (leaf, depth) in self._row_nodes.items():
            data = leaf.data or {}
            glyph = _glyph(self._live_states.get(sid), self._spinner_frame,
                           self._ours_flag(sid))
            leaf.set_label(self._leaf_label(sid, data, depth, glyph, data.get("worktree_state")))

    def _set_worktree_state(self, sid: str, state: "str | None") -> None:
        """Update one row's cached worktree state and repaint its glyph in place.

        Lets resuming a dead worktree (which recreates it on disk) flip the
        indicator red→green immediately, instead of staying stale until the next
        full rescan. The cached state survives subsequent live-metadata refreshes
        (they re-inject it), so the green sticks."""
        node = self._row_nodes.get(sid)
        if not node or not node[0].data:
            return
        leaf, depth = node
        leaf.data["worktree_state"] = state
        glyph = _glyph(self._live_states.get(sid), self._spinner_frame,
                       self._ours_flag(sid))
        leaf.set_label(self._leaf_label(sid, leaf.data, depth, glyph, state))

    def _apply_worktree_removal(self, sid: str, path: str, size: str) -> None:
        """Remove the worktree directory and reflect the outcome in the UI.
        Shared by the manual 'w' action and the on-exit cleanup prompt."""
        result = worktree.remove(path)
        if result == "removed":
            self._set_worktree_state(sid, "dead")
            self._wt_size_cache.pop(sid, None)  # was X bytes; drop so the
            # preview stops showing a stale reclaim figure.
            self.notify(f"Worktree removed — {size} reclaimed.")
        elif result == "dirty":
            self.notify("Worktree has uncommitted changes — kept.",
                        severity="warning")
        else:
            self.notify("Could not remove the worktree (see "
                        "~/.claude/session-explorer.log).", severity="warning")

    def _maybe_offer_worktree_cleanup(self, ended: "set[str]") -> None:
        """When the docked session just stopped and its worktree is clean, offer
        to reclaim the directory — once per sid (tracked in _offered_cleanup).
        Dirty or non-worktree sessions are silently left alone. Cancel is
        permanent for this session; the user can always retry later with 'w'."""
        sid = self._docked_sid
        if sid is None or sid not in ended or sid in self._offered_cleanup:
            return
        node = self._row_nodes.get(sid)
        data = node[0].data or {} if node else {}
        path = data.get("project_path")
        if not path or worktree.MARKER not in path or not worktree.removable(path):
            return
        self._offered_cleanup.add(sid)
        name = data.get("name_cached") or sid[:8]
        size = self._wt_size_cache.get(sid) or worktree.size(path)

        def after(ok: bool) -> None:
            if ok:
                self._apply_worktree_removal(sid, path, size)

        self.push_screen(ConfirmScreen(
            f"Session '{name}' ended. Remove its worktree to free {size}?\n"
            f"{path}\n(The branch and transcript are kept; resume rebuilds it.)"),
            after)

    def _maybe_summarize(self, ended: "set[str]") -> None:
        """On exit, (re)summarise each just-stopped session that either:
        • has a *provisional* summary (one made with `u` while it was live — that
          was only a snapshot, so refresh it to a final one now, regardless of the
          auto-summaries toggle or length threshold); or
        • is the docked session and auto-summaries-on-exit is enabled (named +
          long enough)."""
        from . import summary as _summary
        auto = _summary.auto_enabled(self._claude_dir())
        spath = _summary.default_path_for(self._index_path)
        for sid in ended:
            if sid in self._summarizing:
                continue
            provisional = bool((_summary.get(spath, sid) or {}).get("provisional"))
            if not (provisional or (auto and sid == self._docked_sid)):
                continue
            try:
                entry = _index.load(self._index_path).get("sessions", {}).get(sid) or {}
            except Exception:
                continue
            if not entry.get("name_cached"):
                continue
            # Length threshold gates only the pure-auto path; a provisional summary
            # was explicitly requested, so refresh it whatever the length.
            if not provisional and int(entry.get("message_count") or 0) < SUMMARY_MIN_MSGS:
                continue
            tp = entry.get("transcript_path")
            if not tp or not os.path.exists(tp):
                continue
            # Final (not provisional) — the session has ended.
            self._start_summarize(sid, tp, entry.get("message_count") or 0)

    def _start_summarize(self, sid: str, transcript_path: str, msg_count: int,
                         provisional: bool = False) -> None:
        """Mark the session in-progress (so the Summary field shows a persistent
        'Summarising…' — the transient toast auto-dismisses before the several-
        second `claude -p` call returns) and dispatch the worker. `provisional`
        marks a summary made while the session was live (regenerated on exit)."""
        self._summarizing.add(sid)
        self._refresh_preview()
        self._summarize_worker(sid, transcript_path, msg_count, provisional)

    @work(thread=True, group="summarize")
    def _summarize_worker(self, sid: str, transcript_path: str, msg_count: int,
                          provisional: bool = False) -> None:
        self._summarize_tick(sid, transcript_path, msg_count, provisional)

    def _summarize_tick(self, sid: str, transcript_path: str, msg_count: int,
                        provisional: bool = False) -> None:
        """Guarded worker body: build digest -> claude -p -> store -> refresh.
        @work defaults to exit_on_error=True, so a failure here must log + skip,
        never take the app down (see the live-meta worker rule in CLAUDE.md)."""
        from . import summary as _summary
        from . import summarize as _summarize
        ok = False
        try:
            digest = _summary.build_digest(transcript_path)
            if digest.strip():
                text = _summarize.run(digest)
                from datetime import datetime, timezone
                _summary.set(_summary.default_path_for(self._index_path), sid, {
                    "text": text,
                    "generated_at": datetime.now(timezone.utc).isoformat(),
                    "msg_count": int(msg_count),
                    "model": _summarize.SUMMARY_MODEL,
                    "provisional": bool(provisional),
                })
                ok = True
        except Exception:
            import traceback
            _log_line("summary generation failed (skipped):\n" + traceback.format_exc())
        finally:
            self.call_from_thread(self._finish_summarizing, sid, ok)

    def _finish_summarizing(self, sid: str, ok: bool) -> None:
        """Clear the in-progress flag and repaint. On failure, tell the user
        (else the field would silently snap back to '(no summary…)' and read as
        a no-op)."""
        self._summarizing.discard(sid)
        if not ok:
            self.notify("Couldn't summarise this session "
                        "(see ~/.claude/session-explorer.log).", severity="warning")
        self._refresh_preview()

    def _do_live_metadata_refresh(self) -> None:
        """Re-index each live session from its transcript so first_prompt / msgs /
        tokens populate and tick as the agent works. Plain (no threading) so it's
        unit-testable; the worker wraps it. Only touches live sessions; swallows
        per-session errors (a transcript mid-write must never break the UI)."""
        from . import live as _live
        try:
            live = _live.load(self._live_path()).get("sessions", {})
            indexed = _index.load(self._index_path).get("sessions", {})
        except Exception:
            return
        for sid in list(self._live_states):
            entry = live.get(sid, {})
            ie = indexed.get(sid, {})
            tp = entry.get("transcript_path") or ie.get("transcript_path")
            cwd = entry.get("cwd") or ie.get("project_path")
            if not tp or not cwd:
                continue  # can't refresh without transcript+cwd; F5 remains the catch-all
            try:
                # skip_git: the branch is static for a live session — avoid forking git every 2s.
                _index.record_session(self._index_path, sid, tp, cwd, skip_git=True)
            except Exception:
                continue

    @work(thread=True, exclusive=True, group="live-meta")
    def _refresh_live_metadata(self) -> None:
        """Off-thread wrapper: refresh live metadata on disk, then update rows on
        the UI thread. `exclusive` so a slow refresh can't stack across polls."""
        self._live_meta_tick()

    def _live_meta_tick(self) -> None:
        """Guarded body of the live-meta worker. @work defaults to
        exit_on_error=True, so an exception escaping the worker (including one
        raised on the UI thread and re-raised here by call_from_thread) exits
        the whole app. A periodic refresh failing must log and skip the tick —
        the next poll retries — never take the explorer down."""
        try:
            self._do_live_metadata_refresh()
            self.call_from_thread(self._apply_live_metadata)
        except Exception:
            import traceback
            _log_line("live-meta refresh failed (tick skipped):\n"
                      + traceback.format_exc())

    def _apply_live_metadata(self) -> None:
        """Reload the index and refresh only the live rows in place (update each
        live leaf's stored `data` + relabel). No full repopulate, so cursor /
        scroll / expansion are preserved."""
        try:
            data = _index.load(self._index_path).get("sessions", {})
        except Exception:
            return
        for sid, (leaf, _depth) in self._row_nodes.items():
            if sid in self._live_states and sid in data:
                leaf.data = {"sid": sid, **data[sid],
                             "worktree_state": (leaf.data or {}).get("worktree_state")}
        self._relabel_live_rows()
        self._refresh_preview()

    def _reconcile_relocated(self) -> None:
        """UI-thread interval callback: snapshot the live sids (owned by this
        thread), then heal relocated transcripts off-thread. Live sessions are
        skipped so a mid-write transcript isn't re-recorded."""
        self._reconcile_relocated_worker(set(self._live_states))

    @work(thread=True, exclusive=True, group="reconcile")
    def _reconcile_relocated_worker(self, live_ids: set) -> None:
        """Off-thread wrapper. `exclusive` so a slow disk walk can't stack."""
        self._reconcile_relocated_tick(live_ids)

    def _reconcile_relocated_tick(self, live_ids: set) -> None:
        """Guarded body: re-point rows whose transcript Claude Code moved (see
        index.reconcile_relocated), then repopulate if anything was healed. Same
        rule as _live_meta_tick — @work exits the app on an escaping exception,
        so a failed heal must log and skip, never take the explorer down."""
        try:
            healed = _index.reconcile_relocated(
                self._index_path, projects_root=self._projects_root,
                live_ids=live_ids)
            if healed:
                _log_line("reconcile: re-linked %d relocated session(s)" % healed)
                self.call_from_thread(self._repopulate_preserving_cursor)
        except Exception:
            import traceback
            _log_line("reconcile relocated failed (tick skipped):\n"
                      + traceback.format_exc())

    # -- folder expiry rules (spec "Folder expiry rules (`t`)") ------------
    def _expiry_live_ids(self) -> set:
        return set(self._live_states) | set(getattr(self, "_our_windows", set()) or set())

    def _expiry_pass(self) -> None:
        """UI-thread trigger: snapshot live sids, apply rules off-thread."""
        self._expiry_worker(self._expiry_live_ids())

    @work(thread=True, exclusive=True, group="expiry")
    def _expiry_worker(self, live_ids: set) -> None:
        self._expiry_tick(live_ids)

    def _expiry_tick(self, live_ids: set) -> None:
        """Guarded body (worker rule: an escaping exception exits the app)."""
        try:
            from . import gc as _gc
            result = _gc.collect_expired(self._index_path, live_ids=live_ids)
            self.call_from_thread(self._apply_expiry_result, result)
        except Exception:
            import traceback
            _log_line("expiry pass failed (tick skipped):\n" + traceback.format_exc())

    def _apply_expiry_result(self, result: dict) -> None:
        skips = {sid: "worktree has uncommitted changes"
                 for sid in result.get("skipped_dirty", [])}
        removed = result.get("removed", [])
        changed = skips != self._expiry_skips
        self._expiry_skips = skips
        if removed:
            from collections import Counter
            groups = Counter(f"{(it['source'] + '/') if it['source'] else 'project'} {it['days']}d"
                             for it in removed)
            detail = ", ".join(f"{k}" for k in groups)
            msg = f"Deleted {len(removed)} expired session(s) ({detail})"
            _log_line("expiry: " + msg + ": " + ", ".join(
                str(it.get("name")) for it in removed))
            self.notify(_esc(msg))
        if removed or changed:
            self._repopulate_preserving_cursor()

    def action_expiry_rule(self) -> None:
        from . import folder_store as _fs
        project, prefix = self._project_and_prefix_for_cursor()
        if project is None:
            self.bell()
            return
        segments = [p for p in prefix.rstrip("/").split("/") if p]
        if segments and segments[0] == "(unnamed)":
            self.notify("Unnamed sessions have no folder — name one to file it.",
                        severity="warning")
            return
        folder = "/".join(segments)
        rules = _expiry.project_rules(_fs.load(_fs.default_path_for(self._index_path)), project)
        own = rules.get(folder)
        inherited, src = (_expiry.resolve(rules, segments[:-1]) if segments
                          else (None, None))
        label = self._project_label_for(project)
        where = f"{folder}/" if folder else label
        if own:
            effective = f"{_expiry.rule_label(own)} (set here)"
        elif inherited:
            effective = (f"{_expiry.rule_label(inherited)} "
                         f"(inherited from {_expiry.source_label(src, label)})")
        else:
            effective = "keep forever (no rule)"

        def after(choice) -> None:
            if choice is None:
                return
            if choice == "inherit":
                self._save_expiry_rule(project, folder, None)
            elif choice == "keep":
                self._save_expiry_rule(project, folder, {"keep": True})
            elif choice == "days":
                cur = (own or {}).get("expire_days") or (inherited or {}).get("expire_days") or 14

                def got(val: str) -> None:
                    try:
                        n = int((val or "").strip())
                    except ValueError:
                        n = 0
                    if n < 1:
                        if (val or "").strip():
                            self.notify("Enter a whole number of days (1 or more).",
                                        severity="warning")
                        return
                    self._save_expiry_rule(project, folder, {"expire_days": n})
                self.push_screen(RenameScreen(str(cur),
                                 title=f"Delete sessions in {_esc(where)} idle for how many days?"), got)

        self.push_screen(ExpiryRuleScreen(where, effective, own), after)

    def _project_label_for(self, project: str) -> str:
        for node in self._tree.root.children:
            d = node.data or {}
            if d.get("project") == project and not d.get("segments"):
                return str(node.label).split(" (")[0]
        return os.path.basename(project.rstrip("/")) or project

    def _save_expiry_rule(self, project: str, folder: str, rule) -> None:
        """Save a rule — after a confirm when it would delete sessions right now."""
        import copy
        from datetime import datetime as _dt, timezone as _tz
        from . import folder_store as _fs
        store = _fs.default_path_for(self._index_path)
        hyp = copy.deepcopy(_fs.load(store))
        prules = hyp.setdefault("rules", {}).setdefault(project, {})
        if rule is None:
            prules.pop(folder, None)
        else:
            prules[folder] = dict(rule)
        live = self._expiry_live_ids()
        now = _dt.now(_tz.utc)
        idx_data = _index.load(self._index_path)
        # Only what THIS change newly expires — sessions already expired under
        # the current rules are the regular pass's business, not this rule's.
        already = {sid for sid, _e, _st in _expiry.expired_sessions(
            idx_data, _fs.load(store), now, project)}
        doomed = [(sid, e) for sid, e, _st in _expiry.expired_sessions(
                      idx_data, hyp, now, project)
                  if sid not in live and sid not in already]

        def commit(ok: bool = True) -> None:
            if not ok:
                return
            _fs.set_rule(store, project, folder, rule)
            self._repopulate_preserving_cursor()
            self.notify(_esc(f"Expiry rule saved: {folder + '/' if folder else 'project'} → "
                             f"{_expiry.rule_label(rule) if rule else 'inherit'}"))
            if doomed:
                self._expiry_pass()

        if not doomed:
            commit()
            return
        names = [e.get("name_cached") or sid[:8] for sid, e in doomed]
        shown = "\n".join(f"  • {_esc(n)}" for n in names[:6])
        more = f"\n  … and {len(names) - 6} more" if len(names) > 6 else ""
        self.push_screen(ConfirmScreen(
            f"This rule deletes {len(doomed)} session(s) now:\n{shown}{more}\n\n"
            "(Worktrees with uncommitted changes are kept.) Save the rule?"), commit)

    def _repopulate_preserving_cursor(self) -> None:
        """Rebuild the tree (so newly-healed rows appear) without losing the
        user's place. Main thread."""
        sid = self._selected_sid()
        self._populate()
        self._restore_cursor_to_sid(sid)

    def _tick_spinner(self) -> None:
        """Advance the spinner frame and relabel only the working rows."""
        if not any(st == "working" for st in self._live_states.values()):
            return  # nothing animating -> cheap no-op
        self._spinner_frame += 1
        for sid, state in self._live_states.items():
            node = self._row_nodes.get(sid)
            if node is None or state != "working":
                continue
            leaf, depth = node
            leaf.set_label(self._leaf_label(sid, leaf.data or {}, depth,
                                      _glyph(state, self._spinner_frame,
                                             self._ours_flag(sid)),
                                      (leaf.data or {}).get("worktree_state")))

    def action_rescan(self) -> None:
        # reindex shells out to `git` per session, so it runs in a worker thread
        # to keep the UI responsive on large histories. Progress shows in a
        # modal panel (consistent with the other dialogs) overlaid on the dimmed
        # tree, rather than blanking the tree pane. The worker dismisses it.
        self.sub_title = "scanning ~/.claude/projects/…"
        self._rescan_screen = RescanScreen()
        self.push_screen(self._rescan_screen)
        self._rescan_worker()

    def _on_progress(self, done: int, total: int) -> None:
        """Feed the rescan modal. Called on the main thread (marshalled from the
        worker via call_from_thread)."""
        if self._rescan_screen is not None:
            self._rescan_screen.update_progress(done, total)

    def _finish_rescan(self) -> None:
        """Dismiss the modal and repaint the tree. Main thread."""
        if self._rescan_screen is not None:
            self._rescan_screen.dismiss()
            self._rescan_screen = None
        self._populate()

    @work(thread=True, exclusive=True)
    def _rescan_worker(self) -> None:
        def progress(done: int, total: int) -> None:
            self.call_from_thread(self._on_progress, done, total)
        try:
            _index.reindex(self._index_path, projects_root=self._projects_root,
                           progress=progress)
        finally:
            self._scanned = True
            self.call_from_thread(self._finish_rescan)

    def action_filter(self) -> None:
        self._filter.display = True
        self._filter.disabled = False
        self._filter.focus()

    def _rows_for_project(self, project_root):
        """All (sid, s) rows whose repo root == project_root (worktrees collapse
        in), named and unnamed alike — SearchScreen applies the unnamed filter."""
        from . import tree_model as _tm
        data = _index.load(self._index_path).get("sessions", {})
        return [(sid, s) for sid, s in data.items()
                if _tm.session_root(s) == project_root]

    def action_search(self) -> None:
        project, _ = self._project_and_prefix_for_cursor()
        if not project:
            self.bell(); return
        rows = self._rows_for_project(project)
        label = os.path.basename(project) or project

        def after(sid: "str | None") -> None:
            if not sid:
                return
            data = _index.load(self._index_path).get("sessions", {})
            s = data.get(sid) or {}
            # Reveal unnamed rows if the pick is unnamed and the tree hides them,
            # so _populate's pending-select can actually land the cursor.
            if not s.get("name_cached") and self._view_mode == 0:
                self._view_mode = 2
            self._pending_select_sid = sid
            self._populate()
            # Open the preview so the pick's details + the matching snippet show
            # immediately (resume stays a deliberate second Enter on the tree).
            self._preview.display = True
            self._refresh_preview()

        self.push_screen(SearchScreen(rows, label), after)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input is self._filter:
            self._filter_needle = event.value.lower().strip()
            self._populate()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        # Pressing Enter on the filter input commits the needle, hides the bar,
        # and returns focus to the tree. The needle stays applied; Esc clears it.
        if event.input is self._filter:
            self._filter.display = False
            self._filter.disabled = True
            self._tree.focus()

    def _refresh_preview(self) -> None:
        if not self._preview.display:
            return
        node = self._tree.cursor_node
        data = node.data if node and node.data else {}
        if "sid" not in data:
            self._preview.update("[dim]Select a session to preview.[/]")
            return
        sid = data["sid"]
        # Merge the summary fresh from the sidecar (it may have been generated via
        # `u`/auto after _populate built this row) and the in-flight flag — before
        # the live branch, so a *running* session's preview also shows its latest
        # summary, the provisional tag, and the "Summarising…" indicator.
        from . import summary as _summary
        _se = _summary.get(_summary.default_path_for(self._index_path), sid)
        if _se:
            data = {**data, "summary": _se.get("text"),
                    "summary_msg_count": _se.get("msg_count"),
                    "provisional": _se.get("provisional")}
        if sid in self._summarizing:
            data = {**data, "summarizing": True}
        if self._tmux_enabled and sid in self._live_states:
            self._preview.update(self._render_live_preview(data, sid))
            return
        from . import worktree as _wt
        if _wt.MARKER in (data.get("project_path") or ""):
            if sid not in self._wt_size_cache:
                self._wt_size_cache[sid] = _wt.size(data.get("project_path"))
            data = {**data, "worktree_size": self._wt_size_cache[sid]}
        text = _preview_text(data)
        text += self._search_match_suffix(sid)
        self._preview.update(text)

    def _search_match_suffix(self, sid: str) -> str:
        """A 'Search matches' block for the preview when this session is the one
        just picked from search — else empty."""
        m = self._search_match
        if not m or m.get("sid") != sid:
            return ""
        from . import search as _search
        return "\n\n" + _search.format_match_block(m["needle"], m["snippets"])

    def _render_live_preview(self, data: dict, sid: str):
        """Full metadata block (same as a stopped session) followed by a live
        section: the captured tmux frame for our windows, or a transcript tail."""
        from rich.console import Group
        from rich.text import Text
        text, is_ansi = _snapshot.snapshot(
            sid=sid,
            transcript_path=data.get("transcript_path", ""),
            tmux_window_names=_tmux.session_windows(),
            capture_fn=_tmux.capture_pane)
        meta = Text.from_markup(_preview_text(data) + self._search_match_suffix(sid))
        state = self._live_states.get(sid, "")
        divider = Text.from_markup(f"\n[dim]──[/] [green]live[/] [dim]({state}) ──────[/]\n")
        # Keep the metadata block visible: cap the live section to its last lines
        # (a full-screen capture-pane can be 40+ rows). Splitting on \n is safe
        # for ANSI — escape sequences never span lines.
        lines = text.rstrip("\n").splitlines()
        if len(lines) > LIVE_PREVIEW_LINES:
            lines = lines[-LIVE_PREVIEW_LINES:]
        clipped = "\n".join(lines)
        body = Text.from_ansi(clipped) if is_ansi else Text(clipped)
        return Group(meta, divider, body)

    def on_tree_node_highlighted(self, event: Tree.NodeHighlighted) -> None:
        self._refresh_preview()
        self._schedule_dock_sync()

    def on_tree_node_expanded(self, event: Tree.NodeExpanded) -> None:
        if not self._collapse_mode:
            return
        # Track user-opened nodes so they survive a _populate() rebuild.
        # Session leaf nodes have data={"sid": ...} (no "project" key) —
        # the guard below ensures only project/folder nodes are tracked.
        data = getattr(event.node, "data", None) or {}
        if "project" in data:
            self._expanded.add(self._node_key(data["project"], data.get("segments") or []))

    def on_tree_node_collapsed(self, event: Tree.NodeCollapsed) -> None:
        if not self._collapse_mode:
            return
        data = getattr(event.node, "data", None) or {}
        if "project" in data:
            self._expanded.discard(self._node_key(data["project"], data.get("segments") or []))


_WORKTREE_MARKER = "/.claude/worktrees/"


def _dead_worktree_repo(project_path: "str | None") -> "str | None":
    """If `project_path` is a git-worktree path that needs recreating — its dir
    is gone, or a prior failed resume left it empty — and the parent repo still
    exists, return that repo root; else None. Cheap (one isdir + one listdir on
    the dead path), so the TUI can decide whether to offer recreating the
    worktree before resume."""
    if not project_path or _WORKTREE_MARKER not in project_path:
        return None
    if os.path.isdir(project_path) and os.listdir(project_path):
        return None  # populated → a live worktree, nothing to recreate
    root = project_path.split(_WORKTREE_MARKER, 1)[0]
    return root if os.path.isdir(root) else None


def _worktree_state(project_path: "str | None") -> "str | None":
    """Classify a session's working dir for the worktree indicator column.

    Returns None for a root checkout (no worktree marker), "live" for a populated
    git worktree, "dead" for one whose directory was removed — or left empty by a
    prior failed resume (same "dead" verdict `_dead_worktree_repo` uses, so the
    indicator and the resume prompt agree). Cheap (one isdir + one listdir);
    callers cache the result so the spinner/poll re-renders never hit the FS."""
    if not project_path or _WORKTREE_MARKER not in project_path:
        return None
    return "live" if os.path.isdir(project_path) and os.listdir(project_path) else "dead"


def _recreate_worktree(project_path: str, root: str) -> bool:
    """Recreate a deleted git worktree at `project_path` under repo `root`.

    `claude -w <name>` files the worktree under `.claude/worktrees/<name>` on a
    branch named `worktree-<name>`. Reattach to that branch if it still exists
    (preserving the work); otherwise create it fresh from HEAD. A prior failed
    resume may have left an empty dir at the path — drop it, and prune any stale
    worktree registration, so `git worktree add` doesn't refuse. Returns True iff
    git created the worktree."""
    leaf = project_path.split(_WORKTREE_MARKER, 1)[1].strip("/")
    if not leaf:
        return False
    if os.path.isdir(project_path):
        try:
            os.rmdir(project_path)  # only succeeds if empty
        except OSError:
            return False  # populated: not ours to clobber

    def git(*args: str) -> int:
        return subprocess.run(
            ["git", "-C", root, *args], capture_output=True, text=True
        ).returncode

    branch = f"worktree-{leaf}"
    git("worktree", "prune")
    have_branch = git("show-ref", "--verify", "--quiet", f"refs/heads/{branch}") == 0
    add = ["worktree", "add", project_path, branch] if have_branch \
        else ["worktree", "add", "-b", branch, project_path]
    return git(*add) == 0


def _resolve_resume_cwd(project_path: "str | None") -> "str | None":
    """Directory to chdir into before `claude --resume`.

    `claude --resume` is scoped to the exact cwd that recorded the session, so to
    resume a session whose git worktree was deleted we recreate that worktree
    (via `git worktree add`) — the only way claude can locate the transcript
    filed under the worktree's project key, and it restores a real working tree.
    The TUI confirms this side effect first (see action_resume /
    _dead_worktree_repo). Returns a usable directory, or None when there's
    nothing to chdir into (caller leaves cwd alone)."""
    if not project_path:
        return None
    if os.path.isdir(project_path) and os.listdir(project_path):
        return project_path
    root = _dead_worktree_repo(project_path)
    if root:
        if _recreate_worktree(project_path, root):
            return project_path
        # git couldn't recreate it — fall back to a bare dir so claude can still
        # locate the transcript filed under this worktree's project key.
        try:
            os.makedirs(project_path, exist_ok=True)
            return project_path
        except OSError:
            return None
    # An existing-but-empty non-worktree dir is still a valid cwd.
    return project_path if os.path.isdir(project_path) else None


def _resume_argv(target: str, worktree: "str | None" = None) -> list[str]:
    """argv for resuming a session.

    `claude --resume` takes an OPTIONAL value (`-r, --resume [value]`), so the
    space form `--resume <id>` can lose the value and the earlier `--resume --
    <id>` hardening made `--resume` valueless entirely — opening the interactive
    session picker instead of resuming. Bind the id with `=` so it's
    unambiguously the option's value. This is also injection-safe: a session id
    that starts with '-' stays inside the single `--resume=<id>` token and can
    never be parsed as a separate `claude` flag.

    `worktree` re-isolates a session Claude Code relocated to the shared root:
    `claude -w <leaf>` recreates the worktree and resumes there (run from the
    parent repo root so `--resume` finds the relocated transcript)."""
    argv = ["claude"]
    if worktree:
        argv += ["-w", worktree]
    argv.append(f"--resume={target}")
    return argv


def _new_sid() -> str:
    """Fresh session UUID for a new session. Isolated so tests can stub it."""
    return str(uuid.uuid4())


def _derive_project_cwd(sessions: dict, project: str) -> "str | None":
    """Launch cwd for a new session in `project` (a repo root): the project_path
    of its most-recently-active session, with any git-worktree suffix stripped
    back to the repo root so `claude -w` branches from the real repository. None
    when the project has no session with a usable path."""
    best = None
    best_key = ""
    for s in sessions.values():
        if session_root(s) != project:
            continue
        path = s.get("project_path")
        if not path:
            continue
        key = s.get("last_active_at") or ""
        # >= so the last session encountered wins on equal/missing timestamps;
        # any recent path in the project is an acceptable cwd, so ties are fine.
        if best is None or key >= best_key:
            best, best_key = path, key
    if not best:
        return None
    if _WORKTREE_MARKER in best:
        best = best.split(_WORKTREE_MARKER, 1)[0]
    return best


def _new_session_argv(sid: str, name: str, worktree: "str | None" = None) -> list[str]:
    """argv for `os.execvp` to start a fresh session without tmux. A list (no
    shell), so the name needs no quoting. `worktree`: None → no `-w`; "" → bare
    `-w`; otherwise `-w <name>`. An empty `name` omits `-n`, starting an unnamed
    (temporary) session that stays hidden by default and is reaped by `--gc`."""
    argv = ["claude", "--session-id", sid]
    if name:
        argv += ["-n", name]
    if worktree is not None:
        argv.append("-w")
        if worktree:
            argv.append(worktree)
    return argv


def _run_app(app) -> int:
    """app.run() with crash persistence: any exception that tears the app down
    is written to ~/.claude/session-explorer.log (with full traceback) before
    re-raising. The TUI's stderr is a tmux pane that historically closed on
    death, so without this a crash leaves no trace anywhere — three production
    crashes shipped zero tracebacks. KeyboardInterrupt stays unlogged (^C is a
    user action, not a crash); the re-raise keeps the exit code non-zero so the
    pane's remain-on-exit=failed retains the traceback on screen too.

    MOST crashes never escape app.run(), though: Textual catches an exception
    raised in a message handler / timer callback / `@work` worker, renders the
    traceback into `_exit_renderables`, sets `return_code = 1` and returns
    *normally*. So the `except` below is the rare path; the common one is a
    zero-exception, non-zero-return_code exit, which this function must ALSO
    log and report — otherwise the whole crash-visibility invariant is dead for
    exactly the failures that hit it most (an unguarded `set_interval`/
    `set_timer` callback). Returns the process exit code."""
    try:
        app.run()
    except Exception:
        import traceback
        _log_line("TUI crashed:\n" + traceback.format_exc())
        raise
    # getattr: the attribute is always present on a real App, but stays optional
    # so a lightweight fake in a test needn't model it.
    code = getattr(app, "return_code", 0)
    if code:
        import traceback
        exc = getattr(app, "_exception", None)
        detail = ("".join(traceback.format_exception(type(exc), exc,
                                                     exc.__traceback__))
                  if exc is not None else "(no exception recorded)\n")
        _log_line(f"TUI crashed (return_code={code}):\n" + detail)
        return int(code)
    return 0


def _inside_dedicated_server(env=None, socket=None) -> bool:
    """True when this process is running inside our dedicated tmux server: its
    $TMUX value is `<socket-path>,<pid>,<session>` and the socket-path basename
    is our SOCKET. This is the precise signal that an execvp self-replace would
    destroy the explorer window (the explorer's pane lives in that server)."""
    env = os.environ if env is None else env
    tmux = env.get("TMUX", "")
    sock_path = tmux.split(",", 1)[0] if tmux else ""
    socket = _tmux.SOCKET if socket is None else socket
    return bool(sock_path) and os.path.basename(sock_path) == socket


def _detect_tmux_hosted(env=None, socket=None) -> bool:
    """True when the explorer is hosted by our dedicated tmux server and may use
    the split-pane interaction layer. SESSION_EXPLORER_TMUX=1 (set by the
    launcher) is the primary signal; as a belt-and-suspenders fallback we also
    treat "running inside the dedicated server" as hosted, so a lost env var
    can't silently flip us into the no-tmux mode whose resume/new-session paths
    execvp and replace the explorer's own pane with claude."""
    env = os.environ if env is None else env
    if env.get("SESSION_EXPLORER_TMUX") == "1":
        return True
    return _inside_dedicated_server(env, socket)


def run() -> int:
    app = SessionExplorerApp()
    code = _run_app(app)
    if code:
        # A crashed app never reaches the deliberate hand-off paths, and
        # execvp'ing claude here would replace the pane and wipe the traceback
        # Textual just printed. Exit non-zero instead: remain-on-exit=failed
        # then KEEPS the dead pane (traceback on screen) and the launcher
        # respawns it on the next /open. Returning 0 here — as this did before
        # — closed the pane, handed the window to the docked claude, and left
        # the log empty: a crash with no evidence anywhere.
        return code
    return _handoff_after_exit(app)


def _handoff_after_exit(app, *, inside_server=None, execvp=None,
                        chdir=None, isdir=None) -> int:
    """After a clean TUI exit in no-tmux mode, hand the pane over to claude
    (execvp) for a new or resumed session.

    REFUSES to execvp when running inside our dedicated tmux server: there,
    replacing our own pane with claude destroys the explorer window (the
    "claude swallowed the explorer" failure). With robust _detect_tmux_hosted
    the no-tmux paths that set these attributes should never run inside the
    server — this is the last-resort guard if that ever regresses.

    os.* are resolved at call time (not bound as defaults) so a test that
    monkeypatches tui.os.execvp still intercepts the handoff."""
    execvp = os.execvp if execvp is None else execvp
    chdir = os.chdir if chdir is None else chdir
    isdir = os.path.isdir if isdir is None else isdir
    if inside_server is None:
        inside_server = _inside_dedicated_server()
    new_argv = getattr(app, "_new_session_argv", None)
    if new_argv:
        if inside_server:
            _log_line("refused new-session execvp inside the dedicated tmux "
                      f"server (would destroy the explorer window): {new_argv!r}")
            return 0
        # chdir into the chosen project dir so claude (and `-w`) operate in the
        # right repo, then hand the window over to a fresh claude session.
        # Fail open: if the chosen dir no longer exists, start from cwd as-is
        # rather than aborting the launch.
        cwd = getattr(app, "_new_session_cwd", None)
        if cwd and isdir(cwd):
            chdir(cwd)
        execvp("claude", new_argv)
    target = getattr(app, "_resume_target", None)
    if target:
        if inside_server:
            _log_line("refused resume execvp inside the dedicated tmux server "
                      f"(would destroy the explorer window): {target!r}")
            return 0
        # chdir into the session's original project so `claude --resume`
        # opens in the right workspace — without this, Claude inherits the
        # spawned terminal's cwd (usually $HOME) and shows a fresh "trust
        # folder" prompt instead of restoring the session.
        cwd = _resolve_resume_cwd(getattr(app, "_resume_cwd", None))
        if cwd:
            chdir(cwd)
        execvp("claude", _resume_argv(target,
                                      getattr(app, "_resume_worktree", None)))
    return 0
