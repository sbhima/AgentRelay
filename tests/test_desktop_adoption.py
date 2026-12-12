import copy
import json
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from agent_loop.desktop import initialize_desktop, validate_snapshot, verify_compatibility
from agent_loop.desktop_permissions import overrides, filesystem_map, compare_permissions
from agent_loop.recovery import execute
from agent_loop.runner import Result, command
from agent_loop.state import State
from test_recovery import Clock

SID = '00000000-0000-0000-0000-000000000001'


def context(workspace):
    return dict(cwd=str(workspace), approval_policy='on-request', approvals_reviewer='user',
                permission_profile=dict(type='managed', network='restricted', file_system=dict(
                    type='restricted', entries=[
                        dict(path=dict(type='special', value=dict(kind='root')), access='read'),
                        dict(path=dict(type='path', path=str(workspace)), access='write'),
                        dict(path=dict(type='path', path=str(workspace / '.git')), access='read',
                             missing_path_behavior='skip')
                    ])))


class DesktopAdoptionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.workspace = self.root / 'workspace'; self.workspace.mkdir()
        self.home = self.root / 'home'; (self.home / 'sessions').mkdir(parents=True)
        self.rollout = self.home / 'sessions' / f'rollout-{SID}.jsonl'
        self.context = context(self.workspace)
        self.write_context(self.context)
        self.goal = self.root / 'goal.md'
        self.goal.write_text('# Goal\nContext check\n## Done when\n- [ ] Reply received\n## Verifier\n- command: `true`\n')
        self.run = self.root / 'run'
        self.version = patch('agent_loop.desktop.verify_compatibility'); self.version.start()
        self.addCleanup(self.version.stop)

    def write_context(self, ctx):
        rows = [dict(type='session_meta', payload=dict(id=SID, cwd=str(self.workspace),
                 source='vscode', originator='Codex Desktop')), dict(type='turn_context', payload=ctx)]
        self.rollout.write_text(''.join(json.dumps(row)+'\n' for row in rows))

    def initialize(self):
        return initialize_desktop(self.run, self.goal, SID, self.home)

    def test_init_pins_session_workspace_and_goal(self):
        state = self.initialize()
        self.assertEqual(state.worker_session_id, SID)
        self.assertEqual(state.workspace, str(self.workspace))
        self.assertEqual(Path(state.goal_file).read_text(), self.goal.read_text())
        self.assertEqual(state.codex_home, str(self.home))
        self.assertEqual(list(self.workspace.iterdir()), [])

    def test_workspace_drift_and_nested_runtime_refused(self):
        self.context['cwd'] = str(self.root); self.write_context(self.context)
        with self.assertRaisesRegex(ValueError, 'workspace changed'): self.initialize()
        self.context['cwd'] = str(self.workspace); self.write_context(self.context)
        with self.assertRaisesRegex(ValueError, 'separate'):
            initialize_desktop(self.workspace / 'run', self.goal, SID, self.home)

    def test_explicit_profile_retains_nested_protection(self):
        args = command('codex', 'read-only', SID, desktop_context=self.context)
        self.assertNotIn('--sandbox', args)
        self.assertEqual(args[args.index('resume')+1], SID)
        setting = next(a for a in args if a.startswith('permissions.'))
        fs = tomllib.loads(setting)['permissions']['agentrelay_desktop_snapshot']['filesystem']
        self.assertEqual(fs, filesystem_map(self.context))
        self.assertEqual(args[args.index('--ask-for-approval')+1], 'never')

    def test_unsupported_profiles_fail_closed(self):
        for change in ('network', 'glob', 'write_skip', 'root', 'reviewer'):
            ctx = copy.deepcopy(self.context)
            entries = ctx['permission_profile']['file_system']['entries']
            if change == 'network': ctx['permission_profile']['network'] = 'enabled'
            elif change == 'glob': entries[1]['path']['path'] += '/*'
            elif change == 'write_skip': entries[1]['missing_path_behavior'] = 'skip'
            elif change == 'root': entries[0]['access'] = 'write'
            else: ctx['approvals_reviewer'] = 'unknown'
            with self.subTest(change=change), self.assertRaises(ValueError): overrides(ctx)

    def test_permission_comparison_allows_only_stricter_approvals(self):
        actual = copy.deepcopy(self.context)
        self.assertFalse(compare_permissions(self.context, actual))
        actual['approval_policy'] = 'never'
        self.assertTrue(compare_permissions(self.context, actual))
        actual['permission_profile']['file_system']['entries'].pop()
        self.assertFalse(compare_permissions(self.context, actual))

    def test_drift_stops_before_runner(self):
        state = self.initialize()
        self.context['permission_profile']['file_system']['entries'].pop()
        self.write_context(self.context)
        with patch('agent_loop.recovery.run_turn') as runner:
            with self.assertRaisesRegex(ValueError, 'permissions or workspace changed'):
                execute(self.run/'state.json', runner=runner, awake=False)
            runner.assert_not_called()
        self.assertEqual(State.load(self.run/'state.json').phase, 'failed')

    def test_missing_context_refused(self):
        state = self.initialize()
        self.rollout.write_text(self.rollout.read_text().splitlines()[0]+'\n')
        with self.assertRaisesRegex(ValueError, 'permissions or workspace changed'):
            validate_snapshot(state.desktop_snapshot, self.home)

    def test_busy_stops_and_explicit_resume_preserves_prompt(self):
        self.initialize(); calls = []
        def runner(**kw):
            calls.append(kw)
            if len(calls) == 1:
                kw['output_dir'].mkdir()
                (kw['output_dir']/'stderr.log').write_text('thread/resume: already has an active writer')
                return Result(session_id=SID, error='conflict', returncode=1)
            self.context['approval_policy'] = 'never'; self.write_context(self.context)
            return Result(session_id=SID, completed=True, turn_started=True, returncode=0)
        path = self.run/'state.json'
        state = execute(path, runner=runner, awake=False)
        self.assertEqual(state.phase, 'desktop_busy'); self.assertEqual(len(calls), 1)
        state = execute(path, runner=runner, awake=False, resume=True)
        self.assertEqual(state.phase, 'awaiting_review')
        self.assertEqual(calls[0]['prompt'], calls[1]['prompt'])
        self.assertEqual(calls[1]['session_id'], SID)
        self.assertEqual(calls[1]['codex_home'], self.home)

    def test_quota_wait_restart_keeps_desktop_profile(self):
        self.initialize(); clock = Clock(); calls = []
        def runner(**kw):
            calls.append(kw)
            self.context['approval_policy'] = 'never'; self.write_context(self.context)
            if len(calls) == 1:
                return Result(session_id=SID, turn_started=True, error='limit', returncode=1,
                    terminal_error=dict(code='usage_limit_exceeded', resets_at=clock.now().timestamp()+300))
            return Result(session_id=SID, turn_started=True, completed=True, returncode=0)
        path = self.run/'state.json'
        with self.assertRaises(KeyboardInterrupt):
            execute(path, runner=runner, awake=False, clock=clock.now,
                    sleep=lambda seconds: (_ for _ in ()).throw(KeyboardInterrupt()))
        self.assertEqual(State.load(path).phase, 'waiting_for_limit')
        state = execute(path, runner=runner, awake=False, resume=True, clock=clock.now, sleep=clock.sleep)
        self.assertEqual(state.phase, 'awaiting_review')
        self.assertEqual([c['session_id'] for c in calls], [SID, SID])
        self.assertEqual(calls[0]['desktop_context'], calls[1]['desktop_context'])

    def test_unvalidated_cli_version_refused(self):
        with patch('subprocess.run') as run:
            run.return_value.returncode = 0; run.return_value.stdout = 'codex-cli 9.0.0'
            with self.assertRaisesRegex(ValueError, 'validated only'): verify_compatibility('codex')
