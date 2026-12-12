"""Local audit log, terminal notifications, and launchd configuration."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
from .storage import save_json


def audit(run_dir, event, **details):
    with (run_dir / 'audit.jsonl').open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(dict(at=datetime.now(timezone.utc).isoformat(), event=event, **details)) + '\n')
        stream.flush()
        os.fsync(stream.fileno())


def notify_terminal(run_dir, state):
    if state.phase not in {'done', 'failed', 'escalated', 'capped'}:
        return
    key = hashlib.sha256(json.dumps([state.phase, state.cycle, state.last_checkpoint, state.last_error]).encode()).hexdigest()
    receipt = run_dir / 'notification.json'
    if receipt.exists() and json.loads(receipt.read_text()).get('key') == key:
        return
    message = f'Agent loop {state.phase}; cycle {state.cycle}. See {run_dir}'
    status = 'disabled'
    if state.notifications and sys.platform == 'darwin' and shutil.which('osascript'):
        script = 'on run argv\ndisplay notification (item 1 of argv) with title "Codex Agent Loop"\nend run'
        try:
            result = subprocess.run(['osascript', '-e', script, message], capture_output=True, text=True, timeout=10)
            status = 'requested' if result.returncode == 0 else 'failed'
        except (OSError, subprocess.TimeoutExpired):
            status = 'failed'
    audit(run_dir, 'terminal', phase=state.phase, cycle=state.cycle, notification=status)
    save_json(receipt, dict(key=key, status=status))


def export_launchd(run_dir, *, binary='codex'):
    from .loop import LoopState
    LoopState.load(run_dir / 'loop.json')
    executable = shutil.which(binary)
    if not executable:
        raise ValueError('Codex executable not found')
    label = 'local.codex-agent-loop.' + hashlib.sha256(str(run_dir).encode()).hexdigest()[:12]
    project = Path(__file__).resolve().parent.parent
    value = dict(Label=label, ProgramArguments=[sys.executable, '-m', 'agent_loop', '--run-dir', str(run_dir),
                                                'run', '--codex', str(Path(executable).absolute())],
                 WorkingDirectory=str(project), RunAtLoad=True, StartInterval=60,
                 ProcessType='Background', ExitTimeOut=15,
                 StandardOutPath=str(run_dir / 'launchd.stdout.log'),
                 StandardErrorPath=str(run_dir / 'launchd.stderr.log'),
                 EnvironmentVariables={'PATH': os.environ.get('PATH', '/usr/bin:/bin'),
                                       'CODEX_HOME': os.environ.get('CODEX_HOME', str(Path.home()/'.codex'))})
    path = run_dir / f'{label}.plist'
    with path.open('wb') as stream:
        plistlib.dump(value, stream)
    return path
