"""Desktop handoff preflight. Saved metadata never grants execution ownership."""
import json
from pathlib import Path
from uuid import UUID


def inspect_session(codex_home: Path, session_id: str):
    session_id = str(UUID(session_id))
    matches = []
    for path in (codex_home / 'sessions').glob(f'**/*{session_id}*.jsonl'):
        with path.open(encoding='utf-8') as stream:
            try:
                first = json.loads(stream.readline())
            except ValueError:
                continue
            if not isinstance(first, dict):
                continue
            meta = first.get('payload', {})
            if not isinstance(meta, dict):
                continue
            if first.get('type') != 'session_meta' or meta.get('id') != session_id:
                continue
            context = None
            last_event = None
            for line in stream:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue  # A live writer can leave an incomplete final line.
                if not isinstance(event, dict):
                    continue
                payload = event.get('payload', {})
                if not isinstance(payload, dict):
                    continue
                if event.get('type') == 'turn_context':
                    context = {key: payload[key] for key in (
                        'cwd', 'approval_policy', 'sandbox_policy', 'permission_profile',
                        'runtime_workspace_roots', 'approvals_reviewer') if key in payload}
                elif event.get('type') == 'event_msg' and payload.get('type') in (
                        'task_started', 'task_complete', 'turn_aborted'):
                    last_event = {'type': payload['type'], 'timestamp': event.get('timestamp')}
            matches.append(dict(session_id=session_id, source=meta.get('source'),
                                originator=meta.get('originator'), cli_version=meta.get('cli_version'),
                                cwd=meta.get('cwd'), recorded_permissions=context,
                                last_recorded_event=last_event))
    if not matches:
        raise ValueError('No matching local rollout for this exact session ID; do not substitute --last')
    if len(matches) != 1:
        raise ValueError('Multiple matching rollouts; cannot choose session history safely')
    report = matches[0]
    report.update(
        ownership='unknown', desktop_origin_verified=False, ready_for_continuation=False,
        blockers=[
            'Recorded source/originator identifies creation, not the current desktop client.',
            'Saved completion events do not establish live idle state or exclusive ownership.',
            'Continuation requires a validated CLI/profile and successful native writer-lock acquisition.',
        ])
    return report


def verify_compatibility(binary):
    import subprocess
    from .desktop_permissions import TESTED_VERSION
    result = subprocess.run([binary, '--version'], capture_output=True, text=True, timeout=10)
    if result.returncode or result.stdout.strip() != f'codex-cli {TESTED_VERSION}':
        raise ValueError(f'Desktop adoption is validated only for Codex CLI {TESTED_VERSION}; revalidate other versions')


def validate_snapshot(snapshot, codex_home):
    from .desktop_permissions import filesystem_map
    current = inspect_session(codex_home, snapshot['session_id'])
    expected = snapshot['recorded_permissions']
    actual = current['recorded_permissions']
    if (not isinstance(actual, dict) or current['cwd'] != snapshot['cwd'] or actual.get('cwd') != expected.get('cwd')
            or filesystem_map(expected) != filesystem_map(actual)
            or actual.get('approval_policy') not in {expected.get('approval_policy'), 'never'}
            or actual.get('approvals_reviewer') != expected.get('approvals_reviewer')):
        raise ValueError('Desktop permissions or workspace changed after selection; inspect before continuing')
    return current


def initialize_desktop(run_dir, goal_file, session_id, codex_home, *, binary='codex', timezone_name=None,
                       reset_buffer=90, max_limit_retries=5):
    from .desktop_permissions import overrides
    from .goal import Goal
    from .state import State
    verify_compatibility(binary)
    report = inspect_session(codex_home, session_id)
    if report['originator'] != 'Codex Desktop':
        raise ValueError('This adapter requires an observed Codex Desktop-origin session')
    if not report['recorded_permissions']:
        raise ValueError('Session has no recorded permission context')
    overrides(report['recorded_permissions'])
    if report['recorded_permissions'].get('cwd') != report['cwd']:
        raise ValueError('Desktop workspace changed since session creation; select a consistent session')
    workspace = Path(report['cwd'])
    if not workspace.is_absolute() or not workspace.is_dir():
        raise ValueError('Desktop workspace is not available locally')
    run_dir = run_dir.resolve()
    if run_dir.is_relative_to(workspace.resolve()) or workspace.resolve().is_relative_to(run_dir):
        raise ValueError('Desktop runtime directory must be separate from the selected workspace')
    if (run_dir/'state.json').exists() or (run_dir/'loop.json').exists():
        raise ValueError('Run already exists; choose a new --run-dir')
    goal = Goal.read(goal_file)
    state = State(str(run_dir/'GOAL.md'), str(workspace), worker_session_id=report['session_id'],
                  desktop_snapshot=report, codex_home=str(codex_home.resolve()), timezone_name=timezone_name,
                  reset_buffer_seconds=reset_buffer, max_limit_retries=max_limit_retries)
    state.validate()
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir/'GOAL.md').write_text(goal.text, encoding='utf-8')
    state.save(run_dir/'state.json')
    return state
