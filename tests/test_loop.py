from pathlib import Path
import json
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4
from unittest.mock import patch

from agent_loop.checkpoint import git
from agent_loop.loop import LoopState, initialize, run_loop
from agent_loop.review import parse_decision
from agent_loop.runner import command
from agent_loop.state import State
from agent_loop.verifier import verify


def decision(status='done', risk='low', next_prompt=''):
    return json.dumps(dict(status=status, risk=risk, reason='Checked the goal and evidence', next_prompt=next_prompt))


class ContractTests(unittest.TestCase):
    def test_rejects_invalid_decisions(self):
        for text in ('{}', '```json\n{}\n```', decision('continue'), decision(risk='unknown'),
                     '{"status":"done","status":"continue","risk":"low","reason":"ok","next_prompt":"fix"}',
                     decision().replace('"reason": "Checked the goal and evidence"', '"reason": 4')):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_decision(text)
        self.assertEqual(parse_decision(decision('continue', next_prompt='Fix the result'))['status'], 'continue')

    def test_schema_flag_on_start_and_resume(self):
        schema = Path('/tmp/review-schema.json')
        for session in (None, str(uuid4())):
            args = command('codex', 'read-only', session, schema)
            self.assertEqual(args[args.index('--output-schema') + 1], str(schema.resolve()))

    def test_verifier_failure_missing_command_and_timeout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = verify([(sys.executable, '-c', 'raise SystemExit(2)'),
                             ('/no/such/executable',),
                             (sys.executable, '-c', 'import time; time.sleep(10)')], root, root / 'checks', timeout=0.2)
            self.assertFalse(result['passed'])
            self.assertEqual(result['checks'][0]['returncode'], 2)
            self.assertIsNone(result['checks'][1]['returncode'])
            self.assertTrue(result['checks'][2]['timed_out'])

    def test_verifier_does_not_interpret_shell_operators(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = verify([(sys.executable, '-c', 'import sys; assert sys.argv[1] == "$(touch bad)"',
                              '$(touch bad)')], root, root / 'checks')
            self.assertTrue(result['passed'])
            self.assertFalse((root / 'bad').exists())


class LoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.source = self.root / 'source'
        self.source.mkdir()
        git(self.source, 'init')
        git(self.source, 'config', 'user.name', 'Loop Test')
        git(self.source, 'config', 'user.email', 'loop@example.invalid')
        (self.source / 'answer.txt').write_text('0')
        git(self.source, 'add', '.')
        git(self.source, 'commit', '-m', 'Initial toy repository')
        self.base = git(self.source, 'rev-parse', 'HEAD')
        self.goal = self.root / 'goal.md'
        self.goal.write_text(f'''# Goal
Write 2 to answer.txt.
# Done when
- [ ] answer.txt contains 2.
# Verifier
- command: `{sys.executable} -c "from pathlib import Path; assert Path('answer.txt').read_text() == '2'"`
# Constraints
- Do not edit tests or commit.
''')
        self.run = self.root / 'run'
        initialize(self.run, self.goal, self.source, max_cycles=3, notifications=False)
        self.calls = []

    def executor(self, workers=('2',), decisions=None):
        outputs = iter(decisions or [decision()])
        values = iter(workers)
        def execute(path, **kwargs):
            state = State.load(path)
            self.calls.append((path, kwargs, state.worker_session_id))
            state.worker_session_id = state.worker_session_id or str(uuid4())
            state.turn += 1
            if path.parent.name == 'worker':
                (Path(state.workspace) / 'answer.txt').write_text(next(values))
                text = 'Worker finished this step'
            else:
                self.assertEqual(state.sandbox, 'read-only')
                self.assertTrue(state.output_schema)
                text = next(outputs)
            state.phase = 'awaiting_review'
            output = path.parent / f'turn-{state.turn:04d}'
            output.mkdir()
            (output / 'final.txt').write_text(text)
            state.save(path)
            return state
        return execute

    def test_verified_done_and_source_untouched(self):
        result = run_loop(self.run, executor=self.executor())
        self.assertEqual(result.phase, 'done')
        self.assertEqual(git(self.source, 'rev-parse', 'HEAD'), self.base)
        self.assertEqual((self.source / 'answer.txt').read_text(), '0')
        self.assertNotEqual(result.last_checkpoint, self.base)
        worker = State.load(self.run / 'worker/state.json')
        reviewer = State.load(self.run / 'cycle-0001/reviewer/state.json')
        self.assertNotEqual(worker.worker_session_id, reviewer.worker_session_id)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(run_loop(self.run, executor=lambda *a, **kw: self.fail('done must not rerun')).phase, 'done')

    def test_done_with_failed_verifier_returns_to_same_worker(self):
        result = run_loop(self.run, executor=self.executor(workers=('1', '2'), decisions=[decision(), decision()]))
        self.assertEqual(result.phase, 'done')
        self.assertEqual(result.cycle, 2)
        self.assertFalse(result.history[0]['verifier_passed'])
        worker_calls = [c for c in self.calls if c[0].parent.name == 'worker']
        self.assertIn('verifier failed', worker_calls[1][1]['prompt'])
        self.assertIsNotNone(worker_calls[1][2])
        reviewer1 = State.load(self.run / 'cycle-0001/reviewer/state.json')
        reviewer2 = State.load(self.run / 'cycle-0002/reviewer/state.json')
        self.assertNotEqual(reviewer1.worker_session_id, reviewer2.worker_session_id)

    def test_continue_requires_next_cycle_even_if_checks_pass(self):
        result = run_loop(self.run, executor=self.executor(workers=('2', '2'), decisions=[
            decision('continue', next_prompt='Check the final criteria'), decision()]))
        self.assertEqual(result.cycle, 2)
        self.assertEqual(result.phase, 'done')

    def test_high_risk_escalates_even_if_done_and_passed(self):
        result = run_loop(self.run, executor=self.executor(decisions=[decision(risk='high')]))
        self.assertEqual(result.phase, 'escalated')
        self.assertEqual(len(self.calls), 2)

    def test_explicit_escalation(self):
        self.assertEqual(run_loop(self.run, executor=self.executor(decisions=[decision('escalate')])).phase, 'escalated')

    def test_bad_json_retried_once(self):
        result = run_loop(self.run, executor=self.executor(decisions=['not json', decision()]))
        self.assertEqual(result.phase, 'done')
        self.assertEqual(len(self.calls), 3)
        self.assertIsNotNone(self.calls[-1][2])

    def test_two_bad_decisions_escalate(self):
        result = run_loop(self.run, executor=self.executor(decisions=['not json', '{}']))
        self.assertEqual(result.phase, 'escalated')
        self.assertEqual(len(self.calls), 3)

    def test_cycle_cap(self):
        state = LoopState.load(self.run / 'loop.json')
        state.max_cycles = 1
        state.save(self.run / 'loop.json')
        result = run_loop(self.run, executor=self.executor(workers=('1',), decisions=[decision()]))
        self.assertEqual(result.phase, 'capped')
        self.assertEqual(result.cycle, 1)

    def test_goal_mutation_refused(self):
        with (self.run / 'GOAL.md').open('a') as stream:
            stream.write('\nNew requirement\n')
        with self.assertRaisesRegex(ValueError, 'Saved goal changed'):
            run_loop(self.run, executor=lambda *a, **kw: self.fail('must not run'))

    def test_reviewer_mutation_cannot_reach_done(self):
        original = self.executor()
        def executor(path, **kwargs):
            result = original(path, **kwargs)
            if path.parent.name == 'reviewer':
                (Path(result.workspace) / 'answer.txt').write_text('3')
            return result
        with self.assertRaisesRegex(ValueError, 'uncommitted changes'):
            run_loop(self.run, executor=executor)
        self.assertEqual(LoopState.load(self.run / 'loop.json').phase, 'failed')

    def test_completed_child_not_replayed_after_parent_restart(self):
        executor = self.executor()
        executor(self.run / 'worker/state.json', prompt='initial')
        result = run_loop(self.run, executor=executor)
        self.assertEqual(result.phase, 'done')
        self.assertEqual(len(self.calls), 2)

    def test_dirty_source_and_nested_run_refused(self):
        with self.assertRaisesRegex(ValueError, 'separate directory trees'):
            initialize(self.source / 'run', self.goal, self.source)
        (self.source / 'answer.txt').write_text('dirty')
        with self.assertRaisesRegex(ValueError, 'uncommitted changes'):
            initialize(self.root / 'other-run', self.goal, self.source)

    def test_reviewer_wait_reenters_only_reviewer(self):
        original = self.executor()
        def interrupted(path, **kwargs):
            if path.parent.name != 'reviewer':
                return original(path, **kwargs)
            state = State.load(path)
            state.worker_session_id = str(uuid4())
            state.phase = 'waiting_for_limit'
            state.limit_reset_at = '2026-12-04T12:00:00+00:00'
            state.pending_prompt = 'Continue review'
            state.save(path)
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            run_loop(self.run, executor=interrupted)
        self.assertEqual(LoopState.load(self.run / 'loop.json').phase, 'reviewing')
        result = run_loop(self.run, executor=original)
        self.assertEqual(result.phase, 'done')
        self.assertTrue(self.calls[-1][1]['resume'])
        self.assertEqual(len([c for c in self.calls if c[0].parent.name == 'worker']), 1)

    def test_full_cli_subprocess_with_reviewer_quota(self):
        fake = self.root / 'fake-codex'
        calls = self.root / 'calls.jsonl'
        fake.write_text('''#!/usr/bin/env python3
import json, sys, time
from pathlib import Path
from uuid import uuid4
prompt = sys.stdin.read()
review = '--output-schema' in sys.argv
resume = 'resume' in sys.argv
sid = sys.argv[sys.argv.index('resume') + 1] if resume else str(uuid4())
with Path(CALLS).open('a') as log:
 log.write(json.dumps(dict(review=review, resume=resume, session=sid))+'\\n')
print(json.dumps({'type':'thread.started','thread_id':sid}), flush=True)
if review and not resume:
 print(json.dumps({'type':'turn.failed','error':{'code':'usage_limit_exceeded','resets_at':time.time()+0.5}}), flush=True)
 sys.exit(1)
if review:
 assert '--output-schema' in sys.argv
 assert sys.argv[sys.argv.index('--sandbox')+1] == 'read-only'
 text = json.dumps(dict(status='done',next_prompt='',reason='Verifier passed',risk='low'))
else:
 Path('answer.txt').write_text('2')
 text = 'Implemented answer'
print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':text}}), flush=True)
print(json.dumps({'type':'turn.completed'}), flush=True)
'''.replace('CALLS', repr(str(calls))))
        fake.chmod(0o700)
        worker = State.load(self.run / 'worker/state.json')
        worker.reset_buffer_seconds = 0
        worker.save(self.run / 'worker/state.json')
        result = subprocess.run([sys.executable, '-m', 'agent_loop', '--run-dir', str(self.run),
                                 'run', '--codex', str(fake), '--no-caffeinate'],
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(LoopState.load(self.run / 'loop.json').phase, 'done')
        records = [json.loads(line) for line in calls.read_text().splitlines()]
        self.assertEqual(len(records), 3)
        self.assertNotEqual(records[0]['session'], records[1]['session'])
        self.assertEqual(records[1]['session'], records[2]['session'])
        self.assertTrue(records[2]['resume'])
