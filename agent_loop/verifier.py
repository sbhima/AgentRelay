"""Execute user-specified argv checks, without a shell or model."""
import os
from pathlib import Path
import signal
from datetime import datetime, timezone
import subprocess

from .storage import save_json
from .runner import stop_group


def verify(commands, workspace: Path, output_dir: Path, timeout: int = 300, deadline=None):
    output_dir.mkdir(parents=True, exist_ok=True)
    checks = []
    for index, command in enumerate(commands, 1):
        log = output_dir / f'check-{index}.log'
        if deadline is not None and datetime.now(timezone.utc) >= deadline:
            checks.append(dict(command=list(command), returncode=None, timed_out=True, log=str(log),
                               output_tail="Wall-clock deadline reached", output_truncated=False))
            break
        timed_out = False
        code = None
        with log.open('w', encoding='utf-8') as stream:
            try:
                process = subprocess.Popen(list(command), cwd=workspace, stdin=subprocess.DEVNULL,
                                           stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
                try:
                    remaining = max(0.01, (deadline - datetime.now(timezone.utc)).total_seconds()) if deadline else timeout
                    code = process.wait(timeout=min(timeout, remaining))
                except subprocess.TimeoutExpired:
                    timed_out = True
                    os.killpg(process.pid, signal.SIGKILL)
                    code = process.wait()
                except BaseException:
                    if process.poll() is None:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait()
                    raise
                finally:
                    stop_group(process)
            except OSError as error:
                stream.write(str(error))
        with log.open('rb') as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            stream.seek(max(0, size - 16_000))
            tail = stream.read().decode('utf-8', errors='replace')
        checks.append(dict(command=list(command), returncode=code, timed_out=timed_out,
                           log=str(log), output_tail=tail, output_truncated=size > 16_000))
    result = dict(passed=bool(checks) and all(c['returncode'] == 0 and not c['timed_out'] for c in checks),
                  checks=checks)
    save_json(output_dir / 'result.json', result)
    return result
