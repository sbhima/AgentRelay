from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
import fcntl
import json
import plistlib
import select
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import test_loop
from agent_loop.checkpoint import checkpoint, git
from agent_loop.loop import LoopState, run_loop
from agent_loop.operations import export_launchd
from agent_loop.reconcile import ActiveInvocationError, receipt
from agent_loop.recovery import execute
from agent_loop.runner import Result, run_turn
from agent_loop.sessions import inventory
from agent_loop.state import State
from agent_loop.storage import save_json


class HardeningTests(unittest.TestCase):
    setUp = test_loop.LoopTests.setUp
    executor = test_loop.LoopTests.executor

    def test_wall_cap_prevents_launch(self):
        state = LoopState.load(self.run / 'loop.json')
        state.started_at = (datetime.now(timezone.utc)-timedelta(days=8)).isoformat()
        state.save(self.run / 'loop.json')
        result = run_loop(self.run, executor=lambda *a, **k: self.fail('must not launch'))
        self.assertEqual(result.phase, 'capped')

    def test_same_failure_three_cycles_escalates_before_third_review(self):
        result = run_loop(self.run, executor=self.executor(workers=('1','1','1'),
            decisions=[test_loop.decision(), test_loop.decision()]))
        self.assertEqual(result.phase, 'escalated')
        self.assertEqual(result.failure_streak, 3)
        self.assertEqual(len(self.calls), 5)

    def test_protected_path_stops_before_commit_and_verifier(self):
        state = LoopState.load(self.run / 'loop.json')
        state.protected_paths = ['answer.txt']
        state.save(self.run / 'loop.json')
        with patch('agent_loop.loop.verify') as verify:
            result = run_loop(self.run, executor=self.executor())
        self.assertEqual(result.phase, 'escalated')
        self.assertEqual(result.last_checkpoint, self.base)
        verify.assert_not_called()

    def test_recover_committed_checkpoint_without_duplicate_commit(self):
        state = LoopState.load(self.run / 'loop.json')
        (Path(state.workspace)/'answer.txt').write_text('2')
        journal = self.run / 'cycle-0001/checkpoint-intent.json'
        head = checkpoint(Path(state.workspace), state.branch, state.last_checkpoint, 1, 'reason', journal)
        recovered = checkpoint(Path(state.workspace), state.branch, state.last_checkpoint, 1, 'reason', journal)
        self.assertEqual(head, recovered)
        self.assertEqual(git(state.workspace,'rev-list','--count',f'{self.base}..HEAD'), '1')

    def test_unrelated_commit_not_accepted_as_checkpoint(self):
        state = LoopState.load(self.run / 'loop.json')
        (Path(state.workspace)/'answer.txt').write_text('2')
        journal = self.run / 'intent.json'
        checkpoint(Path(state.workspace), state.branch, state.last_checkpoint, 1, 'reason', journal)
        git(state.workspace,'commit','--allow-empty','-m','unrelated')
        with self.assertRaisesRegex(ValueError, 'does not match'):
            checkpoint(Path(state.workspace), state.branch, state.last_checkpoint, 1, 'reason', journal)

    def test_completed_receipt_recovers_without_another_model_call(self):
        path = self.run / 'worker/state.json'
        state = State.load(path)
        state.phase='running'; state.turn=1
        state.worker_session_id='00000000-0000-0000-0000-000000000001'
        state.pending_prompt='task'; state.save(path)
        output=path.parent/'turn-0001'; output.mkdir()
        save_json(output/'result.json', asdict(Result(session_id=state.worker_session_id,
                  completed=True, returncode=0, final_message='done')))
        result=execute(path, resume=True, runner=lambda **kw:self.fail('must not launch'))
        self.assertEqual(result.phase,'awaiting_review')
        self.assertEqual(result.turn,1)
        self.assertEqual((output/'final.txt').read_text(),'done')

    def test_live_process_lock_blocks_reconciliation(self):
        path=self.run/'worker/state.json'; state=State.load(path);state.turn=1
        output=path.parent/'turn-0001';output.mkdir()
        with (output/'process.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with self.assertRaises(ActiveInvocationError): receipt(path,state)

    def test_partial_event_stream_is_not_success(self):
        path=self.run/'worker/state.json';state=State.load(path);state.turn=1
        output=path.parent/'turn-0001';output.mkdir()
        (output/'events.jsonl').write_text('{"type":"turn.completed"}\n')
        with self.assertRaisesRegex(ValueError,'no durable result'): receipt(path,state)

    def test_hanging_worker_times_out_and_saves_receipt(self):
        fake=self.root/'hang'
        fake.write_text('#!/usr/bin/env python3\nimport time\ntime.sleep(60)\n')
        fake.chmod(0o700)
        result=run_turn(prompt='test',workspace=self.source,output_dir=self.root/'output',binary=str(fake),timeout=0.1)
        self.assertIn('timeout',result.error)
        self.assertTrue((self.root/'output/result.json').exists())

    def test_interrupted_verification_is_not_replayed(self):
        state=LoopState.load(self.run/'loop.json');state.phase='verifying';state.save(self.run/'loop.json')
        save_json(self.run/'cycle-0001/verification/intent.json',dict(checkpoint=state.last_checkpoint,goal=state.goal_sha256))
        with patch('agent_loop.loop.verify') as verify:
            with self.assertRaisesRegex(ValueError,'Interrupted verification'):
                run_loop(self.run)
            verify.assert_not_called()

    def test_terminal_audit_not_duplicated_on_service_poll(self):
        result=run_loop(self.run,executor=self.executor())
        count=(self.run/'audit.jsonl').read_text().count('"event": "terminal"')
        run_loop(self.run)
        self.assertEqual(count,1)
        self.assertEqual((self.run/'audit.jsonl').read_text().count('"event": "terminal"'),1)

    def test_launchd_plist_has_explicit_paths_and_no_restart_spin(self):
        path=export_launchd(self.run,binary=sys.executable)
        data=plistlib.loads(path.read_bytes())
        self.assertEqual(data['StartInterval'],60)
        self.assertNotIn('KeepAlive',data)
        self.assertTrue(Path(data['ProgramArguments'][0]).is_absolute())
        self.assertNotIn('AUTH_TOKEN',data['EnvironmentVariables'])

    def test_inventory_does_not_assume_idle_or_read_task_content(self):
        home=self.root/'codex';(home/'sessions').mkdir(parents=True)
        (home/'sessions/a.jsonl').write_text(json.dumps(dict(type='session_meta',payload=dict(
            id='sample',source='vscode',originator='codex_vscode',cli_version='test')))+'\nprivate task text')
        items=inventory(home)
        self.assertEqual(items[0]['ownership'],'unknown')
        self.assertNotIn('private',json.dumps(items))

    def test_process_restart_during_worker_wait(self):
        fake=self.root/'fake-restart'
        fake.write_text("""#!/usr/bin/env python3
import json,sys,time
from pathlib import Path
from uuid import uuid4
sys.stdin.read()
review='--output-schema' in sys.argv
resume='resume' in sys.argv
sid=sys.argv[sys.argv.index('resume')+1] if resume else str(uuid4())
print(json.dumps({'type':'thread.started','thread_id':sid}),flush=True)
if not review and not resume:
 print(json.dumps({'type':'turn.failed','error':{'code':'usage_limit_exceeded','resets_at':time.time()+2}}),flush=True)
 sys.exit(1)
if review:
 text=json.dumps(dict(status='done',risk='low',next_prompt='',reason='Verified'))
else:
 Path('answer.txt').write_text('2');text='Done'
print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':text}}),flush=True)
print(json.dumps({'type':'turn.completed'}),flush=True)
""")
        fake.chmod(0o700)
        child_path=self.run/'worker/state.json'
        child=State.load(child_path);child.reset_buffer_seconds=0;child.save(child_path)
        args=[sys.executable,'-m','agent_loop','--run-dir',str(self.run),'run','--codex',str(fake),'--no-caffeinate']
        process=subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            self.assertTrue(select.select([process.stdout],[],[],10)[0])
            self.assertIn('Waiting until',process.stdout.readline())
            process.terminate()
            process.communicate(timeout=10)
            self.assertEqual(process.returncode,130)
        finally:
            if process.poll() is None: process.kill();process.wait()
            process.stdout.close();process.stderr.close()
        paused=State.load(child_path)
        self.assertEqual(paused.phase,'waiting_for_limit')
        result=subprocess.run(args,capture_output=True,text=True,timeout=15)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertEqual(State.load(child_path).worker_session_id,paused.worker_session_id)
        self.assertEqual(State.load(child_path).turn,2)
        self.assertEqual(LoopState.load(self.run/'loop.json').phase,'done')

    def test_wall_deadline_stops_quota_wait_without_launch(self):
        from test_recovery import Clock, BASE
        clock=Clock()
        path=self.run/'worker/state.json';state=State.load(path)
        state.worker_session_id='00000000-0000-0000-0000-000000000001'
        state.pending_prompt='continue';state.phase='waiting_for_limit'
        state.limit_reset_at=(BASE+timedelta(days=7)).isoformat()
        state.wall_deadline=(BASE+timedelta(seconds=10)).isoformat();state.save(path)
        result=execute(path,resume=True,clock=clock.now,sleep=clock.sleep,awake=False,
                       runner=lambda **kw:self.fail('must not launch'))
        self.assertEqual(result.phase,'failed')
        self.assertIn('Wall-clock deadline',result.last_error)
        self.assertEqual(clock.now(),BASE+timedelta(seconds=10))

    def test_notification_uses_arguments_and_is_idempotent(self):
        from agent_loop.operations import notify_terminal
        state=LoopState.load(self.run/'loop.json');state.phase='done';state.notifications=True
        with patch('agent_loop.operations.sys.platform','darwin'), \
             patch('agent_loop.operations.shutil.which',return_value='/usr/bin/osascript'), \
             patch('agent_loop.operations.subprocess.run') as run:
            run.return_value.returncode=0
            notify_terminal(self.run,state);notify_terminal(self.run,state)
            run.assert_called_once()
            argv=run.call_args.args[0]
            self.assertEqual(argv[0],'osascript')
            self.assertNotIn(str(self.run),argv[2])
            self.assertIn(str(self.run),argv[3])
