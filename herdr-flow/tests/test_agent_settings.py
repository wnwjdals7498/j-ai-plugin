"""에이전트 켜고 끄기: 설정 저장, `crew agents` 목록, `pick`·`MAIN_FALLBACK`·데몬 선택 반영, 이름 지정 `launch`."""
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

import support  # noqa: F401
from hflow import agent_settings, crew_cli, dispatch, models, util

CATALOG = {'agy': ['gemini-4-hydrogen-high', 'gemini-4-argon-high'], 'codex': ['gpt-6-luna', 'gpt-6.2-astra']}


class AgentSettingsBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = {'HOME': self.tmp.name, 'USERPROFILE': self.tmp.name, 'HERDR_CREW_HOME': self.tmp.name + '/config'}
        env.update({k: os.environ[k] for k in ('SYSTEMROOT', 'SYSTEMDRIVE') if k in os.environ})
        env.update({k: os.environ[k] for k in ('PATH', 'SYSTEMROOT') if k in os.environ})
        patches = [patch.dict(os.environ, env, clear=True),
                   patch.object(models, 'usages', return_value={}),
                   patch.object(models, 'handoff_status', return_value={}),
                   patch.object(models, 'extract_models', return_value=({'agy': CATALOG['agy']}, {}))]
        mocks = [p.start() for p in patches]
        for p in patches:
            self.addCleanup(p.stop)
        self.usages, self.extract = mocks[1], mocks[3]

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = crew_cli.main_cli(list(argv))
        return code, out.getvalue(), err.getvalue()

    def catalog(self):
        util.write_json(util.home() / 'catalog.json', {'updated_at': util.now().isoformat(), 'models': CATALOG})


class SettingsFileTest(AgentSettingsBase):
    def test_no_file_means_all_enabled(self):
        self.assertEqual(agent_settings.disabled_agents(), frozenset())

    def test_disable_and_enable_persist(self):
        self.assertEqual(self.cli('agents', 'disable', 'agy', 'codex')[0], 0)
        self.assertEqual(util.read_json(agent_settings.settings_path(), None), {'disabled': ['agy', 'codex']})
        code, out, _ = self.cli('agents', 'enable', 'codex')
        self.assertEqual(code, 0)
        self.assertIn('codex: use=on\ndisabled: agy\n', out)
        self.assertEqual(agent_settings.disabled_agents(), {'agy'})

    def test_unknown_name_is_an_error_and_changes_nothing(self):
        code, _, err = self.cli('agents', 'disable', 'agy', 'nope')
        self.assertEqual(code, 2)
        self.assertIn('unknown agent: nope', err)
        self.assertFalse(agent_settings.settings_path().exists())
        self.assertEqual(self.cli('agents', 'disable')[0], 2)
        self.assertEqual(self.cli('agents', 'enable', 'nope')[0], 2)

    def test_stale_name_can_be_enabled_again(self):
        util.write_json(agent_settings.settings_path(), {'disabled': ['gone']})
        self.assertEqual(self.cli('agents', 'enable', 'gone')[0], 0)
        self.assertEqual(agent_settings.disabled_agents(), frozenset())

    def test_bom_is_accepted_and_a_broken_file_is_not_read_as_all_enabled(self):
        path = agent_settings.settings_path()
        path.parent.mkdir(parents=True)
        path.write_text('﻿{"disabled": ["agy"]}', encoding='utf-8')
        self.assertEqual(agent_settings.disabled_agents(), {'agy'})
        self.catalog()
        for broken in ('{', '[]', '{"disabled": "agy"}', '{}'):
            path.write_text(broken, encoding='utf-8')
            with self.assertRaises(ValueError):
                agent_settings.disabled_agents()
            code, _, err = self.cli('pick', 'lookup', '--main', 'claude-co')
            self.assertEqual(code, 2, broken)
            self.assertIn('agents.json', err)

    def test_refresh_keeps_the_setting(self):
        self.cli('agents', 'disable', 'agy')
        self.assertEqual(self.cli('refresh')[0], 0)
        self.assertEqual(agent_settings.disabled_agents(), {'agy'})
        catalog = util.read_json(util.home() / 'catalog.json', {})
        self.assertIn('agy', catalog['tasks']['lookup']['per_agent'])   # 카탈로그에는 남아 켜면 바로 뽑힌다


class PickTest(AgentSettingsBase):
    def test_disabled_agent_is_skipped_with_a_reason(self):
        self.catalog()
        self.assertIn('PICK agy:', self.cli('pick', 'lookup', '--main', 'claude-co')[1])
        self.cli('agents', 'disable', 'agy')
        self.extract.reset_mock()
        code, out, _ = self.cli('pick', 'lookup', '--main', 'claude-co')
        self.assertEqual(code, 0)
        self.assertIn('PICK codex:gpt-6-luna', out)
        self.assertIn('agy:gemini-4-hydrogen-high: disabled\n', out)
        self.extract.assert_not_called()                                # 꺼 둔 agy의 모델 목록 명령은 실행하지 않는다
        data = json.loads(self.cli('pick', 'lookup', '--main', 'claude-co', '--json')[1])
        self.assertEqual(data['disabled'], ['agy'])
        self.cli('agents', 'enable', 'agy')
        self.assertIn('PICK agy:', self.cli('pick', 'lookup', '--main', 'claude-co')[1])
        self.assertNotIn('disabled', json.loads(self.cli('pick', 'lookup', '--main', 'claude-co', '--json')[1]))

    def test_main_fallback_ignores_disabled_agents(self):
        self.catalog()
        self.usages.return_value = {'agy': {'week': 99}}
        out = self.cli('pick', 'lookup', '--main', 'codex')[1]
        self.assertIn('reason=MAIN_FALLBACK', out)                      # 다른 에이전트가 한도로 막힌 경우
        self.cli('agents', 'disable', 'agy')
        out = self.cli('pick', 'lookup', '--main', 'codex')[1]
        self.assertIn('PICK codex:', out)
        self.assertIn('reason=available', out)                          # 꺼 둔 에이전트는 없는 것으로 본다
        self.cli('agents', 'disable', 'codex')
        self.usages.return_value = {}
        code, out, _ = self.cli('pick', 'lookup', '--main', 'codex')
        self.assertEqual(code, 4)                                       # 꺼 둔 메인은 대체로도 쓰지 않는다

    def test_all_disabled_says_so(self):
        self.catalog()
        self.cli('agents', 'disable', 'agy', 'codex')
        code, out, _ = self.cli('pick', 'lookup', '--main', 'claude-co')
        self.assertEqual(code, 4)
        self.assertTrue(out.startswith('ALL_GATED\n'), out)
        self.assertIn('모두 꺼져 있다(agy, codex)', out)
        self.assertIn('hflow crew agents enable', out)

    def test_gated_without_any_setting_prints_the_same_as_before(self):
        self.catalog()
        self.usages.return_value = {'agy': {'week': 99}, 'codex': {'week': 99}}
        code, out, _ = self.cli('pick', 'lookup', '--main', 'claude-co')
        self.assertEqual((code, out), (4, 'ALL_GATED\n'))


class ListTest(AgentSettingsBase):
    def test_list_shows_install_launch_use_usage_and_block_reasons(self):
        self.cli('agents', 'disable', 'codex')
        self.cli('cooldown', 'agy', '--minutes', '5')
        self.usages.return_value = {'codex': {'five': 96, 'week': 10}, 'claude-co': {'scoped': {'fable': 99}}}
        found = {'codex': '/bin/codex', 'agy': '/bin/agy', 'herdr': '/bin/herdr'}
        with patch.object(shutil, 'which', side_effect=found.get):
            code, out, _ = self.cli('agents', '--main', 'codex')
        self.assertEqual(code, 0)
        lines = {line.split(':')[0]: line for line in out.splitlines()}
        self.assertEqual(lines['codex'], 'codex: use=off installed=yes herdr=yes 5h=96 week=10 blocked=5h>=95% (main)')
        self.assertEqual(lines['agy'], 'agy: use=on installed=yes herdr=yes 5h=unknown week=unknown blocked=cooldown')
        self.assertIn('installed=no herdr=no(실행 파일 없음)', lines['opencode'])
        self.assertIn('blocked=scoped:fable>=95%', lines['claude-co'])
        self.extract.assert_not_called()

    def test_launch_problems(self):
        which = {'opencode': '/bin/opencode', 'claude': '/bin/claude'}
        with patch.object(shutil, 'which', side_effect=which.get):
            def problem(agent, config):
                return agent_settings.launch_problem(agent, config, models.find_executable(agent, config))
            self.assertEqual(problem('opencode', {'kind': 'opencode', 'interactive_models': ['m']}), 'herdr 없음')
            self.assertIn('hosts', problem('opencode', {'kind': 'opencode', 'hosts': ['other-host']}))
            self.assertEqual(problem('opencode', {'kind': 'opencode'}), 'interactive_models 없음')
            self.assertEqual(problem('claude-co', {'kind': 'claude', 'command': 'claude', 'config_dir': self.tmp.name + '/none'}),
                             '계정 설정 폴더 없음')

    def test_json(self):
        self.cli('agents', 'disable', 'agy')
        data = json.loads(self.cli('agents', '--json')[1])
        self.assertEqual([row['name'] for row in data['agents']], list(models.load_tiers()['agents']))
        self.assertEqual({row['name'] for row in data['agents'] if not row['enabled']}, {'agy'})
        self.assertEqual(json.loads(self.cli('agents', 'enable', 'agy', '--json')[1]), {'disabled': []})

    def test_warns_when_everything_is_off(self):
        out = self.cli('agents', 'disable', *models.load_tiers()['agents'])[1]
        self.assertIn('WARNING: 모든 에이전트가 꺼졌다', out)


class LaunchTest(AgentSettingsBase):
    class Herdr:
        def __init__(self):
            self.calls = []

        def run(self, args):
            self.calls.append(args)
            return {}

    def test_launch_by_name_still_works_and_warns(self):
        os.environ['HERDR_WORKSPACE_ID'] = 'wy'
        self.cli('agents', 'disable', 'codex')
        fake, out, err = self.Herdr(), io.StringIO(), io.StringIO()
        args = crew_cli.parser_build().parse_args(['launch', 'codex', 'gpt-6-luna', '--pane', 'p1'])
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(crew_cli.run(args, fake), 0)
        self.assertIn('READY', out.getvalue())
        self.assertIn('꺼 둔 에이전트', err.getvalue())
        self.assertEqual(fake.calls[0][:2], ['agent', 'start'])


class DaemonPickTest(AgentSettingsBase):
    def picker(self):
        self.catalog()
        return dispatch.CrewPicker('block', {'state': dict, 'live_models': dict})

    def test_daemon_skips_disabled_agents(self):
        self.assertEqual(self.picker().pick('lookup').agent, 'agy')
        self.cli('agents', 'disable', 'agy')
        self.assertEqual(self.picker().pick('lookup').agent, 'codex')    # 설정은 고를 때마다 다시 읽는다

    def test_daemon_waits_with_a_clear_reason(self):
        self.cli('agents', 'disable', 'agy', 'codex')
        wait = self.picker().pick('lookup')
        self.assertEqual(wait.reason, 'ALL_DISABLED')
        self.assertIn('agy, codex', wait.detail)
        agent_settings.settings_path().write_text('{', encoding='utf-8')
        self.assertEqual(self.picker().pick('lookup').reason, 'AGENT_SETTINGS')


class DocsTest(unittest.TestCase):
    def test_command_and_docs_are_wired(self):
        plugin = support.PLUGIN
        refs = plugin / 'skills/herdr-flow-main'
        command = (plugin / 'commands/agents.md').read_text(encoding='utf-8')
        self.assertIn('hflow crew agents $ARGUMENTS', command)
        for name, text in (('SKILL.md', 'CREW agents'), ('references/rules.md', 'CREW agents'),
                           ('INSTALL.md', 'crew agents'), ('references/hosts.md', 'crew agents')):
            self.assertIn(text, (refs / name).read_text(encoding='utf-8'), name)
        hosts = (refs / 'references/hosts.md').read_text(encoding='utf-8')
        for word in ('/herdr-flow:agents', 'codex, agy, opencode'):
            self.assertIn(word, hosts)


if __name__ == '__main__':
    unittest.main()
