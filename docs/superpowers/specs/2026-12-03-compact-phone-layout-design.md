# Compact layout for small screens (phone over SSH) — design

Date: 2026-12-03 · Size: small change

## Intent

Johan attaches to the explorer's tmux server from his iPhone (Termius over
Tailscale/SSH) to monitor running agents while away. On the phone (landscape,
~100×20 window) the explorer pane is ~35 columns wide and ~20 rows high: the tree
spends its rows on empty folders, the running agents fall below the fold, every
column is cut, and the Queues box eats a third of the height. The docked agent
on the right is already readable.

What he does on the phone:
1. **Glance** — which agents are waiting for him (the glyph before the name).
2. **Browse** — step through the running agents one by one and read each one's
   current state (already works: the dock follows the cursor).

## Goals

- When the explorer pane is narrow, show only what serves glance + browse.
- An agent blocked on a **permission prompt** reads as waiting, not working.
- Zero configuration: no toggle, nothing to undo when back at the Mac.

## Non-goals

- A separate phone view, web dashboard, or native app.
- Making modal dialogs (rename, rules, settings, search) phone-friendly.
- Changing the dock split, F9/F12, or anything about the docked pane.
- Packaging the `se-attach` script / zshrc auto-attach into the plugin (later).

## Anti-goals

- The Mac view must not change while the user is at the Mac.
- A second TUI process (it would fight the first over the index file).

## Approaches considered

1. **Automatic by width (picked).** The TUI switches layout on its own pane
   width. tmux resizes the shared window to the most recently active client
   (`window-size latest`), so the phone gets compact and the Mac reverts on its
   next keypress.
2. Manual key toggle — rejected: both clients share one TUI, so it would have to
   be switched back by hand at the Mac.
3. Separate phone-only window/TUI — rejected: a second TUI clobbers the index
   (known failure), and a docked pane can live in only one window.

## Design

**Trigger.** Compact when the explorer app's width is below `COMPACT_WIDTH = 50`
columns; recomputed on resize (Textual `on_resize`), re-populating only when the
mode actually flips. (Mac pane ≈ 35% of a wide window ≫ 50; phone landscape ≈ 35.)

**Compact layout.**
- The tree becomes a **flat list of running sessions only** — no project or
  folder nodes, no stopped sessions, regardless of view mode (`u`, `o`, Tab).
  Order: the normal tree order (project, then folder path, then name), so the
  list stays stable while browsing.
- Each row: live glyph + display name (folder prefix dropped) + age, truncated
  to the pane width. No column header.
- Hidden: column header, preview pane, Queues pane, Footer key bar. The tmux
  status line (usage bar + F9/F12 hint) stays: it spans the whole window, not
  the explorer pane, and the F9/F12 hint is useful on the phone (builder's call).
- Title line becomes a count: e.g. `2 waiting · 3 working`.
- Cursor movement still drives the existing dock-follow; Enter, F9, F12 behave
  as today.
- Leaving compact restores the normal layout and the user's panel toggles
  (preview/queues/usage) exactly as they were.

**Permission-prompt state (both layouts).**
- Listen to the `Notification` hook's `permission_prompt` type (verified in the
  Claude Code hooks reference: payload carries `notification_type`) and record a
  new live state `needs_input`. It fires once the prompt has waited ~6 s without
  a keystroke — fine for remote monitoring. `PermissionRequest` (immediate) was
  not used: it is a decision-capable hook and we want no path that can touch a
  permission decision.
- New glyph, distinct from idle `●`/`○` (e.g. yellow `!`), documented in help.
- Clearing it: no per-tool hook (cost on every tool call). The state returns to
  `working` once the transcript grows after the notification's timestamp
  (checked on the existing live-meta tick), and to `idle` on `Stop` as today.
- Counts as "waiting" in the compact title.

## Left to the builder

Exact glyph/colour, threshold tuning after one real phone check, how the flat
list is fed (filter in `_populate` vs a separate builder), tests. SPEC.md and
the help screen are updated in the same change.

## Verification

Unit tests for the mode switch, flat-list contents/order, panel restore, and the
`needs_input` transitions; then one real check from the phone (landscape) with
several agents running, including one sitting on a permission prompt.
