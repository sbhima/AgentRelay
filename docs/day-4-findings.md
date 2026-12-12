# Day 4 findings — 2026-12-03

## Delivered

- Persisted wall-clock budget (seven days by default, starting on first run), including
  quota waits and restarts; separate 30-minute invocation and five-minute check timeouts.
- Subprocess-group cleanup on normal exit, timeout, Ctrl-C, and SIGTERM. Child output
  is read with a timeout even when no new events arrive; prompts use a file rather
  than a potentially blocked stdin pipe.
- Per-invocation process locks, inherited by the child, and durable result receipts.
  Restart accepts a completed receipt only when the lock is free and session matches.
  Active locks block duplicates; missing receipts do not authorize replay.
- Journaled checkpoint intent (parent, tree, exact message). A crash after commit but
  before state update can recognize the matching commit instead of making another.
- Verification intent/result reconciliation: reuse completed checks; stop on uncertain
  interrupted checks rather than rerun arbitrary commands.
- Explicit protected-path globs veto changes before checkpoint/host verification;
  three identical verifier failures in consecutive cycles escalate.
- Append-only phase/terminal audit log and deduplicated local macOS notification
  requests. No remote messaging or credentials in notification text.
- launchd plist export with absolute executable paths, RunAtLoad, 60-second intervals,
  stdout/stderr paths, and no unconditional KeepAlive loop.
- Read-only session metadata inventory for Day 6 compatibility work.

## Validation

All 72 regression and hardening tests pass with
`python3 -m unittest discover -s tests -q`. Python compilation and CLI help checks
also pass. New tests cover time caps before launch
and during waits, silent hung subprocesses, receipt recovery, active locks, incomplete
streams, checkpoint reconciliation, unrelated commits, protected paths, repeated
failures, interrupted verification, notification argument handling/deduplication,
plist structure, and metadata-only session discovery.

A process-level restart test starts a fake Codex CLI, waits for a saved quota wait,
sends SIGTERM to the orchestrator, and launches a new orchestrator process. It verifies
that the same worker UUID resumes exactly once and the worker/reviewer loop completes.
This simulates process restart; the machine was not rebooted.

All limit injections and new model invocations in this milestone's tests use local
fixtures. No paid Codex requests were made during Day 4.

## launchd smoke evidence

The generated plist passes `plutil -lint`. An initial sandboxed bootstrap failed;
bootstrap outside the tool sandbox successfully registered the temporary job.

- Running from this Desktop checkout loaded the job, but it stayed running without
  logs or a completion receipt during the 12-second observation. It was unloaded.
- Copying the Python package and a completed-loop state to a temporary `/private/tmp`
  directory produced a successful real launchd run: one run, exit code 0, completion
  receipt written, no stderr. It was then unloaded successfully.

The completed-loop state makes this a harmless service lifecycle check with no model
work. Both test jobs were removed from launchd; no persistent service was installed.
The temporary artifacts were retained for inspection. The location-dependent result
suggests a protected-folder/privacy constraint, but the exact OS cause was not proven.
Do not claim this Desktop checkout is ready for unattended launchd execution. Follow
README setup instructions using stable service-accessible paths and validate the actual
job before relying on it. Automatic loading after a physical reboot/login was not tested.

## Desktop / VS Code investigation

Installed CLI remains `0.171.0-alpha.13.2`. Local help supports explicit session ID
resume, JSON/schema output, and `--all` for discovery across working directories.
The runtime continues to avoid `--last` and does not use `--all` for execution.

Metadata inspection of the configured local rollout store found:

- 4 `source: vscode`, `originator: codex_vscode` sessions.
- 3 `source: exec`, `originator: codex_vscode` sessions.
- 9 guardian subagent records.
- No desktop-origin session in this inspected store.

Counts describe the inspected snapshot, not every client/store on the machine.
`originator` alone does not distinguish the client's execution surface; use `source`
as additional evidence. CLI-origin sessions can have a VS Code originator.
The `session-scan` command deliberately reports ownership as unknown.

Day 6 blockers: establish authoritative idle/ownership state, locate a desktop-created
session, test explicit-ID CLI continuation separately for each origin, verify permission
preservation, and observe where updated results appear in each UI. No external session
was resumed or messaged during this investigation.

## Remaining limits

Path vetoes are post-worker/pre-verifier checks, not prevention of all risky commands.
The existing Codex sandbox and approval policy constrain worker execution; arbitrary
host verification commands still require trusted goals and repositories. Notifications
are delivery requests; OS settings govern whether they are displayed.
A hard crash without a durable result stops for inspection. The system does not guess
whether partial external side effects succeeded or kill processes by stale PID.
The live weekly-limit message format remains unverified, and full client integration
is still Day 6 scope.
