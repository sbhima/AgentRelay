# Day 3 findings — 2026-11-27

Final revalidation on 2026-12-03: all 56 tests and Python compilation checks pass.
The saved live smoke-test artifacts still show separate worker/reviewer sessions,
passing verification, a completed loop, and an unchanged source checkout and HEAD.
This revalidation inspected the existing live run; it did not make new model calls.

## Acceptance and implementation

Day 2's 38 tests passed again before Day 3 work began. Its live weekly-limit message
format remains unverified; this milestone does not change that limitation.

The worker/reviewer loop now owns a dedicated Git branch and worktree. It preserves
the worker session across cycles, creates a fresh read-only reviewer session per
cycle, requests schema-constrained JSON, and validates the decision independently.
Malformed decisions receive one retry; repeated malformed output escalates.

Each worker result is checkpointed locally. The orchestrator runs the saved goal's
verification commands, then provides the reviewer with the goal, worker final output,
checkpoint diff, current verification evidence, and recent decisions. It never passes
the worker's reasoning transcript. Completion requires both reviewer `done` and
passing verification. Failed checks route back to the same worker; high risk or
explicit escalation stops the loop. The default cycle cap is 30.

Verification commands run as argv lists without a shell, with a timeout and durable
logs. A changed HEAD or uncommitted work after verification/review blocks acceptance.
The original goal is snapshotted and hashed; later edits to that snapshot are rejected
on re-entry. Checkpoint commit messages include the cycle and previous reviewer reason
(or the initial-work label for cycle 1).

Both worker and reviewer use Day 2's quota recovery. Each role has private state,
including its own session ID, pending prompt, reset, retry cap, and logs. Resuming a
reviewer quota wait preserves the output schema and does not restart the worker.

## Automated validation

All 56 tests passed after implementation. Coverage includes:

- Day 1/2 regression checks.
- Isolated worktree checkpoints and an unchanged original checkout.
- Separate reviewer/worker session IDs and fresh reviewers across cycles.
- `done` with failed verification producing another worker cycle.
- `continue`, explicit escalation, high risk, invalid JSON, and cycle caps.
- Missing verifier executables, failed checks, timeouts, and literal shell syntax.
- Goal mutation and reviewer workspace mutation blocking completion.
- Parent restart after child completion without duplicate execution.
- Reviewer wait restart without rerunning the worker.
- A CLI subprocess integration test where the reviewer hits a synthetic usage limit,
  waits, and resumes the exact reviewer session with its schema intact.

Run `python3 -m unittest discover -s tests -v` to reproduce the suite. The subprocess
quota fixture is synthetic, not evidence of a newly induced account limit.

## Live Codex smoke test

A real worker and separate real reviewer completed a toy goal in one cycle using the
installed CLI and existing authentication. The worker changed only `answer.txt` from
`0\n` to `2\n`; the deterministic byte check passed, and the reviewer returned `done`
with low risk. The loop reached `done`, and the original source checkout retained
its initial file and commit. Quota retries were disabled for this bounded live test.

Local artifacts (ignored by Git):

- `.runs/day3-live-loop/loop.json`: final phase, decision, and checkpoint.
- `.runs/day3-live-loop/worker/`: worker session and events.
- `.runs/day3-live-loop/cycle-0001/reviewer/`: separate reviewer session and JSON output.
- `.runs/day3-live-loop/cycle-0001/verification/`: passing deterministic check.
- `.runs/day3-live-loop/worktree/`: completed work on its dedicated branch.
- `.runs/day3-live-source/`: unchanged original toy checkout.

No third-party messages, remote pushes, merges, or production repository changes were
performed by the smoke test.

## Remaining boundaries

The verifier executes user-authored commands on the host, outside the Codex sandbox;
use trusted goals and repositories. A reviewer decision after execution cannot prevent
an earlier risky action. General pre-execution guardrails, time limits, repeated-failure
policies, notifications, launchd, and broader crash reconciliation remain Day 4 work.
Worker/reviewer model invocations do not yet have a process timeout; verifier commands do.

The source repository must be clean, committed, and have a Git author identity. Runtime
artifacts live outside it. Checkpoint hooks/signing are disabled for these local commits;
branches and worktrees remain available for human inspection. This milestone does not
merge completed work automatically or adopt desktop/VS Code sessions. Their early
compatibility investigation remains Day 4, with integration scheduled for Day 6.
