#!/usr/bin/env python3
"""Offline end-to-end demo using a synthetic Codex CLI; no model calls or credentials."""
import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='New directory for source, run, and evidence')
    args = parser.parse_args()
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=False)
    source = root / 'source'
    source.mkdir()
    env = dict(os.environ, CODEX_HOME=str(root / 'synthetic-codex-home'))
    env['PATH'] = str(Path(sys.executable).parent) + os.pathsep + env.get('PATH', '')

    def invoke(argv, cwd=root, timeout=30):
        result = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
        if result.returncode:
            raise RuntimeError(f'{argv[0]} exited {result.returncode}: {result.stdout}\n{result.stderr}')
        return result.stdout

    for argv in (['init'], ['config', 'user.name', 'Agent Loop Offline Demo'],
                 ['config', 'user.email', 'demo@example.invalid']):
        invoke(['git', *argv], cwd=source)
    (source / 'answer.txt').write_text('0\n')
    invoke(['git', 'add', '.'], cwd=source)
    invoke(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgsign=false', 'commit', '-m', 'Demo baseline'], cwd=source)
    initial_head = invoke(['git', 'rev-parse', 'HEAD'], cwd=source).strip()
    goal = root / 'GOAL.md'
    goal.write_text(f'''# Goal
Set answer.txt to exactly 2 followed by a newline.
# Done when
- [ ] answer.txt has the expected bytes.
# Verifier
- command: `"{sys.executable}" -c "from pathlib import Path; assert Path('answer.txt').read_bytes() == bytes([50,10])"`
# Constraints
- Only change answer.txt. Do not commit or push.
''')
    fake = root / 'synthetic-codex'
    fake.write_text('''#!/usr/bin/env python3
import json,os,sys,time
from datetime import datetime,timezone
from pathlib import Path
from uuid import uuid4
prompt=sys.stdin.read()
review='--output-schema' in sys.argv
resume='resume' in sys.argv
sid=sys.argv[sys.argv.index('resume')+1] if resume else str(uuid4())
with Path(CALLS).open('a') as stream:
 stream.write(json.dumps(dict(role='reviewer' if review else 'worker',resume=resume,session_id=sid))+'\\n')
print(json.dumps({'type':'thread.started','thread_id':sid}),flush=True)
if not review:
 value='2\\n' if 'verifier failed' in prompt else '1\\n'
 Path('answer.txt').write_text(value)
 if not resume:
  print(json.dumps({'type':'turn.failed','error':{'code':'usage_limit_exceeded','resets_at':time.time()+2}}),flush=True)
  sys.exit(1)
 events=Path(os.environ['CODEX_HOME'])/'sessions';events.mkdir(parents=True,exist_ok=True)
 record=dict(timestamp=datetime.now(timezone.utc).isoformat(),type='event_msg',payload=dict(type='token_count',rate_limits=dict(limit_id='codex',primary=dict(used_percent=95,window_minutes=300,resets_at=time.time()+3600))))
 with (events/f'rollout-{sid}.jsonl').open('a') as stream: stream.write(json.dumps(record)+'\\n')
 text='Synthetic worker completed a step'
else:
 text=json.dumps(dict(status='done',risk='low',next_prompt='',reason='Synthetic reviewer claims completion; verifier remains authoritative'))
print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':text}}),flush=True)
print(json.dumps({'type':'turn.completed'}),flush=True)
'''.replace('CALLS', repr(str(root / 'calls.jsonl'))))
    fake.chmod(0o700)
    run = root / 'run'
    cli = [sys.executable, '-m', 'agent_loop', '--run-dir', str(run)]
    invoke(cli + ['loop-init', '--goal', str(goal), '--workspace', str(source),
                  '--max-cycles', '3', '--reset-buffer', '0', '--no-notifications'])
    command = cli + ['run', '--codex', str(fake), '--no-caffeinate']
    child_path = run / 'worker/state.json'
    with (root / 'before-restart.log').open('w') as log:
        process = subprocess.Popen(command, cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            end = time.monotonic() + 15
            while time.monotonic() < end:
                child = json.loads(child_path.read_text())
                if child['phase'] == 'waiting_for_limit':
                    break
                if process.poll() is not None:
                    raise RuntimeError('Demo exited before waiting; inspect before-restart.log')
                time.sleep(.02)
            else:
                raise RuntimeError('Demo did not enter a quota wait')
            session = child['worker_session_id']
            process.send_signal(signal.SIGTERM)
            if process.wait(timeout=10) != 130:
                raise RuntimeError('Expected a clean interruption of the saved wait')
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
    (root / 'after-restart.log').write_text(invoke(command))
    state = json.loads((run / 'loop.json').read_text())
    child = json.loads(child_path.read_text())
    checks = dict(verified_done=state['phase'] == 'done',
                  two_cycles=state['cycle'] == 2,
                  same_worker=child['worker_session_id'] == session,
                  false_done_rejected=state['history'][0]['verifier_passed'] is False,
                  source_unchanged=(source/'answer.txt').read_text() == '0\n' and
                    invoke(['git','rev-parse','HEAD'],cwd=source).strip() == initial_head,
                  handoff_written=(run/'cycle-0001/HANDOFF.md').is_file())
    report = dict(synthetic=True, checks=checks, run_directory=str(run), checkpoint=state['last_checkpoint'])
    (root / 'demo-result.json').write_text(json.dumps(report, indent=2)+'\n')
    print(json.dumps(report, indent=2))
    return 0 if all(checks.values()) else 1


if __name__ == '__main__':
    raise SystemExit(main())
