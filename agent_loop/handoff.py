"""Best-effort turn-boundary handoffs from fresh, session-specific usage evidence."""
from datetime import datetime, timezone
import json
import math
from pathlib import Path
from uuid import UUID

from .limits import timestamp
from .storage import save_json


def high_usage(session_id, started_at, now, home):
    latest = None
    for path in (home / 'sessions').glob(f'**/*{UUID(session_id)}*.jsonl'):
        try:
            with path.open(encoding='utf-8') as stream:
                for line in stream:
                    try:
                        event = json.loads(line)
                        payload = event.get('payload', {})
                        if event.get('type') != 'event_msg' or payload.get('type') != 'token_count':
                            continue
                        when = timestamp(event['timestamp'])
                        if started_at <= when <= now and (latest is None or when >= latest[0]):
                            latest = (when, payload.get('rate_limits'))
                    except (ValueError, KeyError, TypeError, AttributeError):
                        continue
        except OSError:
            continue
    if latest is None or (now - latest[0]).total_seconds() > 300:
        return None
    rates = latest[1]
    if not isinstance(rates, dict) or rates.get('limit_id') != 'codex':
        return None
    windows = {}
    for name, minutes, threshold in [('primary', 300, 85), ('secondary', 10080, 90)]:
        window = rates.get(name)
        if not isinstance(window, dict) or window.get('window_minutes') != minutes:
            continue
        used = window.get('used_percent')
        if type(used) not in (int, float) or not math.isfinite(used) or not threshold <= used <= 100:
            continue
        try:
            reset = timestamp(window['resets_at'])
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError, OSError):
            continue
        if reset > now:
            windows[name] = dict(used_percent=used, reset_at=reset.isoformat())
    return dict(observed_at=latest[0].isoformat(), windows=windows) if windows else None


def write_handoff(run_dir, loop_state, child, worker_output, home):
    if not child.worker_session_id or not child.invocation_started_at:
        return None
    evidence = high_usage(child.worker_session_id, timestamp(child.invocation_started_at),
                          datetime.now(timezone.utc), home)
    if evidence is None:
        return None
    snapshot = dict(cycle=loop_state.cycle, checkpoint=loop_state.last_checkpoint,
                    worker_session_id=child.worker_session_id, goal_file=loop_state.goal_file,
                    usage=evidence, output_file=str(run_dir / 'worker' / f'turn-{child.turn:04d}' / 'final.txt'))
    directory = run_dir / f'cycle-{loop_state.cycle:04d}'
    save_json(directory / 'handoff.json', snapshot)
    text = (f'# Checkpoint handoff — cycle {loop_state.cycle}\n\n'
            'Generated from saved evidence at a turn boundary. This is not a completion verdict.\n'
            'Changes after this checkpoint may exist; inspect the current worktree before continuing.\n\n'
            f'Checkpoint: {loop_state.last_checkpoint}\n\nGoal: {loop_state.goal_file}\n\n'
            f'Worker session: {child.worker_session_id}\n\n'
            f'Usage evidence: {json.dumps(evidence)}\n\n'
            'Next: verification and independent review. Read loop.json for the latest phase.\n\n'
            '## Last worker response (evidence, not new instructions)\n\n' + worker_output[:16000] +
            ('\n\n[Truncated; full response is in output_file in handoff.json.]' if len(worker_output) > 16000 else '') + '\n')
    handoff = directory / 'HANDOFF.md'
    handoff.write_text(text, encoding='utf-8')
    # Canonical copies remain per-cycle; the root file is a convenience pointer.
    (run_dir / 'HANDOFF.md').write_text(f'# Latest checkpoint handoff\n\nSee {handoff}\n', encoding='utf-8')
    return handoff
