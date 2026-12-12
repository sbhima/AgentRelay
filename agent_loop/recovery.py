"""Run a worker turn, waiting and resuming only for positively identified limits."""
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
import os
import shutil
import subprocess
import sys
import time

from .goal import Goal
from .limits import UTC, detect, rollout_error, timestamp
from .runner import run_turn
from .state import State
from .reconcile import receipt


def now():
    return datetime.now(UTC)


@contextmanager
def keep_awake(enabled):
    process = None
    if enabled and sys.platform == 'darwin' and shutil.which('caffeinate'):
        process = subprocess.Popen(['caffeinate', '-i', '-w', str(os.getpid())],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        yield
    finally:
        if process is not None:
            if process.poll() is None:
                process.terminate()
            process.wait()


def wait_until(deadline, *, clock=now, sleep=time.sleep):
    while True:
        remaining = (deadline - clock()).total_seconds()
        if remaining <= 0:
            return
        sleep(min(remaining, 30))


def execute(path: Path, *, prompt=None, binary='codex', resume=False,
            awake=True, clock=now, sleep=time.sleep, runner=run_turn,
            codex_home=None):
    """Caller holds the per-run lock throughout execution and waiting."""
    state = State.load(path)
    if resume:
        if state.phase not in {'waiting_for_limit', 'running', 'desktop_busy'}:
            raise ValueError(f'Cannot resume phase {state.phase}; only saved limit waits, interrupted runs, or desktop handoffs are recoverable')
    else:
        if state.phase not in {'ready', 'awaiting_review'}:
            raise ValueError(f'Run is {state.phase}; inspect logs before recovery')
        if state.turn and not prompt:
            raise ValueError('Continuation requires --prompt')
        state.pending_prompt = prompt or Goal.read(Path(state.goal_file)).text
        state.limit_retries = 0
    home = codex_home or Path(state.codex_home or os.environ.get('CODEX_HOME', Path.home() / '.codex'))
    recovered = receipt(path, state) if state.phase == 'running' else None
    while True:
        if state.wall_deadline and clock() >= timestamp(state.wall_deadline):
            state.phase = 'failed'
            state.last_error = 'Wall-clock deadline reached'
            state.save(path)
            return state
        if state.phase == 'waiting_for_limit':
            if state.limit_retries >= state.max_limit_retries:
                state.phase = 'limit_paused'
                state.last_error = 'Usage-limit retry cap reached'
                state.save(path)
                return state
            deadline = timestamp(state.limit_reset_at) + timedelta(seconds=state.reset_buffer_seconds)
            print(f'Waiting until {deadline.isoformat()} for session {state.worker_session_id}', flush=True)
            # Ctrl-C here deliberately leaves the saved waiting state intact.
            with keep_awake(awake):
                stop_at = min(deadline, timestamp(state.wall_deadline)) if state.wall_deadline else deadline
                wait_until(stop_at, clock=clock, sleep=sleep)
            if state.wall_deadline and clock() >= timestamp(state.wall_deadline):
                state.phase = 'failed'
                state.last_error = 'Wall-clock deadline reached during quota wait'
                state.save(path)
                return state
            state.limit_retries += 1
        if recovered is None:
            state.turn += 1
            state.phase = 'running'
            state.limit_reset_at = None
            state.limit_source = None
            state.last_error = None
            state.invocation_started_at = clock().isoformat()
            state.save(path)
        started_at = timestamp(state.invocation_started_at) if state.invocation_started_at else clock()

        def capture(session_id):
            if state.desktop_snapshot and session_id != state.desktop_snapshot['session_id']:
                raise ValueError('Codex returned a different desktop session ID')
            state.worker_session_id = session_id
            state.save(path)

        try:
            schema_args = {"output_schema": Path(state.output_schema)} if state.output_schema else {}
            if state.desktop_snapshot is not None:
                from .desktop import validate_snapshot, verify_compatibility
                verify_compatibility(binary)
                validate_snapshot(state.desktop_snapshot, home)
                schema_args.update(desktop_context=state.desktop_snapshot['recorded_permissions'], codex_home=home)
            remaining = (timestamp(state.wall_deadline) - clock()).total_seconds() if state.wall_deadline else state.turn_timeout
            result = recovered or runner(**schema_args, prompt=state.pending_prompt, workspace=Path(state.workspace),
                            output_dir=path.parent / f'turn-{state.turn:04d}',
                            sandbox=state.sandbox, session_id=state.worker_session_id,
                            binary=binary, on_session=capture, timeout=min(state.turn_timeout, max(0.01, remaining)))
            recovered = None
            if state.desktop_snapshot is not None and result.error and not result.turn_started:
                stderr_path = path.parent / f'turn-{state.turn:04d}' / 'stderr.log'
                stderr = stderr_path.read_text(errors='replace')[-16000:] if stderr_path.exists() else ''
                if 'thread/resume' in stderr and ('already has an active writer' in stderr or ' is archived.' in stderr):
                    state.phase = 'desktop_busy'
                    state.last_error = 'Desktop session is owned or archived. Release it in the app; then use resume. No turn was started.'
                    state.save(path)
                    return state
            if state.desktop_snapshot is not None and result.turn_started:
                from .desktop_permissions import compare_permissions
                actual = validate_snapshot(state.desktop_snapshot, home)['recorded_permissions']
                if not compare_permissions(state.desktop_snapshot['recorded_permissions'], actual):
                    raise ValueError('Desktop permission verification failed after continuation')

            if not result.error:
                state.phase = 'awaiting_review'
                state.pending_prompt = None
                state.save(path)
                return state
            state.last_error = result.error
            limit = None
            # The rollout has the structured error code missing from some exec streams.
            if state.worker_session_id:
                error = rollout_error(state.worker_session_id, started_at, home)
                if error:
                    limit = detect(error, observed_at=clock(), timezone_name=state.timezone_name,
                                   source='rollout')
                    # Explicit non-limit error is authoritative.
                    if error.get('codex_error_info', error.get('code')) not in (None, 'usage_limit_exceeded'):
                        state.phase = 'failed'
                        state.save(path)
                        return state
            if limit is None and result.terminal_error:
                limit = detect(result.terminal_error, observed_at=clock(),
                               timezone_name=state.timezone_name, source='exec')
            if limit is None:
                state.phase = 'failed'
            else:
                state.limit_source = limit.source
                state.limit_reset_at = limit.reset_at.isoformat() if limit.reset_at else None
                if not state.worker_session_id or not limit.reset_at:
                    state.phase = 'limit_paused'
                    state.last_error += '; no unambiguous reset or resumable session'
                elif limit.reset_at + timedelta(seconds=state.reset_buffer_seconds) <= clock():
                    state.phase = 'limit_paused'
                    state.last_error += '; reported reset plus buffer is already past'
                else:
                    state.phase = 'waiting_for_limit'
                    state.pending_prompt = 'Continue the interrupted task in this session. Preserve its goal and constraints.'
                    if state.handoff_file and Path(state.handoff_file).is_file():
                        state.pending_prompt += f' Checkpoint handoff: {state.handoff_file}. Inspect current work; the handoff may precede the interruption.'
            state.save(path)
        except BaseException as error:
            state.phase = 'failed'
            state.last_error = str(error) or type(error).__name__
            state.save(path)
            raise
        if state.phase != 'waiting_for_limit':
            return state
