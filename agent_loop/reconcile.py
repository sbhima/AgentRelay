"""Recover only durable subprocess results; never infer success from a partial stream."""
import fcntl
import json
from .runner import Result


class ActiveInvocationError(ValueError):
    pass


def receipt(path, state):
    directory = path.parent / f'turn-{state.turn:04d}'
    if not directory.exists():
        raise ValueError('Interrupted invocation has no receipt; inspect before continuing')
    with (directory / 'process.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ActiveInvocationError('Prior invocation still owns its process lock; no duplicate launch') from None
        result_path = directory / 'result.json'
        if not result_path.exists():
            raise ValueError('Interrupted invocation has no durable result; refusing uncertain replay')
        result = Result(**json.loads(result_path.read_text()))
        if state.worker_session_id != result.session_id:
            raise ValueError('Receipt session does not match saved session')
        if not result.error and (not result.completed or result.returncode != 0 or not result.session_id):
            raise ValueError('Incomplete success receipt')
        (directory / "final.txt").write_text(result.final_message, encoding="utf-8")
        return result
