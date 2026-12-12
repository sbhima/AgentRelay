# Setup and recovery guide

## Install

Use macOS, Python 3.11 or newer, Git, and an authenticated Codex CLI for real runs.
The tested environment is Python 3.15 and Codex CLI 0.171.0-alpha.13.2. Other Python
versions and OSes have not been validated. No runtime Python dependencies are needed.
Do not place a long-running service's code, worktree, or state in a location the
service cannot access; the Desktop-location issue is documented in Day 4 findings.

From an extracted source release or this checkout:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/codex-agent-loop --help
codex --version
```

Installing from source may download setuptools for the build. With a supplied wheel,
installation can be offline:

```sh
.venv/bin/python -m pip install --no-index --no-deps /path/to/codex_agent_loop-0.1.0-py3-none-any.whl
```

Install Git and sign in to Codex using its normal authentication workflow before
running real goals. Never put credentials in GOAL.md, prompts, plist files, or logs.
The existing Codex configuration remains in effect. Installing this package does not
install Codex, change its login, connect desktop sessions, or start background jobs.

## Try the offline demo first

The source distribution includes a synthetic CLI and demo driver. With the package
installed into `.venv`, use a new output directory:

```sh
.venv/bin/python scripts/demo.py --output /private/tmp/agent-loop-demo-1
```

It creates an isolated Git repo and worktree, performs partial work, hits a synthetic
limit, terminates the orchestrator during its saved wait, restarts it, and resumes the
same worker. A deliberately premature reviewer `done` is rejected by the verifier.
A second cycle fixes the result, passes verification, and stops. Fresh synthetic usage
snapshots also exercise handoff writing. No Codex login or network connection is used.

Inspect `demo-result.json`, `calls.jsonl`, `before-restart.log`, `after-restart.log`,
and the `run/` directory. Every boolean check in the report must be true. Output
folders are retained for inspection and must not already exist on the next run.

## Run a real goal

1. Start with a clean Git repository with at least one commit and a configured author
   identity. Commit only the changes you intend to make part of the task baseline.
2. Write a goal with explicit Done when checkboxes, trusted verifier commands,
   constraints, and escalation conditions. See `examples/GOAL-template.md`.
3. Choose a new run directory separate from the repository; neither may contain the
   other. Use absolute paths in service setup. Verifiers run from the worktree root.
4. Initialize and run:

```sh
.venv/bin/codex-agent-loop --run-dir /path/to/runs/task-1 loop-init \
  --workspace /path/to/repository --goal /path/to/GOAL.md \
  --timezone Asia/Kolkata --max-cycles 10 --protect-path 'infra/**'
.venv/bin/codex-agent-loop --run-dir /path/to/runs/task-1 run
```

These `run` calls consume Codex quota for both worker and reviewer. The worker writes
inside its worktree; the source checkout is not merged automatically. The original
repo gains a local branch/worktree registration. Host verification commands execute
outside the worker sandbox, so choose them deliberately.

`--timezone` must match the timezone used by Codex's textual reset messages, not
necessarily the timezone displayed by this chat. Absolute reset timestamps need no
clock inference. No weekly reset time is invented if parsing fails.

## Inspect status and recover

Use `codex-agent-loop --run-dir /path/to/run status` while a run is waiting or active.
For loop runs, use `run` to resume; `resume` applies only to the simpler single-turn mode.
Do not run private worker/reviewer directories separately.

| State or symptom | Action |
| --- | --- |
| Worker/reviewer `waiting_for_limit` | Keep it running, or rerun `run` after interruption. Saved reset, session, buffer, and retry count are preserved. |
| Child `running` after hard crash | `run` accepts only a matching durable result and a free process lock. No receipt means inspect first; do not force the phase to ready. |
| Process lock still held | Wait for the known invocation to finish or inspect the original process. Do not delete locks or kill a PID guessed from old state. |
| `limit_paused` / unknown reset | Inspect the exact error and timezone configuration. Do not guess weekly timestamps or retry in a tight loop. |
| `escalated` / `capped` / `failed` | Read `last_error`, audit and per-turn logs. These are terminal states, not resume buttons. |
| Interrupted verification without receipt | Inspect what commands already ran and their side effects. The orchestrator will not blindly replay them. |
| Changed branch/HEAD or goal snapshot | Inspect the Git state and saved goal; do not rewrite state to match arbitrary changes. |
| `done` | Check the final checkpoint, reviewer decision, and passing verification results. Repeated `run` does no new model work. |
| launchd job loads but writes no receipt/logs | Test from service-accessible paths. The Desktop-location issue remains unresolved. See README launchd setup. |

There is no general-purpose “approve and continue” command yet. For a terminal run,
review the changes and resolve the cause. If needed, prepare a clean repository/branch
from the accepted checkpoint and initialize a new run with an updated goal and caps.
This deliberately starts a new run rather than pretending an uncertain old step succeeded.

## Inspect and retain results

`loop.json` contains the branch, worktree, last checkpoint, decision history, and
termination reason. Use Git to inspect the diff between your baseline and that checkpoint.
Review it before choosing to merge or cherry-pick; neither happens automatically.

Keep runtime state and logs private: prompts, command output, and work content are
stored there. The release builder excludes `.runs`, virtual environments, and logs.
To clean up a finished worktree, first stop/unload any service and preserve the result
branch/commits you need, then use Git's worktree removal command. Do not remove a run
while a worker or reviewer is active. No automatic deletion is performed.

## Handoff behavior

At a checkpoint boundary, fresh usage evidence from that worker's exact session can
write `cycle-NNNN/HANDOFF.md` and `handoff.json`, with a root `HANDOFF.md` pointer.
Thresholds are 85% for the 300-minute window and 90% for the 10080-minute window.
The snapshot must be from the current invocation, no more than five minutes old,
with a reported future reset. Missing, invalid, expired, or unrelated usage data is
ignored. Use `loop-init --no-handoff` to disable it.

The handoff contains the checkpoint, saved goal path, session, usage evidence, and
last worker response. It makes no completion claim. Later quota continuation prompts
reference it as checkpoint evidence; current uncommitted work still needs inspection.
This uses existing logs without another model call or hook installation. It cannot
prevent mid-turn limits and does not pre-emptively sleep or bypass limits.

## Build and validate a release

```sh
python3 -m venv .build-env
.build-env/bin/python -m pip install build setuptools wheel
.build-env/bin/python -m build --no-isolation
python3 scripts/validate_release.py \
  --wheel dist/codex_agent_loop-0.1.0-py3-none-any.whl \
  --output /private/tmp/agent-loop-release-check-1
```

The validator checks wheel contents, installs offline into a new virtual environment,
checks the console entry point/import location, and runs the demo outside the checkout.
The source archive includes docs, examples, tests, and scripts; the wheel contains the
runtime package and metadata. No publishing is performed by these commands.
