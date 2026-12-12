"""호스트별 강제 가능 여부, 배정 전 점검(probe), 훅 등록 파일(timeout·Python 해소) 시험."""
import json
import os
import sys
import unittest

from hflow import guard, guard_hosts, params
from support import PLUGIN


def load(path):
    return json.loads((PLUGIN / path).read_text(encoding='utf-8'))


class HostSupportTest(unittest.TestCase):
    def test_only_claude_is_enforceable_and_others_are_listed_with_reasons(self):
        self.assertTrue(guard_hosts.enforceable('claude'))
        listed = guard_hosts.unassignable_hosts()
        self.assertEqual(sorted(listed), ['agy', 'codex'])
        for reasons in listed.values():
            self.assertTrue(reasons and all(isinstance(r, str) and r for r in reasons))
        self.assertFalse(guard_hosts.enforceable('nope'))

    def test_check_reports_reasons_for_unassignable_hosts(self):
        self.assertTrue(guard_hosts.check('codex'))
        self.assertTrue(guard_hosts.check('agy'))
        self.assertEqual(guard_hosts.check('nope'), ['알 수 없는 호스트: nope'])

    def test_probe_passes_with_a_working_python(self):
        self.assertEqual(guard_hosts.probe('claude', python=[sys.executable]), [])
        self.assertEqual(guard_hosts.check('claude', python=[sys.executable]), [])

    def test_probe_fails_when_python_is_missing_or_broken(self):
        self.assertTrue(guard_hosts.probe('claude', python=['no-such-python-binary-xyz']))
        problems = guard_hosts.probe('claude', python=[sys.executable, '-c', 'import sys; sys.exit(0)', '--'])
        self.assertTrue(problems)  # 스크립트가 아니라 -c가 실행돼 차단 신호가 없다

    def test_probe_does_not_depend_on_the_real_queue(self):
        env = {'PATH': os.environ.get('PATH', ''), 'SYSTEMROOT': os.environ.get('SYSTEMROOT', '')}
        self.assertEqual(guard_hosts.probe('claude', python=[sys.executable], env=env), [])

    def test_disable_all_hooks_setting_is_reported(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'settings.json'
            path.write_text('{"disableAllHooks": true}', encoding='utf-8')
            problems = guard_hosts.check('claude', python=[sys.executable], settings_files=[path])
            self.assertEqual(len(problems), 1)
            self.assertIn('disableAllHooks', problems[0])
            path.write_text('{"disableAllHooks": false}', encoding='utf-8')
            self.assertEqual(guard_hosts.check('claude', python=[sys.executable], settings_files=[path]), [])

    def test_python_command_resolution_order(self):
        self.assertEqual(guard_hosts.python_command({'HFLOW_PYTHON': 'X'}), ['X'])
        self.assertEqual(guard_hosts.python_command({'CLAUDE_PLUGIN_OPTION_PYTHON_PATH': 'Y'}), ['Y'])
        self.assertNotIn('python3', ' '.join(guard_hosts.python_command({'PATH': os.environ.get('PATH', '')}) or ['']))


class RegistrationTest(unittest.TestCase):
    def claude_hook(self):
        return load('hooks/hooks.json')['hooks']['PreToolUse'][0]['hooks'][0]

    def codex_hook(self):
        return load('hooks/codex.json')['hooks']['PreToolUse'][0]['hooks'][0]

    def test_claude_hook_registered_for_all_tools_with_exec_form(self):
        entry = load('hooks/hooks.json')['hooks']['PreToolUse'][0]
        self.assertEqual(entry['matcher'], '*')
        hook = self.claude_hook()
        self.assertEqual(hook['type'], 'command')
        self.assertEqual(hook['command'], '${user_config.python_path}')
        self.assertEqual(hook['args'], ['${CLAUDE_PLUGIN_ROOT}/hooks/pre_tool_use.py', 'claude'])
        self.assertTrue((PLUGIN / 'hooks' / 'pre_tool_use.py').is_file())
        self.assertNotIn('python3', json.dumps(hook))

    def test_hook_timeout_is_longer_than_permission_wait(self):
        wait = params.DEFAULTS['MAIN_PERMISSION_WAIT']
        for hook in (self.claude_hook(), self.codex_hook()):
            self.assertEqual(hook['timeout'], guard.HOOK_TIMEOUT)
            self.assertGreaterEqual(hook['timeout'] - wait, guard.WAIT_MARGIN)
        self.assertGreater(guard.HOOK_TIMEOUT, guard.wait_seconds({'MAIN_PERMISSION_WAIT': 10 ** 6}))

    def test_codex_hook_resolves_python_without_python3_on_both_platforms(self):
        hook = self.codex_hook()
        for key in ('command', 'commandWindows'):
            self.assertNotIn('python3', hook[key])
            self.assertIn('pre_tool_use.py', hook[key])
            self.assertTrue(hook[key].rstrip().endswith('codex)') or hook[key].rstrip().endswith('codex'))
        self.assertIn('py -3', hook['commandWindows'])
        self.assertIn('HFLOW_PYTHON', hook['commandWindows'])

    def test_session_start_hook_is_still_registered(self):
        self.assertIn('SessionStart', load('hooks/hooks.json')['hooks'])
        self.assertIn('SessionStart', load('hooks/codex.json')['hooks'])

    def test_plugin_declares_python_path_option(self):
        option = load('.claude-plugin/plugin.json')['userConfig']['python_path']
        self.assertEqual(option['default'], 'python')


if __name__ == '__main__':
    unittest.main()
