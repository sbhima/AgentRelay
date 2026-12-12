# AgentRelay

AgentRelay runs Codex coding tasks, waits through recognized usage limits, and resumes the same session after reset. A separate reviewer and local verification commands check the result before the loop reports completion. Requires Python 3.11+ and an authenticated
Codex CLI on PATH. No runtime Python dependencies.

## Install and first run

Use the [setup and recovery guide](docs/setup-and-recovery.md) for installation,
an offline end-to-end demo, real-goal setup, troubleshooting, and release validation.
The offline demo makes no model calls; real worker/reviewer runs consume Codex quota.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/python scripts/demo.py --output /private/tmp/agent-loop-demo-1
```

## Current scope

Days 1–5 implement goal parsing, atomic state, per-run locking, usage-limit recovery,
and a worker/reviewer loop with isolated Git worktrees and deterministic verification.
A loop completes only when a separate reviewer says done and the verification commands
pass. Cycle caps, high-risk escalation, and reviewer quota recovery are included.
Time caps, bounded restart reconciliation, local notifications, audit logs, and launchd
configuration export are implemented. Desktop/extension adoption remains Day 6 work. The single-turn commands remain available for debugging. Fresh structured usage snapshots
can also trigger checkpoint-based handoffs; see the setup guide for thresholds and limits.

## Single-turn commands

The planned six-day roadmap includes **Day 6: Codex desktop app and VS Code
extension support**, reflecting the user's primary workflows. Day 4 includes an
early compatibility investigation. Day 6 targets selecting existing sessions and
continuing them safely through the CLI; direct resumption inside the original UI
will be evaluated separately. Neither surface is supported by the current CLI-only
tests. See [the delivery schedule](codex-agent-loop-design.md#delivery-schedule-days-16).

From this directory:

```sh
python3 -m unittest discover -s tests -v
python3 -m agent_loop --run-dir .runs/demo init --goal examples/GOAL.md --timezone Asia/Kolkata
python3 -m agent_loop --run-dir .runs/demo status
python3 -m agent_loop --run-dir .runs/demo turn
python3 -m agent_loop --run-dir .runs/demo turn --prompt 'Summarize the previous test result.'
```

The `turn` commands make real Codex calls and consume account quota. Initialization
and status are local. `resume` can also make real Codex calls. The default sandbox is read-only; choose `init --sandbox
workspace-write` explicitly for a coding task. Approval policy is `never`: commands
that require expanded permissions cannot receive unattended human approval.
Codex's normal user configuration and authentication remain in use.

Use `--workspace /path/to/project` on `init` to set the worker directory and
`--codex /path/to/codex` on `turn` if the executable is not on PATH. Sandbox settings
are persisted with the run and explicitly supplied on continuation. No `--last`,
ephemeral session, trust-changing, or sandbox-bypass flags are used.

The CLI reads the documented subset of GOAL.md: Goal prose, Done when checkboxes,
and Verifier entries formatted as ``- command: `executable args` ``. Verifier
commands are tokenized as argument lists, not shell programs; shell operators
are not interpreted. Constraints and escalation sections remain in the full prompt.
These prose constraints are not yet enforced programmatically.

Each run directory contains `state.json`, a lock file, and numbered turn directories
with raw `events.jsonl`, `stderr.log`, and `final.txt`. Logs can contain task content;
`.runs/` is ignored by Git. The runner saves the session ID immediately upon receiving
`thread.started`. Atomic replacement protects the previous state if saving fails.

## Worker/reviewer loop

Use a clean Git repository with an existing commit and configured Git author identity.
Keep the run directory outside the source repository (neither directory may contain
the other). `loop-init` creates a dedicated branch/worktree and snapshots your goal;
it does not modify the source checkout's files or current branch.

```sh
python3 -m agent_loop --run-dir .runs/my-loop loop-init \
  --workspace /path/to/your-repository --goal /path/to/GOAL.md \
  --timezone Asia/Kolkata --max-cycles 30 --verifier-timeout 300
python3 -m agent_loop --run-dir .runs/my-loop run
python3 -m agent_loop --run-dir .runs/my-loop status
```

`loop-init` is local; `run` makes real worker and reviewer Codex calls. The worker
uses workspace-write permissions in the worktree; each cycle's reviewer starts a
fresh read-only session. Both use approval policy `never`. Reviewer JSON is requested
with `--output-schema` and independently validated; invalid responses are retried
once in that reviewer session before escalation.

Each cycle runs worker → local Git checkpoint → verifier commands → reviewer.
Verification runs before review so the reviewer receives current test evidence.
A reviewer `done` with failed checks sends failure details back to the same worker.
`continue` supplies the worker's next instruction. `escalate` or high risk stops the
loop. Completion requires `done` plus passing checks on the same clean checkpoint.
Changed HEAD, dirty files after verification/review, or a changed saved goal block
completion. Verification-generated files should be covered by the project's
`.gitignore`; unexpected untracked files stop the run for inspection.

Only run goals and repositories whose verification commands you trust: those commands
execute locally in the worktree, outside Codex's sandbox, as argv lists without a
shell. Each check has a timeout and saved output. The goal snapshot freezes command
selection, but repository scripts can still change; the reviewer must assess the diff.
Prose constraints and reviewer risk flags do not constitute a pre-execution policy
engine. Use the explicit protected-path vetoes below before verifier execution; these are not
a general sandbox for host commands.

Checkpoints are local commits on `agent-loop/<id>`. Git hooks and commit signing are
disabled for the orchestrator's checkpoint operations to avoid interactive or external
side effects. Nothing is merged, pushed, or cleaned up automatically. Keep the worktree
and branch for inspection. Inspect `loop.json` for their paths and the latest commit.

Runtime files include `loop.json`, the saved `GOAL.md`, `worker/`, and numbered
`cycle-0001/` directories containing verification logs and a private reviewer run.
The reviewer receives the final worker response, checkpoint diff, verification results,
and the last three decisions; it does not receive the worker's reasoning transcript.
Oversized review evidence stops the loop rather than silently omitting changes.

After interrupting a worker or reviewer **quota wait**, rerun the same `run` command.
It resumes that role's saved session and deadline. Do not use the single-turn `resume`
command or operate on the private worker/reviewer run directories independently.
Use `run --codex /path/to/codex` for a custom executable and `--no-caffeinate` to disable
wake prevention. `loop-init` accepts the same reset-buffer and retry-cap options as
single-turn initialization.

A terminal `done` run will not rerun; escalated, failed, or capped runs require
inspection. A durable child result or matching checkpoint commit intent can be reconciled after
a crash. An active process lock or missing receipt prevents uncertain replay.
Exit codes are 0 for verified completion, 1 for stopped/error, and 130 for Ctrl-C.

## Usage-limit recovery

When a terminal quota error contains a usable reset time, the CLI saves
`waiting_for_limit`, waits until reset plus 90 seconds, and resumes the saved session.
The default cap is five quota retries per requested turn, persisted across restarts.
Use `init --reset-buffer SECONDS --max-limit-retries COUNT` to configure these values.
The `turn` counter counts individual Codex launches, including quota retries.

After stopping or restarting the orchestrator **during a saved wait**, run:

```sh
python3 -m agent_loop --run-dir .runs/demo resume
```

`resume` reloads the existing deadline and session; it does not start a new task.
If the saved deadline is already past, it resumes immediately. Pass the same
`--codex` executable path again if you used a custom binary. `status` remains
available while another process holds the run lock. Ctrl-C during waiting preserves
that wait; Ctrl-C during execution marks the run failed.

The configured `--timezone` must match the timezone used by Codex's reset message.
For a clock-only message, the next occurrence of that clock time is used. Missing
timezone, ambiguous DST times, unrecognized dated/weekly text, missing session IDs,
or a newly reported reset already in the past cause `limit_paused`, with the reason
in state. No reset interval is invented. Absolute Unix-second and offset-aware ISO
reset timestamps support both short and weekly waits. A real weekly message fixture
has not yet been captured; see the evidence report.

On macOS, `caffeinate -i` is used during waits when available. Use `--no-caffeinate`
on `turn` or `resume` to disable it. This does not prevent laptop lid sleep or start
the program after reboot. Restart it with `resume`, or configure launchd for loop runs as described below.

A `limit_paused` or `failed` run requires investigation of state and logs; no automatic
recovery is attempted. Do not change its phase to `ready` blindly. A crash during a
worker execution leaves `running`; recovery accepts a durable result only after its
process lock is free. Missing results require inspection rather than replay.

The per-run lock prevents concurrent
CLI invocations for the same run, but not separate run directories targeting the
same workspace. Codex calls default to a 30-minute timeout; verifier checks default to five minutes.
Separate loops have separate worktrees, but manually targeting the same workspace
with single-turn runs still requires coordination.

See [Day 1 findings](docs/day-1-findings.md), [Day 2 findings](docs/day-2-findings.md),
[Day 3 findings](docs/day-3-findings.md), [Day 4 findings](docs/day-4-findings.md),
and [Day 5 findings](docs/day-5-findings.md)
for evidence and remaining assumptions.


## Day 4 controls

`loop-init` accepts:

- `--max-wall-seconds 604800`: total seven-day budget starting at the first `run`,
  persisted across restarts and including quota waits.
- `--turn-timeout 1800`: maximum duration of each Codex invocation.
- `--protect-path 'infra/**'`: repeatable repository-relative globs. A matching changed
  file escalates before checkpointing or host verifier execution. This detects worker
  changes after they happen; it does not prevent those edits or arbitrary shell effects.
- `--no-notifications`: disable local macOS notification requests. Terminal transitions
  otherwise request one notification and record the outcome; macOS controls visibility.

Three consecutive identical verifier failures escalate before a fourth worker cycle.
Non-quota invocation errors stop immediately. Audit transitions are appended to
`audit.jsonl`, while `notification.json` deduplicates terminal notification requests.
No email or messaging service is used. A failed notification is recorded, not evidence
that the user saw it.

SIGTERM/Ctrl-C during a quota wait preserves the wait. During execution, the runner
terminates its subprocess group. A hard-killed parent may leave a child holding the
inherited process lock; recovery refuses a second launch. It never kills an unknown
PID or infers success from a partial JSON stream. Once the process is stopped, only a
matching durable `result.json` can be accepted. Otherwise inspect and reconcile the
work manually. A verification intent without a result similarly stops, since arbitrary
verification commands may have side effects. Completed verification receipts are reused.

## launchd setup for a loop

Export configuration for an already initialized loop:

```sh
python3 -m agent_loop --run-dir /absolute/path/to/run service-export
```

The command prints a unique plist path. It **does not install or start the service**.
It captures absolute Python/Codex paths, the project directory, PATH, and CODEX_HOME;
credentials are not embedded. Keep those paths stable and regenerate after moving
or upgrading the environment. Export with `--codex /absolute/path/to/codex` if needed.

For persistence at login, copy that plist to `~/Library/LaunchAgents/` with the same
filename, then load it using `launchctl bootstrap gui/<your-uid> <installed-plist>`.
Find your numeric uid with `id -u`. Stop/unload it using
`launchctl bootout gui/<your-uid>/<Label>`, where Label is the plist filename without
`.plist`. Remove the installed plist if you do not want it loaded at future logins.
This is a per-user login agent, not a system daemon that runs before login.

The job runs at load and checks every 60 seconds; a running instance is not duplicated.
Terminal states do no further model work. The run lock also blocks a simultaneous
manual invocation. Logs go to `launchd.stdout.log` and `launchd.stderr.log` in the run
directory. No perpetual KeepAlive restart loop is configured.

**Observed macOS limitation:** a temporary job running this Desktop-based checkout
loaded but did not produce a completion receipt within the test window. The same
completed-state smoke test from `/private/tmp` finished with exit code 0 and was unloaded.
A protected-folder/privacy restriction is a possible explanation, not a confirmed
OS diagnosis. Put the installed package, runtime data, and working repository in a
service-accessible location, and verify the actual job's output before relying on it.
`/private/tmp` was used only for a disposable smoke test, not as a persistent deployment.
An actual machine reboot and production goal under launchd have not been tested.

## Desktop and VS Code compatibility investigation

`python3 -m agent_loop session-scan` reads local session metadata only. It reports
session ID, source, originator, version, and `ownership: unknown`. It does not read
or print task contents, adopt sessions, send messages, or resume them. An optional
`--codex-home` selects a different local session store.

Desktop-origin sessions have now been tested independently. Creation metadata alone
still does not establish ownership; external sessions are never automatically adopted.

## Desktop continuation (source preview)

Select an exact desktop chat, snapshot its supported permissions, and continue it:

```sh
python3 -m agent_loop desktop-inspect --session-id <exact-uuid>
python3 -m agent_loop --run-dir /separate/runtime desktop-init \
  --session-id <exact-uuid> --goal /path/to/GOAL.md --timezone Asia/Kolkata
python3 -m agent_loop --run-dir /separate/runtime turn
```

This preview requires Codex CLI `0.173.0-alpha.4.1` and a supported managed permission
profile. It retains the same workspace and session, explicitly preserves filesystem
rules and restricted network access, and disables approval escalation. Native writer
conflicts stop in `desktop_busy`; release the desktop chat, then use `resume` explicitly.
Saved usage-limit waits also recover with `resume`. Do not open the chat during a handoff.

This is single-worker continuation with quota recovery. Full reviewer/checkpoint loop
adoption and VS Code support remain unfinished. See [desktop findings](docs/day-6-desktop-findings.md)
for tested behavior and constraints. Day 5 release artifacts do not include this preview.
