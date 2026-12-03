# Changelog

All notable changes to session-explorer are documented here. This project
follows [semantic versioning](https://semver.org/).

## 1.22.1

### Fixed
- **The Queues pane showed up empty.** Since v1.22.0 the preview and Queues
  panes sit in a shared wrapper whose height follows its content, and their
  `max-height: 40%` then had nothing to measure against: the Queues pane
  collapsed to its one-row border line (its text clipped away), and the preview
  got only a fraction of its intended height. Both now cap at 40% of the window
  height (`40vh`), restoring the pre-1.22 layout.

## 1.22.0

### Added
- **Monitor your agents from a phone.** The explorer runs in its own tmux
  server, so you can attach to it over SSH (`tmux -L session-explorer attach -t
  explorer`, e.g. from Termius over Tailscale). When the explorer's pane is
  narrower than 50 columns it now switches to a **compact layout** on its own: a
  flat list of every running session — icon, short name, age — with an
  `N waiting · M working` title; the column header, preview, Queues pane and key
  bar are hidden. Moving the cursor docks that agent beside the list as usual.
  Back at the desktop the full layout returns on the next keypress, with your
  cursor and panel toggles as you left them (unless you browsed to another agent
  on the phone, which then stays selected). Rotating the phone refits the rows.
- **"Waiting for your permission" state.** A session blocked on a tool-approval
  prompt now shows a yellow `!` instead of the working spinner (in both
  layouts), and counts as waiting in the compact title. It is recorded from
  Claude Code's `permission_prompt` notification (fires once the prompt has
  waited ~6 s) and switches back to the spinner once the agent writes to its
  transcript again — no per-tool hook. Plain installs get the new matcher on
  the next `./install.sh`.

## 1.21.1

### Fixed
- **Moving a running session no longer starts an unrelated old one.** After
  `m` (or a slash-rename with `r`) the tree was rebuilt with the cursor left on
  its old *line*, which now held a different — usually stopped — session. The
  docked pane closed (cursor-follow), and the next Enter, meant to get back
  into the moved session, resumed that old session instead. The cursor now
  follows the moved session into its new folder (opening it if collapsed), a
  moved/renamed folder keeps the cursor on itself, and every other tree rebuild
  keeps the cursor on the same session or folder rather than the same line.
- **Double-clicking in a dialog no longer resumes the row beneath it.**
  Double-clicking a folder in the Move dialog picked it on the first click and,
  once the dialog closed, the second click counted as a double-click on the
  tree row under the mouse — resuming it. A double-click now resumes only when
  both clicks land on the tree.

## 1.21.0

### Added
- **Folder expiry rules (`t`).** Sessions serve different purposes — a planning
  session is revisited for months, a bugfix session is junk days after it
  merges — and the folder you file a session in already says which. Press `t`
  on a folder (or on the project node, for a project-wide default) to choose
  *inherit*, *keep forever*, or *delete after N days idle*. Subfolders inherit
  the nearest rule; with no rule anywhere a session is kept forever, so
  nothing changes until you set one. Idle time counts from last activity, so
  waking a session restarts its clock; moving a session (`m`) into a keep
  folder is how you rescue it. Expired sessions are **deleted** (no archive)
  through the same path as `d` — transcript, index row, summary, and the
  worktree (merged branch only) — at explorer launch, hourly, and as part of
  `session-explorer index --gc` (`--dry-run` lists them). Running sessions and
  worktrees with uncommitted changes are never deleted (the latter are flagged
  in the preview). Saving a rule that would delete sessions right away asks
  first, listing the count and names. Folders show their rule (`bugfix/ ⏱14d`,
  `planning/ ∞`), the preview shows each session's countdown
  (`Expires  in 3d (bugfix/ · 14d idle)`), and the AGE cell turns red in the
  last 48 hours. Rules live in the folder store per project and move with
  their folder on rename/move.

## 1.20.0

### Added
- **Open projects (`o`).** With many repos the project level itself became
  noise, so the tree now shows only the projects you've *opened*. A
  multi-select picker (`ProjectPickerScreen`) lists every project with its
  named-session count, last activity and a `●` when something is running
  there, sorted by recent activity, with a type-to-filter box (`Space` ticks,
  `ctrl+a` ticks the shown rows, `Enter` opens, `Esc` cancels) and an
  **All projects** row that restores the unfiltered view and includes
  projects that appear later. The selection is saved as `open_projects` in
  `session-explorer-ui.json` (keyed by repo root path, not the display label)
  and re-applied on every launch; until one is saved the picker is shown on
  each launch, pre-ticking the project `/open` was invoked from (recorded by
  `launch` in `~/.claude/.session-explorer.launch-cwd`) and any project with a
  running session. Also reachable from Settings (`,` → Projects). The header
  reads `N sessions across X of Y projects (o)` while a selection is active,
  and an empty open set shows a "press o" empty-state.
- A running session in a project you haven't opened is never hidden: its
  project renders with only its live sessions and a dim `· not open` label.
  Filtering is view-only — the hook, `--gc`, F5 rescan, relocation healing and
  worktree cleanup keep covering every project.

### Fixed
- Project and folder names in the tree are now markup-escaped like session
  rows (a `[` in a folder segment or repo directory name could be parsed as
  markup).

## 1.19.4

### Fixed
- **A session name containing `[` could kill the explorer.** Session names,
  notes, summaries, first prompts, branches, paths, dialog text and search
  terms were interpolated straight into Textual/Rich markup templates, so user
  text was parsed as markup. A real name — `feature/51010-[ADMIN] Extract a
  shared SSO base module …` — was truncated by the Queues pane to
  `feature/51010-[ADMI…`, and Textual emits a `[` run it cannot tokenize as
  *literal text*: that swallowed the `]` of the next real tag (`[dim]`) and
  left the template's trailing `[/]`s with nothing to close, raising
  `MarkupError` from `Static.update` inside the `_poll_live` interval callback
  — which kills the app. A new Textual-free `markup.escape` escapes every `[`
  and is applied at every render site (`_render_queue_rows`, `_preview_text`,
  `_row_label`, the move/new-folder/new-session/delete/quit dialogs, and the
  `notify()` calls). `rich.markup.escape` / `textual.markup.escape` are
  deliberately not used: both only escape `[a-z#/@]`-initial tags, so they let
  `[ADMIN]` through — which Textual's parser *does* treat as a tag. The same
  rule replaces `rich.markup.escape` in `search.py`, which on the
  Textual-rendered surfaces had been silently swallowing the user's own search
  term ("No matches for ''") and bracketed text inside snippets. The preview
  pane feeds both parsers, so the escape is verified lossless through each.
- **"This session is already running in another terminal" after a crash.**
  Since v1.19.3 a crashed TUI deliberately leaves a *dead* pane in the
  `explorer` window (`remain-on-exit=failed`) so the traceback stays on screen
  and the launcher respawns it in place. But that window also has no *live* TUI
  pane, which is exactly how `heal_explorer_impostors` recognises a window a
  docked claude has swallowed — so `/open` renamed it aside, deriving the new
  name from `panes[0]`, which after a crash is the dead pane rather than the
  claude, producing `orphan-<pid>`. That removed the `explorer:explorer` target
  the launcher's respawn needs *and* stranded the still-running docked claude
  under a window name the tree cannot map, so selecting that session reported it
  as running in another terminal and offered only a read-only peek. Heal now
  skips any window containing a dead pane (only the TUI pane can be dead —
  claude panes keep the default `remain-on-exit=off`), leaving the crash for the
  respawn and letting `reclaim_explorer_panes` break the inherited claude out to
  its own session-id window at mount; it also scans *every* pane for a session
  id instead of trusting pane 0.

## 1.19.3

### Fixed
- **A crashing explorer once again leaves evidence.** The crash-visibility
  guarantee added in v1.17.4 covered only exceptions that *escaped* `app.run()`
  — but Textual catches an exception raised in a message handler, a
  `set_interval`/`set_timer` callback or a worker, renders the traceback into
  its exit renderables, sets `return_code = 1` and returns from `run()`
  **normally**. So the most common crash class (an unguarded periodic callback)
  logged nothing at all, and because `run()` returned `_handoff_after_exit`'s
  unconditional `0`, the process exited *clean* — which let the
  `remain-on-exit=failed` pane close, destroying the traceback Textual had just
  printed to it, and handed the explorer window to the docked claude. The result
  was a TUI that vanished after a few seconds leaving an empty log, a swallowed
  window, and nothing to debug. `_run_app` now also inspects `return_code` /
  `_exception` after a normal return and writes that traceback to
  `~/.claude/session-explorer.log`, and `run()` propagates the non-zero exit code
  instead of falling through to the execvp hand-off (which would replace the pane
  and wipe the traceback). A crashed explorer therefore keeps its dead pane with
  the traceback on screen *and* records the full traceback in the log, and the
  launcher's existing respawn rebuilds it on the next `/open`.

## 1.19.2

### Fixed
- **Resuming a session whose worktree was removed no longer blocks the shared
  root queue.** After a worktree is removed, Claude Code relocates the session to
  the parent repo, so resuming it would run the session *in the shared installed
  root* — where it bypasses the lease queue (a root session "owns its tree") and
  its uncommitted changes make every other agent's lease acquisition refuse,
  effectively blocking everyone. The explorer now **re-isolates such a session on
  resume**: it remembers the worktree the session came from (recovered from the
  transcript's own history — the info survives relocation) and resumes with
  `claude -w <leaf>`, which rebuilds the worktree on its kept `worktree-<leaf>`
  branch and runs the session there. The session is once again a normal worktree
  session that must `queue-run` to touch the root. Verified end-to-end against
  real Claude Code: the rebuilt session's recorded working directory is the
  worktree, so the root guard treats it correctly. The explorer never moves a
  transcript itself — Claude Code owns the relocation.

## 1.19.1

### Fixed
- **Sessions no longer disappear after removing a worktree.** As of a recent
  Claude Code change (~2.1.x, observed 2026-07), removing a git worktree and
  then resuming its session via native `/resume` makes Claude Code *relocate*
  the transcript — it moves the JSONL out of the worktree's project folder into
  the parent repo's project folder (writing a `relocated` event). The explorer
  still pointed at the old location, so the session's row went stale and dropped
  out of the tree even though the conversation was fully intact on disk (native
  `/resume` still found it). The explorer now **follows the relocation**: a new
  `reconcile_relocated` pass re-links any row whose transcript went missing to
  the moved file at its true parent-repo directory, so the session reappears
  under the right project. It runs automatically at launch and on a slow
  background timer (to catch relocations triggered from another terminal while
  the explorer is open), and merges onto the existing row so your **notes and
  renames survive** (an F5 rescan previously pruned the dangling row, losing
  them). No data was ever deleted by worktree removal — only the explorer's
  link to it.

## 1.19.0

### Added
- **Full-text conversation search (`f`).** Press `f` to search the *current
  project's* transcripts by content — not just their names. It reads the JSONL
  bodies live (your messages and Claude's replies; tool output and thinking are
  skipped) and lists the sessions whose conversations mention your term, each
  with in-context snippets and a hit count. Results render as tidy cards (marker
  + name, `hits · date`, colour-coded `you`/`claude` snippet lines with the match
  highlighted). `ctrl+u` includes unnamed sessions (off by default, matching the
  tree). Live scan — no index to build or keep fresh. The `/` filter (name,
  notes, first prompt, summary) is unchanged; `f` is the deeper, body-searching
  companion.
- **Selecting a search result opens the preview** with the session's details and
  a "Search matches" block showing the matching snippets in context — the
  feasible "go to the find" (resume stays a deliberate `Enter` on the tree row,
  since a resumed session can't be scrolled to a message).
- **Summarise a running session (`u`).** `u` no longer refuses a live/docked
  session — it summarises the conversation so far (marked a provisional "live
  snapshot"), is repeatable for a fresh one, and the snapshot is automatically
  regenerated to a final summary when the session exits.

## 1.18.3

### Changed
- **Clearer feedback while a summary is generating.** The `claude -p` call takes
  several seconds, but the only progress signal was a toast that auto-dismisses
  well before it returns — so `u` looked broken (a dead gap, then the summary
  appears). The **Summary field itself** now shows a persistent *"⏳ Summarising…
  (takes a few seconds)"* from the moment you press `u` until the text lands (or a
  warning toast if it fails), and `u` opens the preview pane so that state is
  always visible. Applies to auto-on-exit summaries too.

## 1.18.2

### Fixed
- **A summary generated with `u` (or auto-on-exit) didn't appear until an F5
  rescan.** The preview rendered the row's cached data, which was built by the
  last repopulate — before the summary existed — so the freshly-written summary
  sat in the sidecar unseen until a full refresh. The preview now reads the
  current session's summary straight from the sidecar on every refresh, and the
  summariser worker already refreshes the preview on completion, so pressing `u`
  fills the Summary pane in place a few seconds later with no F5.

## 1.18.1

### Fixed
- **Session summaries returned nothing (the `u`/auto path silently produced no
  summary).** The `claude -p` invocation was broken two ways: the transcript was
  piped on **stdin**, which the CLI ignores (it answers the `-p` argument and
  never sees the pipe), and it ran in the explorer's cwd, so Claude loaded that
  project's `CLAUDE.md` and summarised the *wrong thing*. The digest now rides in
  the `-p` argument, wrapped in explicit `<<<TRANSCRIPT_START/END>>>` markers with
  the instruction repeated at both ends and a "do not continue the conversation —
  only describe it" directive (a long transcript of `USER:`/`ASSISTANT:` turns
  otherwise reads as a live chat the model *continues* — "Ready for your next
  task…"), the summariser runs in a throwaway empty cwd (no project context
  bleed), and stdin is closed so the CLI doesn't wait ~3s for pipe input.

## 1.18.0

### Added
- **Session summaries.** A short AI recap of what each *named* session was about,
  generated by shelling out to the Claude Code CLI (`claude -p`, Haiku). Summaries
  generate automatically when a docked session exits — once you opt in — for
  named sessions with at least 8 messages, or on demand for the selected session
  with the new **`u`** key. Stored in a `~/.claude/session-explorer-summaries.json`
  sidecar (never in the hot index), shown in a `Summary` block in the preview
  pane, and merged into the row data so the `/` filter searches them. The
  summariser session is spawned with `SESSION_EXPLORER_SUMMARIZER=1` so the
  SessionStart hook records no trace of it.
- **Settings screen (`,`).** One place for the persisted preferences: auto-summarise
  on exit, auto-delete unnamed sessions (retention) **with a configurable period**,
  the usage bar, and the queues pane — each mirroring its existing shortcut where
  one exists. A tmux row shows hosting status and offers set-up when tmux isn't
  installed (re-surfacing the offer after a decline), but never a disable. A
  one-time first-run prompt introduces summaries and reveals the preview pane so
  the feature is discoverable; everything stays off by default until you opt in.

### Changed
- **The preview pane moved from the right edge to a bottom pane** under the tree
  (above the queues pane). The explorer is the left tmux pane, so a right-side
  preview was squeezed against a docked session; vertical stacking suits the
  narrow left pane. `Space` still toggles it.
- **Deleting a session now reclaims its worktree.** Both manual delete (`d`) and
  `--gc` retention now remove the session's worktree directory (never `--force`,
  so git refuses dirty trees) and safe-delete its `worktree-<slug>` branch (`git
  branch -d`, merged-only — unmerged branches are kept). Previously the directory
  and branch were orphaned. The retention period is now configurable in the
  Settings screen (`--gc` reads it; `--retention-days` still overrides).

## 1.17.7

### Fixed
- **Orphan panes after an explorer restart (the "three panes" state).** A fresh
  or respawned TUI could inherit a docked claude pane from a previous process
  lifetime (a crash-respawn, or a manual restart while a session was docked).
  Having no `_docked_sid` for it, the next dock *stacked* a second claude pane
  instead of swapping. The explorer now reconciles its window on mount
  (`tmux.reclaim_explorer_panes`): any inherited claude pane is broken out to its
  own background window (named by session id, re-dockable from the tree) so the
  explorer starts single-paned. Guarded to act only when our own pane is
  genuinely in the window, so it can never touch panes that aren't ours.

### Changed
- **`tmux.SOCKET` is overridable via `SESSION_EXPLORER_TMUX_SOCKET`** (default
  unchanged: `session-explorer`). This lets the test suite target a throwaway
  server so it can never `kill-server` a developer's live `session-explorer`
  server — `test_cli`/`test_uninstall` run the real `session-explorer uninstall`
  in a subprocess, and uninstall tears down the dedicated tmux server
  unconditionally. `test/conftest.py` now points every test subprocess at a
  throwaway socket and blocks in-process tmux exec on the live socket.

## 1.17.6

### Fixed
- **The real cause of "explorer gone, only a claude pane, restart doesn't
  help."** It was never a crash (no traceback, no dead pane). `_tmux_enabled`
  was decided solely by the `SESSION_EXPLORER_TMUX` env var, so an explorer
  running *inside* the dedicated tmux server but missing that var silently ran
  in no-tmux mode — and on new-session/resume, `run()` does
  `os.execvp("claude", …)`, replacing the explorer's **own** pane with claude.
  The explorer window survives holding claude, which is why a re-`/open` never
  restored it (v1.17.5's recreate only fired when *no* `explorer` window
  existed). Three changes: (1) `_detect_tmux_hosted` also treats "running
  inside the dedicated server" (`$TMUX` socket-path basename == the explorer
  socket) as hosted, so a lost env var can't flip the mode; (2) `run()`'s
  handoff refuses to `execvp` when inside the dedicated server (logs instead of
  destroying the window); (3) `/open` now runs `heal_explorer_impostors()` —
  an `explorer` window with no live TUI pane (only claude) is renamed to its
  session id so the launcher's recreate rebuilds a fresh explorer and the tree
  can still map it.

## 1.17.5

### Fixed
- **The recurring "explorer opens as a single claude pane, no tree."** A *clean*
  TUI exit (`q`, or the `x → b` leave-running quit) closes its pane with exit 0,
  which `remain-on-exit=failed` lets through — destroying the `explorer` window
  outright. If any background session window was still running, the tmux
  *session* survived **without** an explorer window, so the v1.17.4 respawn loop
  found no dead pane to revive and the bare `new-session -A` re-attached
  straight into a docked claude with no tree. (`new-session -A` against an
  already-existing session ignores both its `-n` window name and its command
  argument — it only attaches.) The launcher's wrapped command now, after the
  respawn loop, recreates the `explorer` window running the TUI and
  `select-window`s it whenever the session exists but lacks it — so a re-`/open`
  lands on a live explorer in every state (fresh, detached-alive,
  crashed-dead-pane, or clean-exit-no-window). The recreate is idempotent
  (skipped when the window already exists) and double-quote-free so it survives
  raw interpolation into the macOS AppleScript launch command.

## 1.17.4

### Fixed
- **A TUI crash left no trace and handed the explorer window to the docked
  claude.** The TUI's stderr is its tmux pane; when the process died the pane
  closed, the docked claude expanded to fill the `explorer` window, and every
  re-`/open` (`new-session -A`) reattached straight into a fullscreen claude —
  with zero traceback anywhere (three production crashes shipped no evidence).
  Three independent layers fix this: `_run_app` appends every crash's full
  traceback to `~/.claude/session-explorer.log` before re-raising; the TUI
  marks its own pane `remain-on-exit failed` at mount (tmux ≥ 3.2,
  best-effort), so a crash keeps the dead pane — traceback on screen, window
  intact — while a clean `x` exit still closes it; and the launcher respawns
  any dead pane in the explorer window before attaching, so the next `/open`
  heals a crashed explorer in place.
- **One failed periodic tick could kill the whole app.** The live-metadata and
  usage workers run with Textual's `exit_on_error=True` default, and
  `call_from_thread` re-raises UI-side exceptions in the worker — so a single
  exception while refreshing live rows or applying the usage bar (every 2s /
  5min) silently exited the explorer. Both workers now run guarded bodies
  (`_live_meta_tick` / `_usage_tick`) that log the traceback and skip the
  tick; the next poll retries.

## 1.17.3

### Fixed
- **The Queues pane showed a meaningless `cli-…` id for the lease holder instead
  of the session's name.** `queue-run` read `CLAUDE_SESSION_ID`, but the env var
  Claude Code's Bash tool actually exports is `CLAUDE_CODE_SESSION_ID` — so every
  ticket taken from inside a Claude session carried the random bare-shell
  fallback sid, which the v1.16.1 name resolution could never match against the
  index. `queue-run` now reads `CLAUDE_CODE_SESSION_ID` (keeping the old
  spelling as a legacy fallback); the `cli-…` sid only appears for commands run
  from a bare shell outside any Claude session.
- **A worktree name longer than 64 characters failed the new session at
  launch.** `claude -w` rejects names over 64 chars ("Invalid worktree name:
  must be 64 characters or fewer"), and neither the auto-slug derived from the
  session name nor a hand-typed worktree name was capped. `worktree_slug` now
  truncates to `WORKTREE_NAME_MAX` (64) without leaving a trailing dash, and the
  new-session dialog clamps a typed name at submit.

## 1.17.2

### Fixed
- **Renaming or moving a just-created session crashed the TUI and left the docked
  claude fullscreen in the explorer window.** The SessionStart hook records
  `transcript_path` as soon as claude starts, but claude only creates the file
  (and its `~/.claude/projects/<dir>/`) on the first message — so a session that
  hadn't received its first message carried a dangling path. `m`/`r` (and the
  folder-cascade rename) called `append_custom_title` on it, `os.open(O_CREAT)`
  raised `FileNotFoundError` on the missing project dir, the uncaught exception
  tore down the Textual app, its pane closed, and the docked claude pane expanded
  to fill the `explorer` window — every subsequent `/open` reattached (`-A`)
  straight into that fullscreen claude. The JSONL append now runs only when the
  transcript file exists on disk (`_transcript_on_disk`); until it materializes
  the rename lives in the index alone.
- **Index-only renames could silently revert.** With no transcript to read,
  `index.set_name` shadowed nothing, so claude's first transcript write
  (re-emitting its `-n` title) would have reverted the rename on the next
  `record_session`. `set_name` now shadows the replaced `name_cached` directly —
  harmless in the normal path (the old name is already among the transcript's
  titles) and load-bearing for the dangling-path one.
- **Enter on a stopped session with a dangling `transcript_path` ran
  `claude --resume` against a nonexistent file.** The stub test now checks the
  disk ("no messages AND no transcript file"), so such a row starts fresh via
  `--session-id` like any other stub. A *running* transcript-less session
  (claude open, first message pending) is never restarted — it docks as before.
- **A new session that docked and then died within the launch-check window was
  silenced.** `_check_launch` counted `sid == _docked_sid` as alive without
  verifying the pane still existed, so a claude that died right after
  `join-pane` produced no toast, no log line, no `last_launch_error` stamp — and
  the captured stderr was deleted. The docked arm now requires the pane to
  actually exist and clears the phantom `_docked_sid` on death, so the failure
  surfaces with its real error.

## 1.17.1

### Changed
- **Shared-root setup is now a parameterless `s` toggle, not a dialog.** Once the
  `protect` list left the UI (it only ever fed the engine's `sync` strategy, which
  is no longer a UI surface — setup always writes the `command`/overlay shape),
  "share" had nothing left to configure. `s` on a selected project now pushes a
  `y`/`n` `ConfirmScreen`: a currently-shared (overlay) root → **stop sharing**;
  otherwise → **enable** (the confirm's detail line carries the explainer + the
  copyable guide URL). Enabling over a legacy non-overlay `root-dir` resource
  migrates it in place, keeping its id and dropping the old destructive
  `sync`/`guard` fields. `s` is also now listed on the `h` help screen.

### Fixed
- **`ctrl+d` "stop sharing" was dead in the old setup dialog.** Its only focusable
  widget was the Protect `TextArea`, and vendored Textual binds `ctrl+d` to
  forward-delete — so the text box swallowed the key before the screen's binding
  could fire, and with no other focusable widget it could never reach it. Removing
  the (inert) Protect box removes the `TextArea`, and the confirm-toggle's
  `y`/`n`/`esc` keys are unobstructed.
- **Long holder/waiter session names line-wrapped in the Queues pane**, breaking
  column alignment. Names are now truncated to 20 chars with an ellipsis. The
  populated pane also gains a dim footer hint advertising `s` (set up sharing) +
  the guide path, so the shortcut is discoverable once a resource is configured
  (previously only the empty-state showed it).

### Removed
- `SharedRootScreen`, `QueueHelpScreen`, `_queue_help_text`, and `parse_path_lines`
  (the Protect parser) — folded into the confirm toggle and `_share_enable_detail()`.

## 1.17.0

### Added
- **Location-enforced shared root (leased ground).** The shared-resource guard
  is inverted from advisory command-matching to a fail-closed location rule: for
  a Claude session in a worktree, the shared installed root is unreachable
  through tools (Bash/Edit/Write/NotebookEdit) except via
  `session-explorer queue-*`. Denies carry the exact `queue-run` rewrite.
  Plumbing still fails open (a broken hook never blocks tool calls); non-Claude
  writers remain out of scope (dirty-root refusal is the backstop).

### Changed
- New `root_guard.py` decision module behind the existing PreToolUse hook;
  matcher widened to `Bash|Edit|Write|NotebookEdit` on both install paths.
- Per-project setup is now one "Shared installed root" dialog (overlay shape,
  protect list); existing root-dir resources migrate on save.
- SessionStart awareness text shrinks to a short usage hint.
- Experimental claim updated: enforced for Claude tool calls, advisory beyond
  them.

### Removed
- `{exe, sub}` guard lists (`guard_match.py`), out-of-lease mtime detector
  (`queue_detect.py`), template library, and generic resource editor.

## 1.16.4

### Changed
- **The Phase-3 awareness text is reframed at location altitude.** It previously
  enumerated guarded *commands* and forbade one specific anti-pattern, which left
  a "host-side setup doesn't need the lease" loophole — observed in the field, a
  session read the guidance, narrated it ("run through the lease"), then ran
  `cp *.sample` + `npm install` **directly at the shared root with no lease
  held** before invoking `queue-run` for the final build. The text now states
  that the shared root is *leased ground*: ANY command whose working directory or
  write target is the root — setup, scaffolding, `cp` into root, `npm install` /
  `composer install`, builds, "host-side prep" — must run inside a lease, with
  **no host-side exception**, and the *entire* sequence (not just the final
  build) must be wrapped in one `queue-run`. The guidance is harm-reduction; the
  `overlay-installed-root` dirty-root precondition remains the fail-closed
  backstop. Synced across `queue_awareness.py` and `docs/queue-guide.md`.
- **The dirty-root overlay refusal is multi-tenant-aware.** `transition_guard`
  still refuses any dirty root (behavior unchanged), but its message no longer
  gives single-tenant advice. In a root shared across worktrees the dirt may have
  been left by another session that bypassed the lease, so "stash/commit first"
  could destroy a neighbor's work. The refusal now tells the holder the root is
  shared, to run `queue-status`, and *not* to blindly stash/restore a root it
  didn't dirty.

## 1.16.3

### Fixed
- **The resource editor no longer half-wires the `overlay-installed-root`
  template.** Picking a template from the editor's list repopulated only the
  *acquire* command field, leaving `command_release`, `release_required`, and
  `health` at their prior (usually empty) values. Because saving treats the form
  as authoritative, the template's `command_release` (`session-explorer
  queue-overlay out`) was silently discarded and the resource saved with
  `release: none`. The overlay was then applied on acquire (`queue-overlay in`
  copies the holder worktree's changed files into the shared root) but **never
  restored** on release — leaking those files onto the shared install's `main`,
  which in turn read as a "dirty root" blocking later acquires. The template
  selector now mirrors every command/health field it defines.
- **Config validation rejects an apply-only overlay.** A resource whose
  `command_acquire` runs `queue-overlay in` without a matching `queue-overlay
  out` in `command_release` is now refused by `queue_config` validation — the
  half-wired shape that leaks the overlay into root can no longer be saved.

## 1.16.2

### Fixed
- **`overlay-installed-root` no longer silently drops a branch's added files.**
  The overlay computed its file set by diffing the holder worktree against
  root's *live* HEAD, so when root's baseline had drifted to already contain
  some of the branch's work — e.g. a prior SIGKILL'd lease whose copied file got
  committed into root — those files were no longer "changed" and were omitted:
  a partial drift overlaid only modified files (added files vanished), a full
  drift produced an empty manifest that `queue-overlay in` reported as a
  successful (but no-op) acquire, so a new module's files never appeared in root.
  `changed_files` now diffs the worktree branch against its **merge-base with
  root** (its fork point), capturing the branch's own delta independent of root
  drift; the happy path (root on the fork point) is unchanged. A genuinely empty
  overlay now logs a stderr breadcrumb instead of passing as a silent success.

## 1.16.1

### Fixed
- **Queues pane shows the holding session's name, not a redundant label.** The
  holder/waiter line previously repeated the project/resource string
  (`holder: magento-os/royal-magento-docker`) — identical to the row's own
  identity and useless for telling which session holds the lease. It now shows
  the holding session's name (its cached `custom-title`, resolved from the index
  by ticket sid, in the same `‹…›` style as a live-root holder), falling back to
  a short sid when the session is unnamed or absent from the index.
- **`sync` strategy auto-protects `/.claude/worktrees`.** A worktree acquire
  rsyncs the holder's worktree over the shared root; because the gitignored
  `.claude/worktrees/` exists only at root, `--delete` would have wiped every
  sibling worktree (the sync source among them), and — being untracked — the
  first-transition gate instead refused, inviting the user to `allow_delete` it
  (the same disaster). It is now in `DEFAULT_PROTECT`, so it is never deleted and
  never needs classifying.

## 1.16.0

### Added
- **Shared installed app root (overlay tests) — experimental.** New queue
  template `overlay-installed-root` plus a `queue-overlay in|out` helper:
  serialize "run tests in the installed root" overlays through a
  failure/signal-safe lease instead of a hand-rolled cp/git-restore. On acquire
  the lease copies the worktree's changed files into the root (refusing a dirty
  root); on release the engine restores exactly those paths. Curated PHP guard
  (phpunit/phpstan/`bin/magento setup:*`; deliberately not phpcs/php-cs-fixer,
  which are worktree-safe).

### Changed
- The shared-resource queue subsystem is now clearly labeled **experimental**
  (Queues pane header, resource setup/editor dialogs, offline help, and the
  SessionStart awareness text) — it is cooperative/advisory and cannot prevent
  an uncoordinated process from touching a resource.

## 1.15.0

### Changed
- **Sessions now persist across every explorer exit except an explicit "shut
  down all."** Closing the terminal window (red button / `Cmd+W`) or a crash no
  longer kills your running Claude sessions — the dedicated tmux server stays
  alive and the next `/session-explorer:open` reattaches you to exactly where
  you left off. Only `x` → `[s]` ("shut down all") tears the server down; `x` →
  `[b]` ("leave running") and any abrupt close are now equivalent. This reverses
  the prior "Option C" behavior (the `client-detached` kill hook and persist-flag
  marker are removed). Trade-off: background sessions can accumulate — the tree's
  live indicators and the `q` quit prompt list what is still running.

### Fixed
- **New-session launch failures are surfaced instead of vanishing.** When a new
  session can't start — most often `claude -w` unable to create its git worktree
  (a stray `.claude/worktrees/<slug>` directory or a transient `.git` lock) — the
  `claude` process exits and its tmux window closes before anything is visible.
  The explorer now captures that startup stderr, shows it as a warning toast,
  logs it to `~/.claude/session-explorer.log`, and records it on the session so
  the preview shows `Launch failed: …`.
- **A named session whose first turn never happened no longer refuses to open.**
  Such a session has no transcript, so resuming it with `claude --resume` could
  never work. Pressing Enter now starts it fresh (reusing its id and name, with
  the worktree defaulted the same way new-session creation does) instead of
  failing silently.

## 1.14.0

### Added
- **Shared-resource lease engine — agent awareness & command-guard (Phase 3).**
  Every Claude session in an opted-in project is now told the project shares
  singleton resources, and guarded commands are nudged toward `queue-run`.
  - **SessionStart awareness injection.** For an opted-in project the
    SessionStart hook injects `additionalContext` (via the new
    `session-explorer queue-context`) listing the declared shared resources,
    their guarded commands, and how to cooperate (use `queue-run`, never boot a
    second copy of a warm shared stack, don't busy-spin on a busy resource,
    expect a `sync` lease to overwrite the shared root).
  - **PreToolUse command-guard.** A new fail-open `PreToolUse` Bash hook
    (`hooks/pre-tool-use.sh` → `session-explorer queue-guard`) denies a guarded
    command and redirects it to `session-explorer queue-run --resource <name> --
    <command>`. Compound commands (shell operators, newlines) are wrapped whole
    in `bash -c` so every separator runs inside the lease. Matching reuses the
    Phase-1 parsed-argv `guard_match` (never a substring regex), so already-
    wrapped `queue-run` invocations and `echo queue-run && …` bypasses are
    handled correctly.
  - **Cooperative guidance.** `docs/queue-guide.md` gains a "Cooperating as an
    agent" section with a copy-paste `CLAUDE.md` snippet.
- Decision text and guard matching are single-sourced in the new pure
  `bin/_pkg/queue_awareness.py` module.

### Changed
- The `PreToolUse` hook is registered on all install paths — the marketplace
  manifest (`.claude-plugin/plugin.json`), the plain `install.sh`, and torn down
  by `uninstall.py` — using the documented nested matcher-group form. Install/
  uninstall now prune nested sub-hooks by concrete script name so a user hook
  sharing the `Bash` matcher group is never dropped.

### Notes
- **Fail open, always.** Both hooks emit nothing and exit 0 on any error (bad
  payload, missing config, parse ambiguity) — a false deny is worse than a
  missed guard. Accepted v1 blind spot: wrappers (`make`/`npm run`) that hide a
  guarded command are not caught; the awareness injection is the backstop.

## 1.13.0

### Added
- **Shared-resource lease engine — TUI surface (Phase 2).** The Phase-1
  `queue-run`/`queue-status`/`queue-cancel` core now has an explorer front end,
  read directly from the in-process stores (no shelling out).
  - **Queues pane (`q`)** — a global, **read-only** view of every active queue
    across all opted-in projects, each row showing the holder (+ elapsed) and
    the waiting line with positions ("1 of 2"); `⛔ held by live session` for a
    root-dir blocked by a live root session. Live on the existing ~2s refresh
    loop. **Content-gated**: it takes space only when there is an active queue
    anywhere or the selected project has configured resources, so a curious
    one-time toggle never leaves a permanent empty pane. Visibility persists
    globally in `~/.claude/session-explorer-ui.json`.
  - **Per-project setup (`s`)** — a resource list (add/edit/remove) and a
    **template-first editor** that reflows per `kind`: a `device`/`port`/`name`
    hides the path + protect inputs and runs in a worktree; a `root-dir` shows
    `protect` and a read-only canonical path (always the repo's main working
    tree). Templates cover the documented cases (bind-mounted stack, browser
    e2e, iOS simulator, shared DB, root-only `.env`, device/seat, custom).
  - **Test panel** — a guard-match tester (no side effects), an **rsync
    dry-run** that highlights deletions *and* surfaces the exclusive-or check
    (live-root block + dirty-root transition guard) and refuses when the source
    equals root, and a health probe. De-risks the destructive `sync` acquire
    before any real run.
  - **New-session dialog** — checking *Create git worktree* auto-fills the
    worktree name from a slug of the session name (manual edits stop the
    sync); the checkbox **defaults on** and a plain-root session warns when the
    project has a `root-dir` resource.
  - **Best-effort out-of-lease detection toast** — a debounced, weak signal
    that the shared root changed while no lease and no live root session held
    it. Honest about its limits (catches creates/deletes/renames, misses
    in-place writes); never enforcement.
  - **Offline `?` help** and a copyable guide link, plus the full
    `docs/queue-guide.md` user guide (when-NOT-to-use first, then the
    `--delete`/`protect` rules and template catalog).

### Changed
- **`q` now toggles the Queues pane and `x` exits** (quit moved off `q`). The
  only added footer key is `q`; `s`/`a`/`e`/`Del` are pane-local, and `x` is
  *only* Exit — never a destructive action.

## 1.12.1

### Fixed
- **Ghost project nodes and spurious parent-prefixed labels from legacy
  folder-store keys.** The registered `SessionStart` hook can be an *older
  installed plugin copy* than the TUI being run, and a pre-v1.11.5 hook re-adds
  **basename** folder-store keys (e.g. `"magento-os": ["planning"]`) after the
  store was already migrated to root keys. The tree treated such a bare key as
  its own repo root, so the basename looked contested: the real repo got a
  spurious parent prefix (`RoyalUnibrew/magento-os`) while a ghost
  `magento-os (0)` node rendered its folders — and F5 couldn't fix it (reindex
  rewrites the index, not the store; the re-key was one-shot and version-gated).
  Two defenses now make the explorer immune regardless of what's in the store:
  `build_nested_tree` **folds** any bare (no-`/`) store key into every session
  root sharing that basename at render time, and `migrate_folder_store_keys` is
  **self-healing** — a v2 store is re-checked on every CLI entry and bare keys
  that resolve to a session root are re-keyed (the file is rewritten only when
  something actually changed). Bare keys that resolve to nothing
  (empty-folder-only projects, `(unfiled)`) still render as their own nodes.

## 1.12.0

### Added
- **Reversible worktree cleanup — reclaim the disk that git worktrees eat.**
  Git worktrees (`<repo>/.claude/worktrees/<name>`) used to pile up: the
  explorer's recreate-on-resume path rebuilds them with raw `git worktree add`,
  so Claude (which only offers native cleanup from the `-w`-creating process)
  never prompts to remove them, and opt-in retention's `cleanupPeriodDays =
  36500` disables Claude's own age-based sweep too. The explorer now owns
  cleanup, through one non-destructive primitive (`bin/_pkg/worktree.py`):
  `git worktree remove` **without `--force`** (git refuses any dirty or
  untracked tree — the safety floor) and the `worktree-<name>` branch is never
  deleted. Because a deleted worktree is rebuilt on resume, removing a directory
  is reversible — committed work and the transcript always survive. Three ways
  to trigger it:
  - **`w`** removes the selected worktree session's directory after a confirm
    (showing its on-disk size); refuses while the session is live/running/docked,
    and flips the indicator to `dark_red` in place.
  - **An on-exit offer** when a docked worktree session ends clean — asked once
    per session (a cancel won't re-nag; press `w` to retry).
  - **`--gc` pruning** of idle (dir untouched > 14 days), clean, non-live
    worktrees — including those of *kept* sessions, since the transcript and
    branch survive and resume rebuilds. Runs in the same `--gc` pass, honours
    `--dry-run`, and never mutates the index.
- **The preview pane shows a worktree's on-disk size** (`du -sh`, cached per
  session so the refresh timer never re-stats).

## 1.11.5

### Fixed
- **Sessions from different repos that share a name no longer collapse into one
  tree node.** Working across several checkouts named `magento2` (one per
  organization) previously merged them all under a single `magento2` project,
  because the grouping key was the repo *basename*. Grouping — and the folder
  store — are now keyed by the repo **root path** (`project_path`, with any
  `/.claude/worktrees/<name>` suffix stripped), so distinct repos stay separate
  while a repo's worktrees still collapse under it. The displayed label remains
  the bare basename, and is prefixed with the **minimal distinguishing ancestor
  path only on collision**: `acme/magento2` when the immediate parent suffices,
  `work/…/magento2` when a higher ancestor is needed (`tree_model.disambiguate`).
  A lone repo is unaffected. A one-shot, idempotent migration
  (`index.migrate_folder_store_keys`) re-keys any existing basename-keyed folder
  store to repo roots, mapping each key via the session index and copying into
  each root when a basename was shared.

## 1.11.4

### Fixed
- **The context-window `CTX %` is now model-aware and no longer jumps.**
  Previously the denominator was guessed at 200K and only promoted to 1M once a
  session's observed tokens *exceeded* 200K — so a 1M-context session climbed to
  ~99% and then visibly collapsed to ~20% the moment it crossed 200K, then
  climbed again. `index._context_window` now reads the window from the model id
  (`MODEL_WINDOWS`, prefix match): Opus 4.6/4.7/4.8 and Sonnet 4.6 map to 1M, so
  the percentage is correct from the first turn. This reflects that the 1M
  context window is now GA in Claude Code (no beta header since 2026-03-13) and
  is applied automatically on Max/Team/Enterprise + API plans; the `[1m]` alias
  suffix is stripped before the request, so it never reaches the transcript and
  can't be used as a signal. An overflow backstop still promotes to 1M for
  unmapped models that exceed their assumed window. Known trade-off: a session
  actually capped at 200K on a 1M-capable model (Pro plan without usage credits,
  or `CLAUDE_CODE_DISABLE_1M_CONTEXT=1`) is measured against 1M and under-reports
  fullness — the inverse of the old jump, affecting only non-1M users.

## 1.11.3

### Fixed
- **The worktree indicator now turns green the instant a deleted worktree is
  recreated on resume**, instead of staying red until a manual rescan.
  Confirming the recreate prompt repaints that row in place via
  `_set_worktree_state`.
- **An empty worktree directory now counts as "dead", not "live".**
  `_worktree_state` previously called any existing dir "live" (so a bare dir
  left by an earlier failed resume showed a misleading green `⎇`); it now agrees
  with `_dead_worktree_repo` that an empty worktree dir is dead — keeping the
  indicator and the resume prompt consistent.

## 1.11.2

### Fixed
- **Resuming a deleted-worktree session now recreates the git worktree**, not an
  empty directory. Confirming the dead-worktree prompt runs `git worktree prune`
  then `git worktree add` on the `worktree-<leaf>` branch that `claude -w` uses —
  reattaching to that branch if it survived (preserving the work), otherwise
  creating it fresh from `HEAD` — so the session resumes in a real working tree.
  An empty directory left by a prior resume is also detected as "dead" and
  recreated, so a session whose worktree dir exists but is empty no longer
  silently resumes into a broken cwd. If git can't recreate the worktree, it
  falls back to a bare directory so `claude --resume` can still locate the
  transcript. The confirm prompt now reads "Recreate the worktree and resume?".

## 1.11.1

### Changed
- **Deleted-worktree glyph is now `dark_red`** instead of bright `red`, so the
  red `⎇` matches the muted darkness of the live-worktree `dark_green` `⎇`.
  Purely cosmetic — no behavior change.

## 1.11.0

### Added
- **Worktree indicator column.** A narrow column between the session name and
  its age shows a `⎇` glyph for sessions running in a git worktree
  (`<repo>/.claude/worktrees/<name>`): **dark-green** when the worktree
  directory still exists, **red** when it was deleted. Normal "root" checkouts
  stay blank. Deliberately a separate column from the left-edge live-session
  glyph so the two are never confused. The directory check runs once at
  tree-build time and is cached, so a worktree deleted while the TUI is open
  turns red on the next rescan.

## 1.10.0

### Added
- **`F2` renames** the selected node, aliased to `r` (conventional system
  rename key).
- **Blank-name temporary sessions.** Leaving the name empty on `c` starts a
  throwaway *unnamed* Claude session (launch omits `-n`, no index seeding). It
  stays hidden by default and is reaped by the existing `--gc` — no new deletion
  mechanism.
- **Select-the-new-session on create.** After `c`, the tree cursor jumps to the
  new session's row once it appears (immediately for a named session; on the
  next live poll for an unnamed one).
- **`z` collapse-to-roots.** Collapse the tree to project roots and drill into
  the one you want; the drill-down sticks across tree rebuilds within the session.

### Changed
- **`Tab` cycles three view modes**, replacing the old `u` toggle: **named +
  active** (default) → **active only** (just the live `●` sessions) → **all
  incl. unnamed** → back. `Tab` is suppressed while the `/` filter input is
  focused.

## 1.9.1

### Fixed
- **Explorer renames no longer revert.** A live Claude session re-writes its
  in-memory `custom-title` roughly once per turn, so renaming a *running*
  session was overwritten on Claude's next turn (names are read "last
  `custom-title` wins"). The index is now authoritative for explorer renames:
  `index.set_name` records superseded titles in a new `name_shadows[]` field,
  and `record_session` adopts the JSONL's last title only when it is **not**
  shadowed. All three rename paths (rename, folder-cascade, move) route through
  `set_name`. Backward compatible — sessions never renamed via the explorer have
  no shadows, so last-wins is unchanged. Already-reverted sessions self-heal on
  the next explorer rename.

## 1.9.0

### Added
- **macOS Dock launcher (`session-explorer install-app`).** Builds a clickable
  `~/Applications/Session Explorer.app` with the explorer icon and pins it to the
  Dock. The bundled launcher repairs `PATH` so it opens **with tmux**, and
  resolves the binary at run time so it survives plugin updates. `uninstall`
  removes the app and unpins it. The build is hand-rolled (no Automator), which
  avoids the `CFBundleIconName`/`Assets.car` icon-override and stripped-`PATH`
  traps of an Automator applet.

## 1.8.0

### Added
- **Subscription usage bar in the tmux status line (`g`).** Renders the same
  5-hour "Current session" percentage as Claude Code's `/usage` —
  `[████░░░░] 31% ↺1:30am` — in the (previously empty) `status-left`. Off by
  default, toggled with `g` and persisted; enabling fires an immediate probe
  then refreshes every 5 minutes. The %/reset live only in Anthropic's response
  headers (no local cache, no `claude usage` subcommand), so a hidden throwaway
  `claude` is driven through `/usage` on the dedicated `-L session-explorer`
  server and the panel is `capture-pane`d and parsed. The probe leaves no trace
  (both hooks bail out for it, its transcript is cleaned up each run) and
  degrades silently (not logged in / no tmux / parse miss → bar unchanged).

## 1.7.0

### Changed
- **Split-pane resume replaces window-flipping.** The explorer stays in the left
  pane and the active Claude session docks in the right pane, side by side.
  `Enter` docks a session and focuses it (entering another swaps it in, the
  previous keeps running in the background); double-click == Enter. **F9**
  toggles focus between panes (mouse-click also focuses); **F12** zooms the
  focused pane fullscreen and back. Navigating the tree cursor-follows: landing
  on a running session of ours docks it without stealing focus, landing on a
  stopped/peek-only session or folder closes the pane (debounced ~0.2s). The
  tree is the only session switcher — no window-tab status bar — and a
  persistent `F9 ⇄ switch · F12 ⤢ full` hint lives in the tmux status line so it
  survives the zoomed-fullscreen case.

## 1.6.0

### Added
- **Create new sessions from the explorer (`c`).** A `c` on a project or folder
  node creates a new Claude session — naming it directly and optionally spinning
  up a git worktree — without leaving the explorer. A modal collects the name
  (prefilled with the folder prefix so a slash-path nests it), the working
  directory (derived from the project's most-recently-active session, worktree
  suffix stripped to the repo root; editable), and an optional git worktree.
  Launches `claude --session-id <uuid> -n <name> [-w [<wt>]]` — Claude writes
  the `custom-title` and owns all worktree/branch creation. Under tmux it starts
  as a sibling window; without tmux it falls back to `execvp`. Creation seeds
  `name_cached` immediately and `record_session` preserves a known name when the
  transcript yields none, so a just-created session never flickers as
  `(unnamed)`.

## 1.5.0

### Added
- **tmux-backed multi-session interaction.** The explorer now runs as window 0
  of a dedicated `tmux -L session-explorer` server and stays alive while you
  work. `Enter` on a stopped session starts it and switches you straight in;
  `Enter` on a running session flips in to interact. `space` shows a live
  snapshot of the selected session in the preview pane — `capture-pane` for
  our tmux windows, transcript-tail for sessions running elsewhere. Switching
  back uses clickable status-bar tabs (primary) or F12 (keyboard fallback).
  The status bar shows each session's human name, not its raw id, and shows a
  `F12 → explorer` hint while you're inside a session.
- **Context-aware Enter.** Stopped → start the session and switch into it
  (single keypress); running → flip in; live-elsewhere (another terminal holds
  the transcript) → refuse with a warning and offer peek-only, preventing
  duplicate `claude --resume` processes on one JSONL.
- **Accessibility-aware live glyphs.** When tmux-hosted, the tree distinguishes
  sessions running in *our* tmux (solid green `●` — press Enter to jump in) from
  sessions running in a separate terminal (hollow green `○` — peek-only). All
  live glyphs are green for visibility; the shape carries the distinction.
- **Quit-guard.** `q` with live sessions prompts: `[s]` shut down all and quit
  (`tmux kill-server`), `[b]` leave running in the background (sets persist-flag
  then detaches), or `[c]` cancel. Zero live sessions quit cleanly with no
  prompt.
- **Abrupt-close sentinel (Option C).** A `client-detached` hook in the
  generated config kills the server on any unintentional detach (red button,
  `Cmd+W`). Only the deliberate `[b]` leave-running path sets the persist-flag
  beforehand, preventing orphaned sessions.
- **Optional consented tmux install.** First launch without tmux shows a
  one-time yes/no prompt; **yes** shows the install command for the detected
  package manager (`brew`, `apt-get`, `dnf`, `pacman`, …) to run yourself,
  **no** writes a marker so it is not re-nagged. The plugin only shows the
  command — no binary bundling, no silent sudo.
- **`execvp` fallback.** Without tmux (absent, too old, or declined), resume
  behaves exactly as before (process-replace the explorer with `claude
  --resume`). No regression for non-tmux users.

## 1.4.0

### Added
- `r` (rename) and `m` (move) now work on **folder** nodes, not just sessions.
  Renaming a folder renames its last segment in place; moving re-parents the
  whole subtree under a chosen path (or `(ungroup)` to top level). Because a
  folder is just the prefix shared by the session names under it, both cascade:
  every contained session is rewritten (a `custom-title` event appended to each
  JSONL, all `name_cached` updates in one index write) and matching folder-store
  entries are re-prefixed in one pass, so empty subfolders move too. The cascade
  is gated behind a confirmation that names the affected session count.
  Segment-wise prefix matching means renaming `team/planning` never touches a
  sibling `team/planning-extra`; re-parenting a folder into its own subtree is
  rejected; renaming/moving onto an existing path merges into it.

## 1.3.0

### Changed
- The `F5` rescan progress now shows in a centered modal panel (the same
  `_PanelScreen` styling as the rename / move / new-folder / delete / notes
  dialogs) overlaid on the dimmed tree, instead of blanking the tree pane to a
  full-screen black panel. This completes the 1.2.0 dialog restyle, which had
  missed the rescan view because it was drawn inline rather than as a modal.

## 1.2.0

### Added
- Live sessions' rows now refresh from their transcript about every 2s, so a
  freshly-started session's first prompt, message count, tokens, and context %
  fill in and tick up live (no manual F5). Persisted to the index, off the UI
  thread; only live sessions are re-read.
- README + in-app help now document the live-session glyphs, with a new
  screenshot; a dev-only `scripts/gen_screenshots.py` regenerates the images.

### Changed
- The rename / move / new-folder / delete / notes dialogs are now centered
  overlays on a dimmed backdrop (matching the help screen) instead of
  full-screen black panels.

## 1.1.0

### Added
- **Live-session indicator.** The TUI now shows which sessions are running:
  an animated green spinner for sessions actively working, a dim `○` for
  sessions open but idle, and nothing for inactive ones; the subtitle shows
  `● N active`. Scales to multiple concurrent sessions.
- New lifecycle hooks (`UserPromptSubmit`, `Stop`, `Notification`/`idle_prompt`,
  `SessionEnd`, plus a second `SessionStart` command) feed a volatile registry
  at `~/.claude/session-explorer-live.json` via `session-explorer live`.
- Liveness is crash-safe: a session is live iff its recorded Claude PID is
  alive (`kill -0`), with a 24h TTL backstop; dead sessions are pruned on poll.
  `SessionEnd` removal is best-effort only.
- Live sessions are surfaced in the tree even when unnamed (an exception to the
  hide-unnamed default), so a running agent you haven't named is still visible.

### Changed
- `install.sh`/`uninstall.sh` now register/remove the new lifecycle hooks. This
  is install-time only and independent of retention — `cleanupPeriodDays` is
  untouched.

## 1.0.0

First release prepared for the community marketplace.

### Added
- Textual TUI: tree view grouped by project and `/`-folders, arrow-key
  navigation, expand/collapse (`←`/`→`), rename, move, delete, notes, preview
  pane, live filter (`/`), rescan (`F5`), and in-TUI help (`h`) showing the
  version and repo link.
- Resume (`Enter`) via `claude --resume=<id>`; falls back to recreating a
  deleted git worktree's directory (with confirmation) so its session still
  resumes.
- Delete empty folders with `d` (refuses if the folder still contains sessions).
- Model-aware context-window percentage (reads `message.model`; promotes to a
  1M window when usage exceeds 200K) and a Model + full project Path field in
  the preview pane.
- `session-explorer index --gc [--dry-run] [--retention-days N]` — retention GC
  of old **unnamed** sessions, with a live-session guard.
- `session-explorer uninstall` and `uninstall.sh` teardown.
- macOS, Linux, and WSL terminal launchers (native Windows is out of scope).

### Changed
- **Retention is now opt-in.** The plugin no longer modifies your Claude Code
  settings automatically. The first time you open the explorer it asks whether
  to manage retention; only then is `cleanupPeriodDays` backed up and set to
  `36500`, and the once-daily background GC enabled. Declining leaves Claude's
  native cleanup in charge.

### Tested
- pytest + a focused bats suite (install/uninstall/hook), run in CI on
  ubuntu + macos across Python 3.11–3.13.

### License
- MIT.
