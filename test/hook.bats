#!/usr/bin/env bats
# Shell-level tests for hooks/session-start.sh — first-run setup + the throttled
# gc auto-trigger. pytest also covers this; these assert the same contract in a
# pure-bash harness (the form the hook actually runs in).

setup() {
  REPO="$(cd "$BATS_TEST_DIRNAME/.." && pwd)"
  TMP="$(mktemp -d)"
  export HOME="$TMP"
  export CLAUDE_PLUGIN_ROOT="$REPO"   # so the hook resolves the real CLI
  PAYLOAD='{"session_id":"01HOOK","transcript_path":"/tmp/x.jsonl","cwd":"/tmp"}'
}

teardown() {
  # Tolerant: the hook's detached gc child may still be writing under $HOME=$TMP.
  [ -n "$TMP" ] && rm -rf "$TMP" 2>/dev/null || true
}

run_hook() {  # run_hook  (reads $PAYLOAD on stdin)
  printf '%s' "$PAYLOAD" | bash "$REPO/hooks/session-start.sh"
}

@test "hook exits 0 and never blocks startup" {
  run run_hook
  [ "$status" -eq 0 ]
}

@test "hook never modifies settings.json (retention is opt-in)" {
  mkdir -p "$HOME/.claude"
  echo '{"cleanupPeriodDays": 21}' > "$HOME/.claude/settings.json"
  run run_hook
  [ "$status" -eq 0 ]
  [ ! -f "$HOME/.claude/.session-explorer.backup" ]
  run python3 -c "import json; print(json.load(open('$HOME/.claude/settings.json'))['cleanupPeriodDays'])"
  [ "$output" = "21" ]   # untouched
}

@test "hook writes the active-session pointer" {
  run run_hook
  [ "$status" -eq 0 ]
  [ "$(cat "$HOME/.claude/.session-explorer.current")" = "01HOOK" ]
}

@test "hook does not gc until retention is enabled" {
  run run_hook
  [ "$status" -eq 0 ]
  [ ! -f "$HOME/.claude/.session-explorer.gc" ]
}

@test "hook fires gc on first run and stamps the throttle file" {
  mkdir -p "$HOME/.claude"
  echo "30" > "$HOME/.claude/.session-explorer.backup"   # retention opted in
  run run_hook
  [ "$status" -eq 0 ]
  [ -f "$HOME/.claude/.session-explorer.gc" ]
  # gc is detached; poll the log for its output (generous for cold CI runners).
  for _ in $(seq 1 200); do
    grep -q "Removed" "$HOME/.claude/session-explorer.log" 2>/dev/null && break
    sleep 0.05
  done
  grep -q "Removed" "$HOME/.claude/session-explorer.log"
}

@test "hook throttles gc within 24h (recent stamp left untouched)" {
  mkdir -p "$HOME/.claude"
  echo "30" > "$HOME/.claude/.session-explorer.backup"   # retention opted in
  stamp="$HOME/.claude/.session-explorer.gc"
  : > "$stamp"
  # Backdate 1 hour and read mtime via python3 (guaranteed present) so the test
  # doesn't depend on BSD-vs-GNU `date`/`stat` flag differences — the macOS-only
  # `date -v` / `stat -f` form silently misbehaved on the Linux CI runner.
  python3 -c "import os,time; t=time.time()-3600; os.utime('$stamp',(t,t))"
  before="$(python3 -c "import os; print(int(os.path.getmtime('$stamp')))")"
  run run_hook
  [ "$status" -eq 0 ]
  after="$(python3 -c "import os; print(int(os.path.getmtime('$stamp')))")"
  [ "$before" = "$after" ]   # not refreshed -> gc did not fire
  sleep 0.3
  ! grep -q "Removed" "$HOME/.claude/session-explorer.log" 2>/dev/null
}

# --- hooks/session-live.sh: lifecycle dispatcher for the live-session registry ---

@test "session-live.sh forwards SessionStart with pid to the CLI" {
  STUB="$BATS_TEST_TMPDIR/cli-args"
  cat > "$BATS_TEST_TMPDIR/session-explorer" <<EOF
#!/usr/bin/env bash
echo "\$@" >> "$STUB"
EOF
  chmod +x "$BATS_TEST_TMPDIR/session-explorer"
  export PATH="$BATS_TEST_TMPDIR:$PATH"
  # Don't let the marketplace CLI resolution win over the PATH stub.
  unset CLAUDE_PLUGIN_ROOT

  echo '{"hook_event_name":"SessionStart","session_id":"s9","transcript_path":"/t/s9.jsonl","cwd":"/repo"}' \
    | "$REPO/hooks/session-live.sh"
  # The CLI call is backgrounded; poll until it has written (generous for CI).
  for _ in $(seq 1 200); do [ -s "$STUB" ] && break; sleep 0.05; done

  run cat "$STUB"
  [[ "$output" == *"live --event SessionStart"* ]]
  [[ "$output" == *"--sid s9"* ]]
  [[ "$output" == *"--transcript /t/s9.jsonl"* ]]
  [[ "$output" == *"--cwd /repo"* ]]
  [[ "$output" == *"--pid "* ]]
}

@test "session-live.sh does not send --pid for non-SessionStart events" {
  STUB="$BATS_TEST_TMPDIR/cli-args"
  cat > "$BATS_TEST_TMPDIR/session-explorer" <<EOF
#!/usr/bin/env bash
echo "\$@" >> "$STUB"
EOF
  chmod +x "$BATS_TEST_TMPDIR/session-explorer"
  export PATH="$BATS_TEST_TMPDIR:$PATH"
  unset CLAUDE_PLUGIN_ROOT

  echo '{"hook_event_name":"Stop","session_id":"s9","transcript_path":"/t/s9.jsonl","cwd":"/repo"}' \
    | "$REPO/hooks/session-live.sh"
  for _ in $(seq 1 200); do [ -s "$STUB" ] && break; sleep 0.05; done

  run cat "$STUB"
  [[ "$output" == *"live --event Stop"* ]]
  [[ "$output" != *"--pid"* ]]
}

@test "session-live.sh exits 0 even with empty stdin" {
  run bash -c "printf '' | bash '$REPO/hooks/session-live.sh'"
  [ "$status" -eq 0 ]
}

@test "session-start: probe sessions leave no trace" {
  export SESSION_EXPLORER_PROBE=1
  run bash -c 'printf "%s" "{\"session_id\":\"p1\",\"transcript_path\":\"/t/p1.jsonl\",\"cwd\":\"/c\"}" | bash "'"$REPO"'/hooks/session-start.sh"'
  [ "$status" -eq 0 ]
  [ ! -f "$HOME/.claude/.session-explorer.current" ]
  unset SESSION_EXPLORER_PROBE
}

@test "session-live: probe sessions leave no trace" {
  STUB="$BATS_TEST_TMPDIR/cli-args"
  cat > "$BATS_TEST_TMPDIR/session-explorer" <<EOF
#!/usr/bin/env bash
echo "\$@" >> "$STUB"
EOF
  chmod +x "$BATS_TEST_TMPDIR/session-explorer"
  export PATH="$BATS_TEST_TMPDIR:$PATH"
  unset CLAUDE_PLUGIN_ROOT
  export SESSION_EXPLORER_PROBE=1
  printf '%s' '{"hook_event_name":"SessionStart","session_id":"p2","transcript_path":"/t/p2.jsonl","cwd":"/repo"}' \
    | bash "$REPO/hooks/session-live.sh"
  sleep 0.3
  [ ! -f "$STUB" ]
  unset SESSION_EXPLORER_PROBE
}

# --- Phase 3: SessionStart additionalContext ---

# Opt a git repo into the queue with a managed worktree + overlay-shaped root resource.
optin_repo() {
  local repo="$1"
  git init -q "$repo"
  git -C "$repo" -c user.name=t -c user.email=t@t commit -q --allow-empty -m i
  git -C "$repo" worktree add -q "$repo/.claude/worktrees/wt1" -b wt1
  python3 - "$REPO" "$repo" "$HOME/.claude/session-explorer-queue-config.json" <<'PY'
import sys
sys.path.insert(0, sys.argv[1] + "/bin")
from _pkg import project_id, queue_config
repo, cfg = sys.argv[2], sys.argv[3]
pid = project_id.project_id(repo)
queue_config.add_resource(
    cfg, project_id=pid, display_path=repo, resource_id="root",
    resource={"kind": "root-dir", "path": repo,
              "run_in": "root", "acquire": "command", "release": "command",
              "command_acquire": "session-explorer queue-overlay in",
              "command_release": "session-explorer queue-overlay out"})
PY
}

@test "session-start emits additionalContext for an opted-in project" {
  mkdir -p "$HOME/.claude"
  REPO_DIR="$HOME/proj"
  optin_repo "$REPO_DIR"
  PAYLOAD="{\"session_id\":\"01CTX\",\"transcript_path\":\"$HOME/01CTX.jsonl\",\"cwd\":\"$REPO_DIR\"}"
  run bash -c "printf '%s' '$PAYLOAD' | bash '$REPO/hooks/session-start.sh'"
  [ "$status" -eq 0 ]
  echo "$output" | python3 -c "import json,sys; d=json.load(sys.stdin); assert d['hookSpecificOutput']['hookEventName']=='SessionStart'; assert 'queue-run' in d['hookSpecificOutput']['additionalContext']"
}

@test "session-start emits nothing on stdout for a non-opted-in project" {
  mkdir -p "$HOME/.claude"
  REPO_DIR="$HOME/plain"
  git init -q "$REPO_DIR"
  PAYLOAD="{\"session_id\":\"01PLN\",\"transcript_path\":\"$HOME/01PLN.jsonl\",\"cwd\":\"$REPO_DIR\"}"
  run bash -c "printf '%s' '$PAYLOAD' | bash '$REPO/hooks/session-start.sh'"
  [ "$status" -eq 0 ]
  [ -z "$(echo -n "$output" | tr -d '[:space:]')" ]
}

# --- Phase 3: PreToolUse command-guard ---

@test "pre-tool-use exits 0 and is silent on empty stdin" {
  run bash -c "printf '' | bash '$REPO/hooks/pre-tool-use.sh'"
  [ "$status" -eq 0 ]
  [ -z "$(echo -n "$output" | tr -d '[:space:]')" ]
}

@test "pre-tool-use denies a Bash command that mentions the shared root" {
  mkdir -p "$HOME/.claude"
  REPO_DIR="$HOME/proj"
  optin_repo "$REPO_DIR"
  WT="$REPO_DIR/.claude/worktrees/wt1"
  PAYLOAD="{\"tool_name\":\"Bash\",\"tool_input\":{\"command\":\"cp x $REPO_DIR/x\"},\"cwd\":\"$WT\",\"session_id\":\"S1\"}"
  run bash -c "printf '%s' '$PAYLOAD' | bash '$REPO/hooks/pre-tool-use.sh'"
  [ "$status" -eq 0 ]
  echo "$output" | python3 -c "import json,sys; d=json.load(sys.stdin); h=d['hookSpecificOutput']; assert h['permissionDecision']=='deny'; assert 'queue-run --resource root --' in h['permissionDecisionReason']"
}

@test "pre-tool-use denies an Edit into the shared root" {
  mkdir -p "$HOME/.claude"
  REPO_DIR="$HOME/proj"
  optin_repo "$REPO_DIR"
  WT="$REPO_DIR/.claude/worktrees/wt1"
  PAYLOAD="{\"tool_name\":\"Edit\",\"tool_input\":{\"file_path\":\"$REPO_DIR/app.php\"},\"cwd\":\"$WT\",\"session_id\":\"S1\"}"
  run bash -c "printf '%s' '$PAYLOAD' | bash '$REPO/hooks/pre-tool-use.sh'"
  [ "$status" -eq 0 ]
  echo "$output" | python3 -c "import json,sys; d=json.load(sys.stdin); assert d['hookSpecificOutput']['permissionDecision']=='deny'"
}

@test "pre-tool-use is silent for an innocent worktree command" {
  mkdir -p "$HOME/.claude"
  REPO_DIR="$HOME/proj"
  optin_repo "$REPO_DIR"
  WT="$REPO_DIR/.claude/worktrees/wt1"
  PAYLOAD="{\"tool_name\":\"Bash\",\"tool_input\":{\"command\":\"phpunit -c app\"},\"cwd\":\"$WT\",\"session_id\":\"S1\"}"
  run bash -c "printf '%s' '$PAYLOAD' | bash '$REPO/hooks/pre-tool-use.sh'"
  [ "$status" -eq 0 ]
  [ -z "$(echo -n "$output" | tr -d '[:space:]')" ]
}

@test "summariser sessions leave no trace (SESSION_EXPLORER_SUMMARIZER guard)" {
  SESSION_EXPLORER_SUMMARIZER=1 run run_hook
  [ "$status" -eq 0 ]
  [ ! -f "$HOME/.claude/.session-explorer.current" ]
}

@test "session-live.sh forwards the notification type as --kind" {
  STUB="$BATS_TEST_TMPDIR/cli-args"
  cat > "$BATS_TEST_TMPDIR/session-explorer" <<EOF2
#!/usr/bin/env bash
echo "\$@" >> "$STUB"
EOF2
  chmod +x "$BATS_TEST_TMPDIR/session-explorer"
  export PATH="$BATS_TEST_TMPDIR:$PATH"
  unset CLAUDE_PLUGIN_ROOT

  echo '{"hook_event_name":"Notification","notification_type":"permission_prompt","session_id":"s9","transcript_path":"/t/s9.jsonl","cwd":"/repo"}' \
    | "$REPO/hooks/session-live.sh"
  for _ in $(seq 1 200); do [ -s "$STUB" ] && break; sleep 0.05; done

  run cat "$STUB"
  [[ "$output" == *"live --event Notification"* ]]
  [[ "$output" == *"--kind permission_prompt"* ]]
}
