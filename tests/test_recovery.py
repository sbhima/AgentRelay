from datetime import datetime, timedelta
from pathlib import Path
import fcntl
import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from agent_loop.limits import UTC, detect, rollout_error, timestamp
from agent_loop.recovery import execute, keep_awake, wait_until
from agent_loop.runner import Result
from agent_loop.state import State

SESSION = '01a21729-d9bd-7da0-a2ec-8d0a97a96334'
BASE = datetime(2026, 11, 27, 10, tzinfo=UTC)


class Clock:
    def __init__(self):
        self.time = BASE
        self.sleeps = []

    def now(self):
        return self.time

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.time += timedelta(seconds=seconds)


class LimitTests(unittest.TestCase):
    def detect(self, error, **kwargs):
        return detect(error, observed_at=kwargs.get('observed_at', BASE),
                      timezone_name=kwargs.get('zone', 'Asia/Kolkata'), source='test')

    def test_observed_rollout_message(self):
        fixture = json.loads(Path('tests/fixtures/observed-limit.json').read_text())
        limit = self.detect(fixture['payload']['error'], observed_at=timestamp(fixture['timestamp']))
        self.assertEqual(limit.reset_at, timestamp('2026-11-26T19:03:00+05:30'))

    def test_missing_timezone_pauses(self):
        limit = self.detect({'message': "You've hit your usage limit. try again at 7:03 PM."}, zone=None)
        self.assertIsNone(limit.reset_at)

    def test_absolute_short_and_weekly_reset(self):
        for days in (0, 7):
            reset = BASE + timedelta(days=days, hours=5)
            limit = self.detect({'code': 'usage_limit_exceeded', 'resets_at': reset.timestamp()})
            self.assertEqual(limit.reset_at, reset)

    def test_iso_message(self):
        limit = self.detect({'message': 'Usage limit exceeded; try again at 2026-12-04T15:30:00+05:30'})
        self.assertEqual(limit.reset_at, timestamp('2026-12-04T10:00:00Z'))

    def test_unknown_weekly_date_does_not_guess(self):
        limit = self.detect({'message': "You've hit your usage limit for this week; try again at 7:03 PM."})
        self.assertIsNone(limit.reset_at)

    def test_midnight_rollover(self):
        limit = self.detect({'message': "You've hit your usage limit. try again at 12:15 AM."},
                            observed_at=timestamp('2026-11-27T23:50:00+05:30'))
        self.assertEqual(limit.reset_at, timestamp('2026-11-28T00:15:00+05:30'))

    def test_invalid_or_naive_timestamp_does_not_guess(self):
        for value in ('bad', '2026-11-28T10:00:00', None, True):
            self.assertIsNone(self.detect({'code': 'usage_limit_exceeded', 'resets_at': value}).reset_at)

    def test_network_and_spend_errors_are_not_waitable(self):
        for error in ({'message': '429 Too many requests'}, {'message': 'Network timeout'},
                      {'code': 'api_key_spend_limit_exceeded', 'message': 'Usage limit exceeded'}):
            self.assertIsNone(self.detect(error))

    def test_dst_ambiguous_clock_pauses(self):
        limit = self.detect({'message': "You've hit your usage limit. try again at 1:30 AM."},
                            observed_at=timestamp('2026-11-01T00:10:00-04:00'), zone='America/New_York')
        self.assertIsNone(limit.reset_at)

    def test_latest_rollout_terminal_event_wins(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / 'sessions').mkdir()
            path = home / 'sessions' / f'rollout-{SESSION}.jsonl'
            def record(when, error):
                return json.dumps({'timestamp': when.isoformat(), 'type': 'event_msg',
                                   'payload': {'type': 'task_complete', 'error': error}}) + '\n'
            error = {'codex_error_info': 'usage_limit_exceeded'}
            path.write_text(record(BASE - timedelta(seconds=1), error))
            self.assertIsNone(rollout_error(SESSION, BASE, home))
            path.write_text(record(BASE, error) + record(BASE + timedelta(seconds=1), None) + '{partial')
            self.assertIsNone(rollout_error(SESSION, BASE, home))
            path.write_text(record(BASE, error))
            self.assertEqual(rollout_error(SESSION, BASE, home), error)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'state.json'
        self.clock = Clock()
        State(str(Path('examples/GOAL.md').resolve()), self.tmp.name,
              timezone_name='Asia/Kolkata').save(self.path)

    def execute(self, runner, **kwargs):
        return execute(self.path, runner=runner, clock=self.clock.now, sleep=self.clock.sleep,
                       awake=False, codex_home=Path(self.tmp.name), **kwargs)

    def limited(self, **kwargs):
        kwargs['on_session'](SESSION)
        return Result(session_id=SESSION, error='limit', returncode=1,
                      terminal_error={'code': 'usage_limit_exceeded',
                                      'resets_at': (self.clock.now() + timedelta(hours=5)).timestamp()})

    def waiting_state(self):
        state = State.load(self.path)
        state.worker_session_id = SESSION
        state.phase = 'waiting_for_limit'
        state.limit_reset_at = (BASE + timedelta(hours=5)).isoformat()
        state.pending_prompt = 'Continue interrupted work'
        state.save(self.path)
        return state

    def test_limit_wait_then_same_session_resume(self):
        calls = []
        def runner(**kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                return self.limited(**kwargs)
            self.assertEqual(self.clock.now(), BASE + timedelta(hours=5, seconds=90))
            self.assertEqual(kwargs['session_id'], SESSION)
            return Result(session_id=SESSION, completed=True, returncode=0)
        state = self.execute(runner)
        self.assertEqual(state.phase, 'awaiting_review')
        self.assertEqual(state.turn, 2)
        self.assertEqual(state.limit_retries, 1)
        self.assertLessEqual(max(self.clock.sleeps), 30)

    def test_restart_mid_wait_resumes_once(self):
        self.waiting_state()
        calls = []
        def runner(**kwargs):
            calls.append(kwargs['session_id'])
            self.assertGreaterEqual(self.clock.now(), BASE + timedelta(hours=5, seconds=90))
            return Result(session_id=SESSION, completed=True, returncode=0)
        self.execute(runner, resume=True)
        self.assertEqual(calls, [SESSION])

    def test_overdue_saved_wait_resumes_without_sleep(self):
        self.waiting_state()
        self.clock.time += timedelta(days=8)
        self.execute(lambda **kw: Result(session_id=SESSION, completed=True, returncode=0), resume=True)
        self.assertEqual(self.clock.sleeps, [])

    def test_interrupt_wait_preserves_state(self):
        self.waiting_state()
        with patch('agent_loop.recovery.wait_until', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.execute(lambda **kw: self.fail('must not launch'), resume=True)
        self.assertEqual(State.load(self.path).phase, 'waiting_for_limit')

    def test_unknown_reset_pauses(self):
        def runner(**kwargs):
            kwargs['on_session'](SESSION)
            return Result(error='limit', terminal_error={'code': 'usage_limit_exceeded'})
        state = self.execute(runner)
        self.assertEqual(state.phase, 'limit_paused')
        self.assertEqual(self.clock.sleeps, [])

    def test_missing_session_pauses(self):
        state = self.execute(lambda **kw: Result(error='limit', terminal_error={
            'code': 'usage_limit_exceeded', 'resets_at': (BASE + timedelta(hours=5)).timestamp()}))
        self.assertEqual(state.phase, 'limit_paused')

    def test_retry_cap_survives_reload(self):
        state = self.waiting_state()
        state.limit_retries = state.max_limit_retries
        state.save(self.path)
        state = self.execute(lambda **kw: self.fail('must not launch'), resume=True)
        self.assertEqual(state.phase, 'limit_paused')
        self.assertEqual(self.clock.sleeps, [])

    def test_repeated_limits_stop_at_cap(self):
        state = State.load(self.path)
        state.max_limit_retries = 2
        state.save(self.path)
        state = self.execute(self.limited)
        self.assertEqual(state.phase, 'limit_paused')
        self.assertEqual(state.turn, 3)

    def test_stale_running_state_never_replays(self):
        state = State.load(self.path)
        state.phase = 'running'
        state.save(self.path)
        with self.assertRaises(ValueError):
            self.execute(lambda **kw: self.fail('must not launch'), resume=True)

    def test_nonlimit_failure_stops(self):
        state = self.execute(lambda **kw: Result(error='network', terminal_error={'message': 'network'}))
        self.assertEqual(state.phase, 'failed')
        self.assertEqual(self.clock.sleeps, [])

    def test_past_reset_pauses_without_retry_storm(self):
        def runner(**kwargs):
            kwargs['on_session'](SESSION)
            return Result(error='limit', terminal_error={'code': 'usage_limit_exceeded',
                          'resets_at': (BASE - timedelta(hours=1)).timestamp()})
        self.assertEqual(self.execute(runner).phase, 'limit_paused')

    def test_lock_blocks_second_runner_but_status_works(self):
        with (self.path.parent / '.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            args = [sys.executable, '-m', 'agent_loop', '--run-dir', str(self.path.parent)]
            result = subprocess.run(args + ['turn'], capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn('Another process', result.stdout)
            result = subprocess.run(args + ['status'], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0)

    def test_weekly_wait_uses_full_timestamp(self):
        state = self.waiting_state()
        state.limit_reset_at = (BASE + timedelta(days=7)).isoformat()
        state.save(self.path)
        self.execute(lambda **kw: Result(session_id=SESSION, completed=True, returncode=0), resume=True)
        self.assertEqual(self.clock.now(), BASE + timedelta(days=7, seconds=90))

    def test_structured_nonquota_error_overrides_text(self):
        def runner(**kwargs):
            kwargs['on_session'](SESSION)
            return Result(error='limit-looking message', terminal_error={
                'message': "You've hit your usage limit. try again at 7:03 PM."})
        with patch('agent_loop.recovery.rollout_error', return_value={
                'codex_error_info': 'api_key_spend_limit_exceeded'}):
            self.assertEqual(self.execute(runner).phase, 'failed')
        self.assertEqual(self.clock.sleeps, [])

    def test_day_one_state_loads_with_safe_defaults(self):
        self.path.write_text(json.dumps({'goal_file': '/goal.md', 'workspace': self.tmp.name}))
        state = State.load(self.path)
        self.assertEqual(state.reset_buffer_seconds, 90)
        self.assertIsNone(state.timezone_name)

    def test_caffeinate_cleanup_on_interrupt(self):
        with patch('agent_loop.recovery.sys.platform', 'darwin'), \
             patch('agent_loop.recovery.shutil.which', return_value='/usr/bin/caffeinate'), \
             patch('agent_loop.recovery.subprocess.Popen') as popen:
            popen.return_value.poll.return_value = None
            with self.assertRaises(KeyboardInterrupt):
                with keep_awake(True):
                    raise KeyboardInterrupt
            popen.return_value.terminate.assert_called_once()
            popen.return_value.wait.assert_called_once()

    def test_real_subprocess_limit_and_resume(self):
        binary = self.path.parent / 'fake-codex'
        binary.write_text('''#!/usr/bin/env python3
import json, sys, time
sys.stdin.read()
session = "01a21729-d9bd-7da0-a2ec-8d0a97a96334"
print(json.dumps({"type":"thread.started", "thread_id":session}), flush=True)
if "resume" not in sys.argv:
 print(json.dumps({"type":"turn.failed", "error":{"code":"usage_limit_exceeded", "resets_at":time.time()+0.2}}), flush=True)
 sys.exit(1)
assert sys.argv[sys.argv.index("resume")+1] == session
print(json.dumps({"type":"turn.completed"}), flush=True)
''')
        binary.chmod(0o700)
        state = State.load(self.path)
        state.reset_buffer_seconds = 0
        state.save(self.path)
        result = subprocess.run([sys.executable, '-m', 'agent_loop', '--run-dir', str(self.path.parent),
                                 'turn', '--codex', str(binary), '--no-caffeinate'],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        state = State.load(self.path)
        self.assertEqual(state.worker_session_id, SESSION)
        self.assertEqual(state.turn, 2)
        self.assertTrue((self.path.parent / 'turn-0002/events.jsonl').exists())
