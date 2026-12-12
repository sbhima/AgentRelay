from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch
from agent_loop.handoff import high_usage, write_handoff

SID='00000000-0000-0000-0000-000000000001'
NOW=datetime(2026,12,3,10,tzinfo=timezone.utc)


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);(self.root/'sessions').mkdir()
        self.path=self.root/'sessions'/f'rollout-{SID}.jsonl'

    def record(self, rates, when=NOW):
        with self.path.open('a') as f:
            f.write(json.dumps(dict(timestamp=when.isoformat(),type='event_msg',payload=dict(type='token_count',rate_limits=rates)))+'\n')

    def rates(self, percent=95, window='primary'):
        return dict(limit_id='codex',**{window:dict(used_percent=percent,window_minutes=300 if window=='primary' else 10080,
                                            resets_at=(NOW+timedelta(days=7)).timestamp())})

    def test_thresholds_for_both_windows(self):
        self.record(self.rates())
        self.assertIn('primary',high_usage(SID,NOW,NOW,self.root)['windows'])
        self.record(self.rates(90,'secondary'))
        self.assertIn('secondary',high_usage(SID,NOW,NOW,self.root)['windows'])

    def test_low_usage_and_new_unknown_snapshot_do_not_trigger(self):
        for rates in (self.rates(80),None,{'limit_id':'different'},self.rates(True),self.rates(float('nan'))):
            self.record(rates)
            self.assertIsNone(high_usage(SID,NOW,NOW,self.root))

    def test_stale_prior_and_other_session_events_ignored(self):
        self.record(self.rates())
        self.assertIsNone(high_usage(SID,NOW,NOW+timedelta(minutes=6),self.root))
        self.assertIsNone(high_usage(SID,NOW+timedelta(seconds=1),NOW+timedelta(seconds=2),self.root))
        self.assertIsNone(high_usage('00000000-0000-0000-0000-000000000002',NOW,NOW,self.root))

    def test_checkpoint_handoff_is_not_a_done_claim(self):
        self.record(self.rates())
        loop=SimpleNamespace(cycle=1,last_checkpoint='abc',goal_file='/goal.md')
        child=SimpleNamespace(worker_session_id=SID,invocation_started_at=NOW.isoformat(),turn=2)
        with patch('agent_loop.handoff.datetime') as dt:
            dt.now.return_value=NOW
            path=write_handoff(self.root,loop,child,'Worker output',self.root)
        self.assertIn('not a completion verdict',path.read_text())
        self.assertIn('Worker output',path.read_text())
        self.assertEqual(json.loads((path.parent/'handoff.json').read_text())['checkpoint'],'abc')
