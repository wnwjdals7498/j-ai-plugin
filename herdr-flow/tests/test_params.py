"""params.py: 13장 기본값과 덮어쓰기."""
import json
from pathlib import Path
import shutil
import tempfile
import unittest

import support  # noqa: F401
from hflow import params


class ParamsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='hflow-p-'))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_defaults_match_design_table(self):
        p = params.load(None, {})
        self.assertEqual(
            {k: p[k] for k in ('SUB_SOFT_LIMIT', 'SUB_HARD_LIMIT', 'SUB_KILL_LIMIT', 'MAIN_LIMIT', 'IDLE_TIMEOUT', 'LEASE_TTL',
                               'MAX_ATTEMPTS', 'MAX_HANDOFFS', 'BACKOFF', 'MAIN_PERMISSION_WAIT', 'SUMMARY_MAX',
                               'PROPOSAL_BATCH', 'EVENT_COALESCE', 'MAX_WORKERS', 'BULK_DELETE_THRESHOLD')},
            {'SUB_SOFT_LIMIT': 60, 'SUB_HARD_LIMIT': 80, 'SUB_KILL_LIMIT': 90, 'MAIN_LIMIT': 60, 'IDLE_TIMEOUT': 600,
             'LEASE_TTL': 900, 'MAX_ATTEMPTS': 3, 'MAX_HANDOFFS': 2, 'BACKOFF': [60, 300, 900], 'MAIN_PERMISSION_WAIT': 300,
             'SUMMARY_MAX': 30, 'PROPOSAL_BATCH': 5, 'EVENT_COALESCE': 120, 'MAX_WORKERS': 3, 'BULK_DELETE_THRESHOLD': 20})

    def test_gate_settings_defaults_and_overrides(self):
        p = params.load(None, {})
        self.assertEqual((p['ACCEPTANCE_TIMEOUT'], p['MERGE_LOCK_TIMEOUT'], p['MERGE_ROUNDS'], p['GIT_TIMEOUT']), (900, 600, 3, 120))
        self.assertEqual((p['INTEGRATION_BRANCH'], p['WORKTREE_ROOT'], p['OUTPUTS_DIR']), ('', '', 'outputs'))
        (self.tmp / 'config.json').write_text(json.dumps({'INTEGRATION_BRANCH': 'develop', 'OUTPUTS_DIR': 'out'}), encoding='utf-8')
        q = params.load(self.tmp, {'HFLOW_WORKTREE_ROOT': 'wt-root', 'HFLOW_OUTPUTS_DIR': 'results/'})
        self.assertEqual((q['INTEGRATION_BRANCH'], q['WORKTREE_ROOT'], q['OUTPUTS_DIR']), ('develop', 'wt-root', 'results'))

    def test_bad_string_settings_are_rejected(self):
        for env in ({'HFLOW_OUTPUTS_DIR': '../x'}, {'HFLOW_OUTPUTS_DIR': '/abs'}, {'HFLOW_INTEGRATION_BRANCH': 'a b'},
                    {'HFLOW_INTEGRATION_BRANCH': '-x'}, {'HFLOW_INTEGRATION_BRANCH': 'a..b'}):
            with self.assertRaises(params.ParamsError, msg=str(env)):
                params.load(None, env)
        with self.assertRaises(params.ParamsError):
            (self.tmp / 'config.json').write_text(json.dumps({'WORKTREE_ROOT': 5}), encoding='utf-8')
            params.load(self.tmp, {})

    def test_defaults_are_not_shared_between_loads(self):
        a = params.load(None, {})
        a['BACKOFF'].append(1)
        self.assertEqual(params.load(None, {})['BACKOFF'], [60, 300, 900])

    def test_override_order_config_then_env(self):
        (self.tmp / 'config.json').write_text(json.dumps({'MAX_WORKERS': 5, 'BACKOFF': [10, 20]}), encoding='utf-8')
        p = params.load(self.tmp, {'HFLOW_MAX_WORKERS': '7', 'HFLOW_LEASE_TTL': '30'})
        self.assertEqual((p['MAX_WORKERS'], p['BACKOFF'], p['LEASE_TTL']), (7, [10, 20], 30))
        self.assertEqual(params.load(self.tmp, {'HFLOW_BACKOFF': '1, 2,3'})['BACKOFF'], [1, 2, 3])

    def test_invalid_values_are_rejected(self):
        for env in ({'HFLOW_MAX_ATTEMPTS': '0'}, {'HFLOW_MAX_ATTEMPTS': 'x'}, {'HFLOW_BACKOFF': 'a,b'},
                    {'HFLOW_SUMMARY_MAX': '31'}, {'HFLOW_REASON_MAX': '61'}, {'HFLOW_SUB_HARD_LIMIT': '101'},
                    {'HFLOW_SUB_SOFT_LIMIT': '85'}):
            with self.assertRaises(params.ParamsError, msg=str(env)):
                params.load(None, env)
        (self.tmp / 'config.json').write_text('{"NOPE": 1}', encoding='utf-8')
        with self.assertRaises(params.ParamsError):
            params.load(self.tmp, {})
        (self.tmp / 'config.json').write_text('not json', encoding='utf-8')
        with self.assertRaises(params.ParamsError):
            params.load(self.tmp, {})

    def test_summary_max_can_be_lowered(self):
        self.assertEqual(params.load(None, {'HFLOW_SUMMARY_MAX': '10'})['SUMMARY_MAX'], 10)


if __name__ == '__main__':
    unittest.main()
