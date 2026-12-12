# Day 6 desktop integration — 2026-12-06

## Scope and status

Desktop session continuation is available from source through `desktop-init`, `turn`,
and `resume`. It preserves an explicitly selected session UUID, workspace, and supported
filesystem permission profile. This is the single-worker continuation path, including
quota recovery; it is not yet connected to the full worker/reviewer/checkpoint loop.
VS Code adoption remains a separate milestone. Day 5 release artifacts are unchanged.

## Verified desktop behavior

The controlled test used one authorized disposable chat, with no-tools context-check
prompts. Desktop app version: `26.1123.101703`; CLI: `0.173.0-alpha.4.1`.

- Desktop creation records `source: vscode` and `originator: Codex Desktop`. Creation
  metadata alone cannot prove present ownership.
- An idle but loaded desktop chat retained an active writer. Native CLI resume refused
  it before a turn started. The adapter relies on this native lock, not a saved idle flag.
- Archiving released the writer, but CLI refused the archived session. Unarchiving
  without reopening left it unloaded and allowed CLI continuation. This was tested
  only on the disposable chat; the adapter never archives or unarchives chats itself.
- CLI continuation retained the remembered token and exact session/workspace. The
  desktop connector showed the CLI response, and a subsequent app-native turn recalled
  its marker. This verifies history/context round-trip, not a visual UI inspection.
- Bare CLI resume dropped nested read protections. It is **not** the supported path.
- Explicit named permission configuration retained every path/access rule, including
  `.git`, `.agents`, `.codex`, and `.aws` protections, with restricted network access.
  Read-only entries previously skipped when missing become unconditional read rules.
- Non-interactive execution uses approvals `never`, even when `on-request` is supplied.
  The adapter deliberately pins `never`: unattended work cannot request escalation.
  The recorded approval reviewer is preserved.

## Adapter behavior

Only CLI `0.173.0-alpha.4.1` is accepted pending compatibility validation of other
versions. Supported profiles must be managed, network-restricted, have a restricted
filesystem with an explicit read-only root, and use literal absolute paths or the
validated root/tmp special paths. Unknown profiles fail closed.

Initialization snapshots the goal and session metadata in a separate runtime directory.
Before each attempt, the adapter checks the version and recorded permissions/workspace.
Each command supplies the explicit permission profile and exact session store. After
a started turn, it verifies the recorded permissions again. Native writer conflicts
stop in `desktop_busy`, retaining the prompt for an explicit `resume`; they are not
quota errors and are not automatically retried. Saved quota waits use the existing
bounded wait/recovery path with the same session and profile.

The generic `sandbox` field in state is not the effective desktop profile; desktop
commands use `desktop_snapshot.recorded_permissions` explicitly. Inspection continues
to report ownership unknown because only native acquisition establishes ownership.

## Usage

```sh
python3 -m agent_loop desktop-inspect --session-id <exact-uuid>
python3 -m agent_loop --run-dir /separate/runtime desktop-init \
  --session-id <exact-uuid> --goal /path/to/GOAL.md --timezone Asia/Kolkata
python3 -m agent_loop --run-dir /separate/runtime turn
# Recover a saved quota wait or retry after releasing desktop ownership:
python3 -m agent_loop --run-dir /separate/runtime resume
```

Do not open the selected chat while handing it to the CLI. If the app still holds
ownership, the command stops; release the chat before explicitly retrying. Merely
seeing an idle status is insufficient. Do not manually edit session IDs in state.
A successful turn ends in `awaiting_review`; it does not assert verified goal completion.
The single-turn path does not execute the GOAL verifier commands.

## Validation results

The integrated adapter completed a live no-tools turn on December 6, 2026, returning
`violet-harbor-592 AGENTRELAY-CONTINUED` in the original chat. It exited successfully
in `awaiting_review`, with the same UUID and no permission-verification error. A desktop
connector read confirmed the completed response in that chat's history.

`python3 -m unittest discover -s tests -q` passes **93 tests**. Ten new adoption tests
cover exact session/workspace selection, nested protection preservation, unsupported
profiles/version rejection, permission drift, missing context, native busy/retry handling,
and simulated quota wait → interruption → restart with the original session/profile.
The pre-existing 83 tests continue to pass. Live tests did not modify project files
in the disposable desktop workspace or induce a real account usage limit.

## Remaining desktop work

Connect adopted sessions to the full reviewer/verifier/checkpoint lifecycle without
silently relocating their workspace or changing their permissions. Exercise a real
file-editing task in a disposable repository, package the desktop-enabled release,
and validate further CLI versions. Actual quota exhaustion is not induced: recovery
coverage uses synthetic limits and a restart during the saved wait.

Local evidence is retained under `.runs/day6-desktop-test`,
`.runs/day6-desktop-adapter`, and `.runs/day6-protocol`; it is excluded from releases.
