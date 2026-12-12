# Day 5 findings — finalized 2026-12-05

## Delivered

- Installable alpha release 0.1.0: Python wheel and source archive in `dist/`.
- Source-release manifest includes documentation, examples, tests, and validation
  scripts while excluding runtime state, logs, virtual environments, and bytecode.
- A setup/recovery guide, editable goal template, and offline end-to-end demo.
- A release validator that installs the wheel offline into a new virtual environment,
  checks the installed entry point and import location, then runs outside the checkout.
- Checkpoint handoffs triggered by fresh usage evidence for the exact worker session.

No release was published, no service was installed, and no paid model calls were made
for Day 5 validation. Build tools were installed only in an isolated build environment.

## Validation and acceptance

The 76-test suite covers prior milestones plus handoff thresholds, stale/unrelated
usage rejection, malformed usage, and checkpoint evidence. The release demo uses a
synthetic Codex executable and a disposable Git repository to exercise:

1. Partial worker changes followed by an injected usage limit.
2. Saved waiting state and termination of the orchestrator with SIGTERM.
3. A fresh orchestrator process resuming the same worker UUID.
4. A reviewer claiming done while deterministic verification fails.
5. Another worker cycle fixing the result and passing verification.
6. Verified completion with an unchanged original checkout and a saved handoff.

The clean-install validator checks that imports come from the virtual environment,
not the source checkout. All six demo assertions passed during the initial validation.
The final build is revalidated after these documentation updates; evidence is retained
under `.runs/day5-final-validation/`. Release checksums are in `dist/SHA256SUMS`.

To reproduce:

```sh
python3 -m unittest discover -s tests -q
python3 scripts/validate_release.py \
  --wheel dist/codex_agent_loop-0.1.0-py3-none-any.whl \
  --output /private/tmp/agent-loop-release-check-new
```

The output directory must be new. See `docs/setup-and-recovery.md` for build, install,
service-location requirements, recovery decisions, and result inspection.

## Usage evidence and handoff scope

Local rollout inspection found structured `token_count.rate_limits` records containing
primary/secondary usage percentages, window lengths, and reset timestamps. This supplies
an evidence-based implementation path for the conditional handoff milestone.

Handoffs trigger at 85% of a 300-minute primary window or 90% of a 10080-minute secondary
window. The snapshot must belong to the current worker invocation, be at most five
minutes old, and report a future reset. A newer unknown snapshot invalidates earlier
usage evidence. No account-wide scan is used to choose another session's usage.

`cycle-NNNN/HANDOFF.md` and `handoff.json` preserve the checkpoint, goal reference,
session ID, usage evidence, and latest worker response. The root HANDOFF.md points to
the latest saved handoff. Quota continuation prompts reference it as checkpoint context;
uncommitted work after that checkpoint still needs inspection.

This is an orchestrator-generated handoff using existing evidence, not an additional
model-generated summary. It neither installs hooks nor prevents mid-turn limits, sleeps
pre-emptively, or claims completion. Use `loop-init --no-handoff` to disable it.

## Remaining boundaries and Day 6

- Desktop app and VS Code session adoption is not implemented; it is the next milestone.
- Real weekly-limit error wording remains unverified. Structured weekly usage snapshots
  are not proof of the weekly-limit error format.
- The live Codex worker/reviewer smoke test was Day 3. Day 5's complete limit/restart
  scenarios are synthetic and do not claim a live account quota exhaustion test.
- Python 3.15 on this Mac was tested; the declared Python 3.11 minimum has not been
  exercised on every supported version. The release remains alpha.
- The Desktop-path launchd limitation and uncertain-crash stop rules remain as documented
  in Day 4. No machine reboot or unattended production goal was performed.
