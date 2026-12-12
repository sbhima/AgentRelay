# Day 2 findings — 2026-11-27

## Delivered

- Detect terminal usage-limit errors from the exact session's fresh rollout records,
  with fallback to exec JSON error messages. Agent messages and tool output never
  trigger quota detection. Explicit non-quota codes are not waitable.
- Save reset timestamps, timezone configuration, pending continuation, retry count,
  and detection source. State replacement flushes both the file and parent directory.
- Wait in interruptible chunks of at most 30 seconds; resume the exact UUID after
  reset plus a configurable buffer (default 90 seconds).
- Recover persisted waits using `resume`, including overdue waits; retain a per-run
  exclusive lock throughout waiting and execution. Status reads use atomic snapshots.
- Cap quota retries (default five); pause on missing or ambiguous reset evidence.
- Use macOS caffeinate during waits, with an opt-out and cleanup on exit.

## Evidence

Read-only inspection found actual `event_msg` / `task_complete` errors in local
rollouts from November 21, 23, and 26. The error contains
`codex_error_info: usage_limit_exceeded` and a human-readable clock reset message.
A minimal November 26 record is saved in
`tests/fixtures/observed-limit.json`; session IDs, task content, and unrelated
metadata were omitted. With timezone Asia/Kolkata, its 7:03 PM reset parses to
2026-11-26T13:33:00Z.

The public [Codex exec event definitions](https://github.com/openai/codex/blob/main/codex-rs/exec/src/exec_events.rs)
show that `turn.failed.error` and `error` can carry a message without a structured
error code. This motivates the text fallback on error objects only. Public main
is reference evidence, not proof of the installed alpha version's complete schema.

No new live Codex request was made and no account limit was deliberately induced.
The implementation was exercised with local subprocess fixtures and recorded events.
Absolute `resets_at` and ISO timestamp fixtures are synthetic compatibility cases;
a real weekly-limit fixture remains outstanding. Unknown weekly/date wording pauses
instead of treating every limit as a five-hour wait.

## Validation

`python3 -m unittest discover -s tests -v` passes all 38 tests.
`python3 -m compileall -q agent_loop tests` and CLI help checks also pass.

Tests cover the recorded error, short and weekly absolute timestamps, timezone and
midnight handling, DST ambiguity, malformed resets, unrelated network/spend errors,
stale rollout exclusion, latest terminal-event precedence, waiting through the
buffer, persisted-wait restart, overdue recovery, Ctrl-C preservation, retry caps,
missing-session/reset pauses, per-run locking and concurrent status, plus a real
subprocess fixture that exits on a limit and succeeds only on exact-session resume.
Fake clocks test long waits without sleeping for hours or consuming quota.

## Boundaries

This completes the planned Day 2 recovery layer, not the complete unattended agent
loop. The terminal is still needed to host the process; after a reboot the operator
must invoke `resume` until launchd is added. Laptop lid sleep is not prevented.
A crash in `running` is deliberately not replayed. General crash reconciliation,
worker process-group lifecycle, time caps, and service setup remain hardening work.

Clock-only reset parsing assumes the explicitly configured timezone and the next
occurrence of the stated clock time. Do not configure a timezone different from
Codex's message timezone. Ambiguous DST and weekly clock-only cases pause. Missing
or unreadable rollout evidence cannot establish a reset; unknown schemas must be
investigated rather than added as broad substring matches over whole transcripts.
