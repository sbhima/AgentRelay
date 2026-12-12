# Day 1 findings — 2026-11-26

## Implementation decision

Build a small Python standard-library orchestrator. Keep the Codex adapter separate
from goal parsing, persistence, and CLI routing so recovery and review can be added
without adopting a general-purpose agent runtime.

This is a bounded README-level evaluation, not an installation or runtime benchmark:

| Candidate | Evidence reviewed | Decision for this project |
| --- | --- | --- |
| [agent-loop](https://github.com/dcurioustech/agent-loop/blob/main/README.md) | Python checkpoint developer/reviewer workflow, persisted checkpoint status, provider CLI abstraction | Closest reference. Exact Codex session and reset recovery remain unconfirmed; retain our small adapter and state model. |
| [Coral](https://github.com/marcosnovo/StrategyForge/blob/main/README.md) | SwiftUI macOS application, independent verifier, autonomous loops, worktree option | Useful workflow reference; integrating a desktop application exceeds the headless v1 scope. |
| [Ralph Engine](https://github.com/diegorodrigo90/ralph-engine/blob/main/README.md) | Rust plugin runtime, Codex JSON streaming, runtime checks and quality gates | Broader runtime than needed. Current README does not establish the design's claimed reset-time recovery behavior. |

No third-party code was copied or tools installed. This decision reflects the small
five-day scope, not a claim that the other tools lack capabilities beyond their READMEs.

## Verified on this machine

- Python: 3.15.0. Package minimum: 3.11; other supported versions not tested here.
- Codex: `0.171.0-alpha.13.2`, bundled with the installed VS Code extension.
- `exec --help` supports JSON output, schema output, explicit sandbox settings,
  and `fork`. Help does not list `--full-auto`; do not use the design's older flag.
- Resume help supports JSON and schema output. The live adapter successfully uses
  parent exec sandbox options before the resume subcommand.
- A real read-only first turn returned `ACK amber-orbit-731`.
- A real continuation through `agent_loop.runner.run_turn` returned
  `amber-orbit-731` without the token appearing in the continuation prompt.
- Both calls returned session `01a21729-d9bd-7da0-a2ec-8d0a97a96334` and exit code 0.
- Local rollout `turn_context` records `approval_policy: never` and read-only
  sandbox policy for both turns. Permission denial itself was not deliberately tested.
- Local rollout contains `event_msg` records with `task_started` and `task_complete`.

Observed stdout events (distinct from rollout records):

```json
{"type":"thread.started","thread_id":"01a21729-d9bd-7da0-a2ec-8d0a97a96334"}
{"type":"turn.started"}
{"type":"item.completed","item":{"id":"item_0","type":"agent_message","text":"ACK amber-orbit-731"}}
{"type":"turn.completed","usage":{"input_tokens":15581,"cached_input_tokens":12288,"cache_write_input_tokens":0,"output_tokens":10,"reasoning_output_tokens":0}}
```

Raw local evidence is under `.runs/spike/first.jsonl` and `.runs/spike/resume/`.
An initial attempt inside the outer workspace sandbox failed to initialize the
Codex app-server and write its metadata. The approved execution outside that outer
sandbox succeeded; the inner Codex worker remained read-only.

## Validation

`python3 -m unittest discover -s tests -v` passes 11 tests covering required goal
fields, state round trips, failed atomic replacement, schema rejection, explicit
session routing, session mismatch rejection, subprocess/event capture, incomplete
and nonzero-exit failures, and preservation of a synthetic limit error.
CLI initialization and status were also exercised against `.runs/example`.

## Outstanding evidence and Day 2 handoff

- No actual account usage limit was induced or observed. The synthetic
  `turn.failed` / `usage_limit_exceeded` test is only an adapter contract example.
  It does not confirm where the installed CLI reports that code.
- Capture or obtain version-matched limit fixtures before implementing production
  detection. Verify short-window and weekly reset timestamps, timezone, and which
  fields appear in stdout versus rollout records. Do not infer them from completion
  events or assume a five-hour wait is valid.
- Keep unknown errors distinct from quota limits. Missing reset evidence must not
  produce an invented timestamp or a busy retry loop.
- Schema output and fork were verified in help only, not by live execution.
- Fresh session state, atomic saves, and same-session resume are implemented;
  crash reconciliation and automatic continuation are not yet implemented.
- The folder was not a Git repository at the start. No repository or commits were
  created; worktree/checkpoint support belongs to Day 3.

Day 1's runner foundation and real session-resume acceptance check are complete.
The exact live usage-limit event format remains an explicit unresolved spike item.
