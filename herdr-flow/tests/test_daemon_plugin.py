"""5단계 플러그인 구성: commands·스킬 문서·세션 시작 훅·파라미터·L1 훅이 막는 메인 전용 명령."""
import os
from pathlib import Path
import re
import sys
import unittest

import guardsupport
from guardsupport import GuardCase
import support
from support import spawn
from hflow import dispatch, params, policy
from support import PLUGIN

COMMANDS = ('start', 'status', 'decide', 'daemon', 'catalog', 'agents')
NEW_PARAMS = ('DAEMON_TICK', 'REPORT_GRACE', 'GATE_RETRY', 'GATE_DEFER_NOTIFY', 'MAIN_MAX_RETRY', 'MAIN_RUN_LIMIT', 'DECISIONS_TAIL',
              'GUARD_CHECK_TTL', 'LIMIT_COOLDOWN', 'PLAN_SECTION_CHARS', 'GATE_WORKERS', 'BACKEND', 'HEADLESS_COMMAND', 'STALE_CATALOG')


def read(*parts):
    return PLUGIN.joinpath(*parts).read_text(encoding='utf-8')


class CommandsTest(unittest.TestCase):
    def test_each_command_has_frontmatter_and_calls_hflow(self):
        for name in COMMANDS:
            text = read('commands', name + '.md')
            self.assertTrue(text.startswith('---\ndescription: '), name)
            self.assertIn('\nargument-hint:', text.split('\n---\n')[0], name)
            self.assertRegex(text, r'```bash\nhflow ', name)
            self.assertNotIn('python3', text, name)
            self.assertIn('$ARGUMENTS', text, name)

    def test_commands_dir_has_only_the_listed_ones(self):
        self.assertEqual(sorted(p.stem for p in (PLUGIN / 'commands').glob('*.md')), sorted(COMMANDS))


class DocsTest(unittest.TestCase):
    def test_daemon_doc_is_wired_into_skills(self):
        main = read('skills', 'herdr-flow-main', 'SKILL.md')
        self.assertIn('references/daemon.md', main)
        self.assertIn('HFLOW_ROLE=daemon-main', main)
        self.assertTrue((PLUGIN / 'skills' / 'herdr-flow-main' / 'references' / 'daemon.md').is_file())
        sub = read('skills', 'herdr-flow-sub', 'SKILL.md')
        self.assertIn('CREW-DONE', sub)
        self.assertIn('hflow daemon', sub)
        self.assertIn('daemon.md', read('skills', 'herdr-flow-main', 'references', 'queue.md'))

    def test_every_new_param_is_documented_with_its_default(self):
        doc = read('skills', 'herdr-flow-main', 'references', 'daemon.md')
        merged = dict(params.DEFAULTS, **params.STRING_DEFAULTS)
        for name in NEW_PARAMS:
            self.assertIn('`%s`' % name, doc, name)
            default = merged[name]
            if isinstance(default, int):
                self.assertRegex(doc, r'\| `%s` \| %d \|' % (name, default), name)

    def test_model_mapping_table_matches_the_code(self):
        doc = read('skills', 'herdr-flow-main', 'references', 'daemon.md')
        for task_type, crew in dispatch.CREW_TASK.items():
            self.assertRegex(doc, r'`%s`[^|\n]*\| `%s` \|' % (task_type, crew), task_type)
        self.assertIn('`hard`', doc)
        self.assertEqual(dispatch.HARD_AFTER, 2)
        self.assertIn('size_budget', doc)

    def test_every_event_the_daemon_raises_has_a_main_procedure(self):
        from hflow import daemon
        doc = read('skills', 'herdr-flow-main', 'references', 'daemon.md')
        for signal in daemon.MAIN_SIGNALS + ('NEEDS_HUMAN', 'FAILED_FATAL'):
            self.assertIn('`%s`' % signal, doc, signal)

    def test_prompt_guides_cover_every_signal(self):
        from hflow import daemon, prompts
        for signal in daemon.MAIN_SIGNALS + ('NEEDS_HUMAN', 'FAILED_FATAL'):
            self.assertIn(signal, prompts.KIND_GUIDE)


class SessionStartHookTest(unittest.TestCase):
    SCRIPT = str(PLUGIN / 'hooks' / 'session_start.py')

    def run_hook(self, host, env):
        base = {k: os.environ[k] for k in ('PATH', 'SYSTEMROOT') if k in os.environ}
        return spawn.run([sys.executable, self.SCRIPT, host], capture_output=True, env=dict(base, **env), check=True).stdout.decode('utf-8')

    def test_daemon_main_gets_its_own_message_even_without_herdr(self):
        text = self.run_hook('claude', {'HFLOW_ROLE': 'daemon-main'})
        self.assertIn('비상주 메인', text)
        self.assertIn('daemon.md', text)
        self.assertNotIn('herdr-flow-main 스킬을 읽고 따른다', text)
        in_herdr = self.run_hook('claude', {'HFLOW_ROLE': 'daemon-main', 'HERDR_ENV': '1'})
        self.assertIn('비상주 메인', in_herdr)

    def test_daemon_sub_gets_a_message_without_herdr(self):
        text = self.run_hook('claude', {'HFLOW_TASK': 'T-007', 'HERDR_CREW_ROLE': 'sub'})
        self.assertIn('데몬 모드 서브', text)
        self.assertIn('T-007', text)

    def test_plain_sessions_stay_silent(self):
        self.assertEqual(self.run_hook('claude', {}), '')
        self.assertEqual(self.run_hook('claude', {'HFLOW_TASK': 'T-007'}), '', 'HERDR_CREW_ROLE=sub가 없으면 데몬 서브가 아니다')


class ParamsTest(unittest.TestCase):
    def test_defaults_and_validation(self):
        loaded = params.load(None, {})
        self.assertEqual((loaded['DAEMON_TICK'], loaded['MAX_WORKERS'], loaded['BACKEND'], loaded['STALE_CATALOG']), (2, 3, '', 'block'))
        self.assertEqual(params.load(None, {'HFLOW_BACKEND': 'headless'})['BACKEND'], 'headless')
        self.assertEqual(params.load(None, {'HFLOW_STALE_CATALOG': 'allow'})['STALE_CATALOG'], 'allow')
        for bad in ({'HFLOW_BACKEND': 'docker'}, {'HFLOW_STALE_CATALOG': 'maybe'}, {'HFLOW_DAEMON_TICK': '0'}):
            with self.assertRaises(params.ParamsError):
                params.load(None, bad)


class MainOnlyCommandsTest(GuardCase):
    def test_sub_sessions_cannot_run_daemon_mode_commands(self):
        for command in ('hflow daemon stop', 'hflow start doc.md', 'hflow decide T-001 "ok"', 'hflow status',
                        'python %s/scripts/hflow.py daemon start' % '{PLUGIN}'.replace('{PLUGIN}', str(PLUGIN))):
            ctx = self.context()
            verdict = policy.decide(policy.Call('Bash', {'command': command}), ctx)
            self.assertEqual(verdict.kind, 'deny', command)
            self.assertFalse(verdict.human, command)


class PickerTest(unittest.TestCase):
    """CrewPicker가 crew pick과 같은 규칙(STALE 차단·사용률·쿨다운)을 지킨다(파일 읽기는 가짜로 바꿨다)."""

    def make(self, usage=None, state=None, updated='2026-12-12T00:00:00+00:00', policy_name='block'):
        import datetime as dt
        tiers = {'agents': {'claude-a': {'kind': 'claude', 'command': 'claude'}, 'claude-b': {'kind': 'claude', 'command': 'claude'}},
                 'tiers': {'claude-a:m': {'perf': 'L', 'cost': 1}, 'claude-b:m': {'perf': 'L', 'cost': 2}},
                 'tasks': {'impl': {'min_perf': 'M'}, 'hard': {'min_perf': 'L'}, 'edit': {'min_perf': 'S'}, 'review': {'min_perf': 'M'},
                           'lookup': {'min_perf': 'S'}}, 'tie_order': ['claude-a', 'claude-b']}
        loaders = {'tiers': lambda: tiers, 'catalog': lambda: {'updated_at': updated, 'models': None},
                   'usage': lambda: usage or {}, 'state': lambda: state or {}, 'handoff': lambda: {}, 'live_models': lambda: {}}
        return dispatch.CrewPicker(policy_name, loaders, clock=lambda: dt.datetime(2026, 12, 12, 3, 0, tzinfo=dt.timezone.utc))

    def test_picks_the_cheapest_available(self):
        pick = self.make().pick('impl')
        self.assertEqual((pick.agent, pick.model, pick.crew_task), ('claude-a', 'm', 'impl'))

    def test_hands_over_to_the_other_account_when_one_is_over_95_percent(self):
        pick = self.make(usage={'claude-a': {'five': 96}}).pick('impl')
        self.assertEqual(pick.agent, 'claude-b')

    def test_cooldown_and_avoid_and_all_gated(self):
        later = '2026-12-12T05:00:00+00:00'
        self.assertEqual(self.make(state={'claude-a': {'until': later}}).pick('impl').agent, 'claude-b')
        self.assertEqual(self.make().pick('impl', avoid={'claude-a'}).agent, 'claude-b')
        wait = self.make(usage={'claude-a': {'week': 99}, 'claude-b': {'five': 99}}).pick('impl')
        self.assertIsInstance(wait, dispatch.Wait)
        self.assertEqual(wait.reason, 'ALL_GATED')
        self.assertIsInstance(self.make().pick('impl', avoid={'claude-a', 'claude-b'}), dispatch.Wait)

    def test_stale_catalog_blocks_unless_allowed(self):
        old = '2026-12-01T00:00:00+00:00'
        wait = self.make(updated=old).pick('impl')
        self.assertEqual((type(wait).__name__, wait.reason), ('Wait', 'CATALOG_STALE'))
        self.assertEqual(self.make(updated=old, policy_name='allow').pick('impl').agent, 'claude-a')

    def test_agents_map_hosts(self):
        self.assertEqual(self.make().agents(), {'claude-a': 'claude', 'claude-b': 'claude'})


if __name__ == '__main__':
    unittest.main()
