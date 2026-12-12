import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from agent_loop.desktop import inspect_session

SID='00000000-0000-0000-0000-000000000001'


class DesktopPreflightTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.home=Path(self.temp.name);(self.home/'sessions').mkdir()
        self.path=self.home/'sessions'/f'rollout-{SID}.jsonl'
        self.rows=[dict(type='session_meta',payload=dict(id=SID,source='vscode',originator='codex_vscode',
                       cli_version='test',cwd='/workspace')),
                   dict(type='turn_context',payload=dict(cwd='/workspace',approval_policy='on-request',
                       sandbox_policy={'type':'read-only'},developer_instructions='PRIVATE')),
                   dict(type='event_msg',payload=dict(type='task_complete',last_agent_message='PRIVATE'))]
        self.write()

    def write(self):
        self.path.write_text('\n'.join(json.dumps(row) for row in self.rows)+'\n')

    def test_saved_completion_never_grants_ownership(self):
        report=inspect_session(self.home,SID)
        self.assertEqual(report['ownership'],'unknown')
        self.assertFalse(report['ready_for_continuation'])
        self.assertFalse(report['desktop_origin_verified'])
        self.assertNotIn('PRIVATE',json.dumps(report))
        self.assertEqual(report['recorded_permissions']['approval_policy'],'on-request')

    def test_latest_permission_context_wins(self):
        self.rows.append(dict(type='turn_context',payload=dict(approval_policy='never',sandbox_policy={'type':'workspace-write'})))
        self.write()
        self.assertEqual(inspect_session(self.home,SID)['recorded_permissions']['sandbox_policy']['type'],'workspace-write')

    def test_filename_is_not_enough_to_identify_session(self):
        self.rows[0]['payload']['id']='different';self.write()
        with self.assertRaisesRegex(ValueError,'No matching'):inspect_session(self.home,SID)

    def test_duplicate_rollouts_refused(self):
        (self.home/'sessions'/f'copy-{SID}.jsonl').write_text(self.path.read_text())
        with self.assertRaisesRegex(ValueError,'Multiple matching'):inspect_session(self.home,SID)

    def test_invalid_id_and_missing_history_refused(self):
        for value in ('--last','not-a-uuid','00000000-0000-0000-0000-000000000002'):
            with self.assertRaises(ValueError):inspect_session(self.home,value)

    def test_partial_tail_does_not_erase_valid_metadata(self):
        with self.path.open('a') as f:f.write('{incomplete')
        self.assertEqual(inspect_session(self.home,SID)['session_id'],SID)

    def test_cli_is_read_only_and_creates_no_run(self):
        before=self.path.read_bytes();run=self.home/'must-not-exist'
        result=subprocess.run([sys.executable,'-m','agent_loop','--run-dir',str(run),'desktop-inspect',
                               '--session-id',SID,'--codex-home',str(self.home)],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr+result.stdout)
        self.assertEqual(before,self.path.read_bytes())
        self.assertFalse(run.exists())
