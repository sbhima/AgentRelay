# Design Doc: Codex Agent + H-Agent Loop with Usage-Limit Auto-Resume

**Status:** Draft
**Platform:** macOS, OpenAI Codex CLI
**Last updated:** 2026-12-05

---

## 1. Problem

Codex usage is capped in rolling 5-hour windows and per-week windows. A long autonomous task stops mid-way when a limit is hit, and a person has to come back, check progress, and restart it. The goal of this project is a loop that runs unattended across limit windows until a user-defined end goal is met.

### Target workflow

1. A human defines the end goal.
2. The **worker agent** (Codex) starts working on the task.
3. A usage limit stops the worker.
4. The limit window resets.
5. The worker's task resumes automatically, with no human step.
6. The worker finishes its current step.
7. The **H-agent** (a second Codex session playing the human reviewer) reads the worker's output and decides what to do next.
8. Steps 2 to 7 repeat until the end goal is verified complete.

---

## 2. Existing Work (survey, Nov 2026)

No single tool covers the full loop. The pieces below cover parts of it. None has been installed or tested as part of this design.

### 2.1 Auto-resume after a limit (covers workflow steps 3 to 5)

| Tool | What it does | Notes |
|---|---|---|
| **codex-autoresume** (IlleJiViN) | Codex plugin. Finds sessions stopped by a usage limit (5-hour or weekly) and resumes them with `codex exec resume` when the limit resets. | Works with desktop app, CLI, and IDE sessions. Python 3.8+ stdlib plus the Codex CLI. |
| **codex-auto-resume** (lutzkind), v0.1.0 | Detects a usage-limit interruption from Codex's structured session data. Waits in a helper process under a systemd user unit. Resumes by explicit session ID, never `--last`. | Most careful about detection. systemd is Linux-only, so a launchd equivalent is needed on Mac. |
| **codex-auto-startstop** (IsmailAzzouz) | Pre-emptive handoff. Stop and SessionStart hooks write a `HANDOFF.md` report. A detached helper schedules `codex queue` after the reset. Watches 5-hour (default threshold 85%) and weekly (90%) windows. Optional reset-credit redemption. | Stop hook runs at turn boundaries and cannot interrupt a turn that has already hit the limit. |
| **codex-continue** (cirosantilli) | Expect-style wrapper. Keeps the Codex process alive and injects a continue prompt after the reset time plus a grace period. Also handles "model at capacity" retries. | Tested on Ubuntu with codex-cli 0.133.0. Mac unverified. |
| **herdr-codex-autoresume** (UN-9BOT) | Herdr plugin. Records the reset time, sleeps, then types `/goal resume` into the live TUI. | Detects limits by reading terminal pane text, which is fragile. |
| **claude-codex-auto-resume** (TheOnlyFusionCube) | Profiles for Claude, Codex, Gemini, and a generic CLI. Has a headless `exec` mode that re-runs the command with the tool's resume flag. | Multi-tool. Includes reset-time parsing and a notification option. |

### 2.2 Worker and reviewer loops (covers workflow steps 2, 6, 7, 8)

| Tool | What it does | Relevance |
|---|---|---|
| **agent-loop** (dcurioustech) | Checkpoint-gated developer/reviewer loop. One CLI writes code for a checkpoint; another reviews and approves or sends it back. Codex can take either role. Generates plans from a feature description. | Closest match to the worker/H-agent split. Limit handling not confirmed. |
| **Coral** (Marcos Novo) | Native macOS app (SwiftUI, macOS 14+), MIT. Multi-agent teams across providers including Codex. Autonomous loops with a "done when" condition, a turn/spend brake, and an independent verifier that never grades the maker's own work. | Strong fit for the verifier and stop rules. No documented usage-limit resume. |
| **ralph engine** | Infinite loop calling Codex, Claude Code, or Aider sessions with quality gates. Detects usage limits, saves a handoff from memory, and resumes from the exact checkpoint. Available via Homebrew. | Covers limit handling and checkpointing. No separate H-agent role documented. |
| **cursorloop** | Cursor Agent runner (not Codex). Separates a waitable rate-limit window from exhausted credits and resumes safely across windows. Its README lists a `codexloop` runner for Codex. | Good reference design for the wait-vs-stop distinction. |
| **leashd** | Telegram-driven control of Claude Code or Codex. Codex runtime with thread-ID resume. Autonomous mode uses an AI approver in place of manual approvals. | Shows an approval/H-agent pattern. No limit-wait logic seen. |
| **agent-plan-review-loop** | Author and reviewer run as fresh, separate processes. The reviewer does not see the author's reasoning. | Supports the "separate contexts" principle in this design. |

### 2.3 Feature requests to OpenAI (open)

- **openai/codex discussion #61614:** Automatic task resumption after usage-limit reset. Preserve execution state, restart automatically when capacity returns.
- **openai/codex issue #43605:** Persistent auto-resume for Goals and long-running tasks. Proposes a "Paused, usage limit reached" state with a known reset time.
- **openai/codex issue #62611:** Checkpoint active task and sub-agent state at a 5-hour or weekly limit, then resume when the limit resets. Respects limits; does not bypass them.
- **openai/codex issue #53101:** Bug report. An interrupted Codex agent resumed after receiving inter-agent messages and kept consuming quota. Directly relevant to the H-agent design (see Risks).

### 2.4 Gap

No surveyed tool combines:
- a separate H-agent that reads worker output and dictates the next step,
- usage-limit wait and automatic resume across windows,
- and a verified end-goal stop condition.

Agent-loop and Coral come closest. The remaining work is the limit-resume layer and the H-agent wiring.

---

## 3. Goals and Non-Goals

### Goals
- Support the user's primary workflows in the Codex desktop app and VS Code extension through Day 6 existing-session integration; compatibility must be verified for each surface.
- Run a Codex task unattended across 5-hour and weekly limit windows.
- Resume the same session automatically after each reset.
- Use a separate H-agent to decide the next instruction from worker output.
- Stop only when a verifier confirms the end goal, not when the worker says it is done.
- Run on macOS.
- Keep a human in the loop for risky actions.

### Non-Goals (v1)
- Bypassing, rotating, or multiplying usage limits. The system only waits for the reset time Codex reports.
- Multiple accounts or credential switching.
- Running on Windows or Linux (Linux may be a later port).
- Replacing human judgment on product decisions.

---

## 4. Key Technical Facts (from survey)

These facts shape the design. Confirm each one in Phase 0 before relying on it.

- **Non-interactive run:** `codex exec "<prompt>"` runs without approval prompts. `--full-auto` allows file edits. `--sandbox danger-full-access` also allows networked commands.
- **JSON event stream:** `codex exec --json` emits one JSON event per line. Use it to capture the session ID and monitor progress.
- **Structured output:** `codex exec --output-schema schema.json` returns output matching a JSON schema. Useful for the H-agent's decision format.
- **Resume:** `codex exec resume <SESSION_ID> "<prompt>"` or `codex exec resume --last "<prompt>"`. Use the explicit ID. Resumes inherit the original session's sandbox settings. `--full-auto` cannot be passed to a resume.
- **Session storage:** Each session is a JSONL "rollout" file under `~/.codex/sessions/`. Each turn ends with a `task_complete` event. When a turn is cut off by a limit, the error carries `usage_limit_exceeded`.
- **Limit message:** Codex prints a message with a reset time, for example "try again at 7:51 AM". Parse it as a fallback.
- **Fork:** Some docs list `codex exec fork <SESSION_ID>`. A GitHub proposal (#17568) for a non-interactive fork exists. Verify availability on the installed version before depending on it.
- **Known bug:** `codex exec --ephemeral resume` silently ignores `--ephemeral` (openai/codex #20084). Do not use `--ephemeral` on resumes.
- **Turn boundaries:** Hooks such as Stop run between turns, not during one. A turn that has already hit the limit cannot be interrupted by a hook.

---

## 5. Architecture

```
┌────────────────────────────────────────────────────────────┐
│  Orchestrator (Python, run by launchd on macOS)            │
│  - owns state file, loop, stop rules, notifications        │
└───────┬───────────────────────┬───────────────────┬────────┘
        │                       │                   │
        ▼                       ▼                   ▼
┌───────────────┐      ┌────────────────┐    ┌──────────────┐
│ Worker runner │      │ Limit watcher  │    │ H-agent      │
│ codex exec    │◀────▶│ reads session  │    │ separate     │
│ --json, resume│      │ JSONL, sleeps  │    │ Codex session│
│ by session ID │      │ until reset    │    │ structured   │
└──────┬────────┘      └────────────────┘    │ JSON decision│
       │                                      └──────┬───────┘
       ▼                                             │
┌────────────────┐                          ┌────────▼───────┐
│ Git checkpoint │                          │ Verifier       │
│ (branch or     │                          │ tests + checks │
│ worktree)      │                          │ (no model)     │
└────────────────┘                          └────────────────┘
```

### 5.1 Components

**Orchestrator.** A Python process that drives the loop. It reads and writes the state file, decides the next action, enforces stop rules, and sends notifications. It runs under a launchd agent so it starts at login and survives terminal closes.

**Worker runner.** Starts or resumes a Codex session with `codex exec --json`. Records the session ID on first run. Each continuation uses `codex exec resume <SESSION_ID>`. Saves the final message and the JSON event log to the run directory.

**Limit watcher.** After a worker run ends, checks whether the run stopped on `usage_limit_exceeded`. If so, reads the reset time from the session log or the message text, writes it to state, and sleeps until reset plus a buffer (default 90 seconds, matching other tools). Keeps the Mac awake during the wait with `caffeinate`.

**H-agent.** A separate Codex session with a fixed system prompt: act as the human reviewer for this goal. Input is the goal document, the latest worker output, and the diff since the last checkpoint. Output is a schema-validated JSON object:

```json
{
  "status": "continue | done | escalate",
  "next_prompt": "string, required when status is continue",
  "reason": "string",
  "risk": "low | medium | high"
}
```

The H-agent never sees the worker's private reasoning beyond its final output. It runs in its own session so it does not share the worker's context.

**Verifier.** Runs the tests and checks named in `GOAL.md`. Uses no model. A `done` status from the H-agent is accepted only when the verifier also passes.

**Checkpointer.** Commits to a dedicated git branch or worktree after every cycle, with the cycle number and H-agent reason in the message. Allows rollback if a cycle goes wrong.

**Notifier.** Sends a message when the loop finishes, escalates, or hits a cap. Options: macOS notification, email, or a messaging app.

### 5.2 State file

Stored as `state.json` in the run directory. Written after every step so the loop can resume after a crash or reboot.

```json
{
  "goal_file": "GOAL.md",
  "worker_session_id": "019...",
  "cycle": 4,
  "phase": "waiting_for_limit | running | reviewing | verifying | escalated | done",
  "limit_reset_at": "2026-11-26T19:40:00+05:30",
  "last_checkpoint": "abc1234",
  "spend_cycles_used": 4,
  "spend_cycles_max": 30,
  "history": [
    {"cycle": 1, "worker_status": "limit", "h_status": "continue", "verifier": "skipped"}
  ]
}
```

---

## 6. Core Loop (pseudocode)

```
load state (or initialize from GOAL.md)

while not done:
    if state.phase == waiting_for_limit:
        sleep until state.limit_reset_at + buffer
        state.phase = running

    if state.worker_session_id is None:
        session_id = run("codex exec --json <first_prompt>")
    else:
        result = run("codex exec resume <worker_session_id> <prompt>")

    if result.stopped_by_limit:
        state.limit_reset_at = parse_reset_time(result)
        state.phase = waiting_for_limit
        save(state)
        continue

    checkpoint(commit message = cycle + summary)
    state.phase = reviewing

    decision = h_agent(goal, result.output, diff)

    if decision.status == "escalate" or decision.risk == "high":
        notify(human, reason)
        state.phase = escalated
        break

    if decision.status == "done":
        verdict = verifier(GOAL.md checks)
        if verdict.passed:
            state.phase = done
            break
        else:
            prompt = "Verifier failed: " + verdict.summary

    else:  # continue
        prompt = decision.next_prompt

    state.cycle += 1
    if state.cycle >= state.spend_cycles_max:
        notify(human, "cycle cap reached")
        break

    save(state)
```

---

## 7. Stop Rules and Guardrails

| Rule | Behavior |
|---|---|
| Goal reached | H-agent says `done` **and** verifier passes. Both are required. |
| Verifier fails after `done` | Feed verifier output back to the worker. Do not stop. |
| Cycle cap | Stop after `spend_cycles_max` cycles (default 30) and notify. |
| Time cap | Stop after a wall-clock limit (default 7 days) and notify. |
| High-risk action | H-agent flags `risk: high` (destructive commands, credentials, permissions, deploys). Escalate to human. |
| Repeated failure | Same error on 3 consecutive cycles: escalate. |
| Ambiguous goal | H-agent returns `escalate` when the goal has no clear done criteria. |
| Sandbox | Run the worker in a git worktree. Use the narrowest sandbox that works. |

---

## 8. Goal Definition (`GOAL.md`)

The user writes this once, before the loop starts. The verifier and H-agent both read it.

```markdown
# Goal
One-paragraph description of the outcome.

# Done when
- [ ] Specific, checkable condition 1
- [ ] Specific, checkable condition 2

# Verifier
- command: `npm test`
- command: `npm run lint`
- command: `python scripts/check_api_contract.py`

# Constraints
- Do not modify files under `infra/`.
- Do not add new dependencies without asking.
- Do not push to remote.

# Escalate to human when
- Any change touches authentication or payments.
- A test must be deleted or skipped to pass.
```

---

## 9. Limit Handling in Detail

### 9.1 Detection
1. Primary: read the last turn event in the session JSONL. Look for `task_complete` with the error `usage_limit_exceeded`.
2. Fallback: match limit text in captured stdout (for example "usage limit", "try again at").

### 9.2 Reset time
1. Primary: the reset timestamp reported in the limit message.
2. Fallback: 5 hours from the window start for the 5-hour window, or the weekly reset if the message names a week. Use the larger value when unsure.
3. Always add a buffer (90 seconds by default).

### 9.3 Waiting
- Save the state with `phase: waiting_for_limit` before sleeping.
- Use `caffeinate -i` so macOS does not idle-sleep during the wait.
- A closed laptop lid will still suspend the Mac. Document this limit. For unattended overnight runs, keep the machine plugged in with the lid open or use a power/sleep setting.
- Make the orchestrator restart-safe: on launch, read the state file and continue from its phase.

### 9.4 Resume
- Resume by explicit session ID. Never use `--last`, because a different session could be picked up.
- Send a short continue prompt that references the last checkpoint.

### 9.5 Pre-emptive handoff (phase 4)
- Use turn-boundary hooks to watch usage. When usage passes a threshold (for example 85% of the 5-hour window), ask the worker to write a `HANDOFF.md` at the end of its current turn.
- Resume from the handoff file, not only from the session history.
- Note: this cannot prevent a limit mid-turn. It reduces lost work.

---

## 10. H-Agent Design

- **Separation:** separate Codex session from the worker, created fresh each cycle or kept as a long-running reviewer session. Trade-off: a fresh session is more independent; a persistent one remembers past decisions. Start with fresh.
- **Inputs:** goal file, worker's final output, diff, last 3 H-agent decisions, verifier results.
- **Prompt rules:**
  - Judge the work against `GOAL.md`, not against how well it was described.
  - Don't accept claims without evidence (test output, diff).
  - Prefer small next steps.
  - If unsure, escalate.
- **Output:** strict JSON per Section 5.1. Reject and retry once if the output doesn't validate.
- **Usage cost:** every H-agent call uses quota too. Keep its prompts short, and only call it at the end of a worker turn.

---

## 11. Risks

| Risk | Mitigation |
|---|---|
| Interrupted agent resumes from inter-agent messages and burns quota (openai/codex #53101) | H-agent never messages a session the orchestrator has paused. Paused sessions are only resumed by the orchestrator. |
| Automation may conflict with OpenAI's terms | Only wait for the reported reset time. Do not bypass or rotate limits. Read the terms before running. |
| Verifier is weak, so "done" is false | Require verifier pass. Add test coverage to `GOAL.md`. |
| Worker drifts from the goal | H-agent checks the goal each cycle. Cycle cap. |
| Destructive changes | Git checkpoints, worktree isolation, risk flags, escalation. |
| `--ephemeral` bug (#20084) | Don't use `--ephemeral` on resume. |
| Fork command availability varies by version | Check `codex exec --help` on the installed version. |
| Mac sleep stops the loop | `caffeinate`, power settings, documented lid behavior. |
| Limit message text changes between versions | Prefer structured session data; keep text parsing as fallback; log unmatched messages. |
| Quota spent on H-agent calls | Short prompts, one H-agent call per worker turn. |

---

## 12. Implementation Plan

| Phase | Scope | Exit criteria |
|---|---|---|
| **0. Spike** | Run one `codex exec --json` task. Capture the session ID. Resume it manually with `codex exec resume <ID>`. Inspect the rollout JSONL for a limit event (simulate if needed). | Session resume works. Limit event format confirmed on the installed version. |
| **1. Limit resume** | Limit watcher, state file, sleep-until-reset, automatic resume by session ID, `caffeinate`. Test with a forced limit (lower the threshold or inject a fake message). | Loop survives a forced limit and resumes the same session. |
| **2. H-agent loop** | H-agent with JSON schema output, `GOAL.md`, verifier, checkpoints, cycle cap. Run on a small test repo. | Loop reaches `done` on a toy goal with verifier pass. |
| **3. Hardening** | Guardrails, escalation, notifications, launchd service, restart recovery, logging. | Recovers from a reboot mid-wait. Escalates on risk flags. |
| **4. Pre-emptive handoff** | Turn-boundary usage check, `HANDOFF.md`, weekly-window support. | Handoff written before a forced limit in test. |
| **5. Evaluate existing tools** | Compare with agent-loop, Coral, and ralph engine. Decide whether to build on one. | Written recommendation. |

Phase 5 can run in parallel with Phase 0. Some of the work may be done faster by extending an existing tool.

### Delivery schedule (Days 1–6)

This schedule updates the sequencing of the original phases above. The desktop app
and VS Code extension are the user's primary workflows, so Day 6 is a planned
deliverable. The CLI implementation provides the underlying execution mechanism.

| Day | Scope | Acceptance criteria |
|---|---|---|
| **1. Foundation** | Validate installed CLI behavior, evaluate existing tools, implement goal parsing, state persistence, and a single-turn runner. | Start and resume the exact session with context preserved. Completed; see `docs/day-1-findings.md`. |
| **2. Limit recovery** | Detect limits, persist reset times, wait with a buffer, resume the exact session, and recover saved waits. | Recorded-error and simulated short/weekly wait tests pass. Implemented; live weekly-message verification remains open. See `docs/day-2-findings.md`. |
| **3. Worker/reviewer loop** | Separate H-agent, structured decisions, deterministic verifier, Git checkpoints, and reviewer quota handling. | Implemented and tested, including a live toy goal reaching verified completion and failed-verifier feedback tests. See `docs/day-3-findings.md`. |
| **4. Hardening and compatibility investigation** | Guardrails, caps, escalation, notifications, launchd, and restart recovery. Investigate desktop/extension session discovery, ownership, and resume compatibility early. | Implemented timeouts, recovery receipts, commit reconciliation, path vetoes, notifications, and launchd export. Process-restart tests and a temporary launchd job pass; Desktop-location and client ownership blockers documented in `docs/day-4-findings.md`. |
| **5. Validation and packaging** | End-to-end recovery tests, setup documentation, examples, and conditional pre-emptive handoff. | Implemented: packaged alpha release, clean-install synthetic restart demo, setup/recovery guide, and usage-triggered checkpoint handoffs. See `docs/day-5-findings.md`. |
| **6. Codex desktop app and VS Code extension support** | Select and adopt existing sessions from either surface, verify safe CLI continuation, coordinate session ownership, and document where results appear. | Test each surface independently against the acceptance checks below; explicitly report unsupported behavior. |

### Desktop milestone — December 6, 2026

Source-preview desktop continuation now passes a live same-session context test and
permission verification. Native writer conflicts stop before execution; simulated
quota wait/restart retains the selected UUID and profile. The full suite passes 93
tests. See [desktop findings](docs/day-6-desktop-findings.md) for the version pin,
supported profiles, ownership handoff, and remaining integration work. VS Code is
still pending; Day 6 as a whole is not marked complete.

### Day 6 acceptance checks

- Start a small task in the desktop app and another in the VS Code extension;
  identify each session and workspace without relying on `--last`.
- Let the user explicitly select the session to manage. Do not automatically adopt
  unrelated chats or resume a session still executing in its original client.
- Verify that continuation through the Codex CLI preserves the selected session's
  context, workspace, and permission boundaries without broadening permissions.
- Exercise limit → saved wait → orchestrator restart → same-session continuation
  for both origins, using clearly labeled simulated limits when necessary.
- Establish how the original client and orchestrator hand off ownership and prevent
  concurrent execution. If idle/ownership cannot be established reliably, pause
  rather than launch a competing worker.
- Verify and document where resumed output appears and whether the original client
  can display or continue the updated session.
- Distinguish **CLI continuation of an app-created session** from **resumption inside
  the original UI**. The former is the initial implementation target; direct UI
  integration requires separate capability verification and may need further work.

Desktop and extension support is not implemented or claimed by the Day 1–2 CLI
tests. Day 6 completion requires evidence for each surface, not an assumption that
all Codex clients share compatible sessions.

---

## 13. Open Questions

1. Does Codex expose current usage in a way a script can read, or only through limit errors? Affects pre-emptive handoff (Phase 4).
2. What is the exact format of the weekly-limit message and reset time?
3. Does the installed Codex version support `codex exec fork`?
4. Should the H-agent use a different model from the worker (for example a cheaper model) to reduce quota use?
5. Which notification channel is preferred?
6. Is Coral a better base than writing from scratch, given it is macOS-native?

---

## 14. Sources

- codex-autoresume (IlleJiViN): https://github.com/IlleJiViN/codex-autoresume
- codex-auto-resume (lutzkind), release v0.1.0: https://github.com/lutzkind/codex-auto-resume/releases/tag/v0.1.0
- codex-auto-startstop (IsmailAzzouz): https://github.com/IsmailAzzouz/codex-auto-startstop
- codex-continue (cirosantilli): https://github.com/cirosantilli/codex-continue
- herdr-codex-autoresume (UN-9BOT): https://github.com/UN-9BOT/herdr-codex-autoresume
- claude-codex-auto-resume (TheOnlyFusionCube): https://github.com/TheOnlyFusionCube/claude-codex-auto-resume
- agent-loop (dcurioustech): https://pypi.org/project/agent-loop-tool
- Coral (Human-Agent-Society): https://github.com/Human-Agent-Society/CORAL
- Coral macOS app (marcosnovo): https://github.com/marcosnovo/StrategyForge
- ralph engine: https://pkg.go.dev/github.com/diegorodrigo90/ralph-engine
- cursorloop: https://pypi.org/project/cursorloop/
- leashd: https://pypi.org/project/leashd/0.8.0/
- agent-plan-review-loop: https://dev.to/execute25/i-built-a-multi-agent-loop-where-an-adversarial-claude-reviewer-reads-your-actual-codebase-before-2d8n
- OpenAI feature request, discussion #61614: https://github.com/openai/codex/discussions/61614
- OpenAI feature request, issue #43605: https://github.com/openai/codex/issues/43605
- OpenAI feature request, issue #62611: https://github.com/openai/codex/issues/62611
- OpenAI bug, issue #53101: https://github.com/openai/codex/issues/53101
- OpenAI bug, issue #20084: https://github.com/openai/codex/issues/20084
- Codex non-interactive mode docs: https://developers.openai.com/codex/cli/features/
- Codex non-interactive PR/docs (#4583): https://github.com/openai/codex/pull/4583/files
- Codex fork proposal (#17568): https://github.com/openai/codex/issues/17568
