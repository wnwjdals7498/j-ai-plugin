"""배정 전 점검(M7): 대상 계정에서 플러그인 훅이 실제로 로드되는지 본다. 데몬 메인의 쓰기 위치도 제한한다."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

import dsupport
import support
from support import spawn
from hflow import guard, guard_hosts

PLUGIN = Path(guard_hosts.PLUGIN_ROOT)


def bash():
    git = shutil.which('git')
    if os.name != 'nt':
        return shutil.which('bash') or '/bin/sh'
    for parent in (Path(git).resolve().parents if git else ()):  # git.exe는 cmd\ 또는 mingw64\bin\에 있다
        if (parent / 'bin' / 'bash.exe').is_file():
            return str(parent / 'bin' / 'bash.exe')
    return None


@unittest.skipUnless(bash(), 'bash(Git Bash)가 필요하다')
class HookCommandTest(unittest.TestCase):
    """hooks.json의 명령을 Claude Code처럼 bash로 실행한다. 플러그인 옵션 치환에 기대지 않는다."""

    def run_hook(self, event, env, payload='{}'):
        hook = json.loads((PLUGIN / 'hooks/hooks.json').read_text(encoding='utf-8'))['hooks'][event][0]['hooks'][0]
        self.assertNotIn('${user_config', json.dumps(hook))
        self.assertEqual(hook['shell'], 'bash')
        command = hook['command'].replace('${CLAUDE_PLUGIN_ROOT}', PLUGIN.as_posix())
        base = {k: v for k, v in os.environ.items() if not k.startswith(('HFLOW_', 'HERDR_', 'CLAUDE_PLUGIN_'))}
        return spawn.run([bash(), '-c', command], input=payload.encode('utf-8'), capture_output=True,
                              env=dict(base, **env), timeout=60)

    def test_an_ordinary_session_never_starts_python(self):
        out = self.run_hook('PreToolUse', {'HFLOW_PYTHON': 'no-such-python'})
        self.assertEqual((out.returncode, out.stdout, out.stderr), (0, b'', b''))

    def test_a_task_session_is_blocked_when_the_hook_cannot_run(self):
        for env in ({'HFLOW_TASK': 'T-1'}, {'HFLOW_ROLE': 'daemon-main'}):
            out = self.run_hook('PreToolUse', dict(env, HFLOW_PYTHON='no-such-python'))
            self.assertEqual(out.returncode, 2, (env, out.stderr))

    def test_a_task_session_runs_the_hook_with_the_given_python(self):
        payload = json.dumps({'tool_name': guard.PROBE_TOOL, 'tool_input': {}})
        for key in ('HFLOW_PYTHON', 'CLAUDE_PLUGIN_OPTION_PYTHON_PATH'):
            out = self.run_hook('PreToolUse', {'HFLOW_TASK': 'T-1', 'HFLOW_GUARD_PROBE': '1', key: sys.executable}, payload)
            self.assertEqual(out.returncode, 2)
            self.assertIn(guard.PROBE_MARK.encode(), out.stderr)

    def test_the_session_start_hook_prints_the_role_and_leaves_the_probe_mark(self):
        with tempfile.TemporaryDirectory() as tmp:
            mark = os.path.join(tmp, 'mark')
            out = self.run_hook('SessionStart', {'HERDR_ENV': '1', 'HFLOW_PYTHON': sys.executable, 'HFLOW_HOOK_PROBE_FILE': mark})
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn(b'[herdr-flow]', out.stdout)
            self.assertTrue(os.path.samefile(Path(mark).read_text(encoding='utf-8'), str(PLUGIN)))


class LoadProbeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='hflow-load-'))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def fake(self, body):
        path = self.tmp / 'fake_claude.py'
        path.write_text(textwrap.dedent('''
            import os, subprocess, sys, time
            root = sys.argv[sys.argv.index('--plugin-dir') + 1] if '--plugin-dir' in sys.argv else ''
        ''') + textwrap.dedent(body), encoding='utf-8')
        return [sys.executable, str(path)]

    def probe(self, body, **kwargs):
        env = {k: os.environ[k] for k in ('PATH', 'SYSTEMROOT', 'SYSTEMDRIVE', 'TEMP', 'TMP') if k in os.environ}
        return guard_hosts.load_probe(self.fake(body) + ['--plugin-dir', str(PLUGIN)], env, str(self.tmp), **kwargs)

    LOADS = '''
        subprocess.run([sys.executable, os.path.join(root, 'hooks', 'session_start.py'), 'claude'])
        time.sleep(60)
    '''

    def test_a_session_that_loads_the_plugin_hooks_passes_and_is_stopped_at_once(self):
        start = time.monotonic()
        self.assertEqual(self.probe(self.LOADS, timeout=40), [])
        self.assertLess(time.monotonic() - start, 30)

    def test_a_session_that_does_not_load_the_hooks_is_a_problem(self):
        for body in ('sys.exit(0)', 'time.sleep(60)'):
            problems = self.probe(body, timeout=3)
            self.assertEqual(len(problems), 1, body)
            self.assertIn('로드', problems[0])

    def test_the_probe_never_reaches_a_model_endpoint(self):
        out = self.tmp / 'env.txt'
        self.probe('open(%r, "w").write(os.environ.get("ANTHROPIC_BASE_URL", ""))' % str(out), timeout=20)
        self.assertEqual(out.read_text(), 'http://127.0.0.1:9')

    def test_a_missing_command_is_a_problem(self):
        self.assertEqual(len(guard_hosts.load_probe([str(self.tmp / 'no-claude')], {}, str(self.tmp))), 1)

    def test_check_with_an_account_requires_the_load(self):
        env = {k: os.environ[k] for k in ('PATH', 'SYSTEMROOT', 'SYSTEMDRIVE', 'TEMP', 'TMP') if k in os.environ}
        env['HFLOW_PYTHON'] = sys.executable
        loads = (self.fake(self.LOADS) + ['--plugin-dir', str(PLUGIN)], env, str(self.tmp))
        self.assertEqual(guard_hosts.check('claude', env=env, account=loads), [])
        silent = (self.fake('sys.exit(0)'), env, str(self.tmp))
        self.assertTrue(guard_hosts.check('claude', env=env, account=silent))

    def test_managed_only_hooks_are_a_problem(self):
        path = self.tmp / 'settings.json'
        path.write_text('{"allowManagedHooksOnly": true}', encoding='utf-8')
        env = dict(os.environ, HFLOW_PYTHON=sys.executable)
        self.assertTrue(guard_hosts.check('claude', env=env, settings_files=[str(path)]))


class DaemonAssignTest(dsupport.DaemonCase):
    def test_the_guard_check_gets_the_account_it_will_launch_with(self):
        self.new_task()
        self.tick()
        self.assertEqual(len(self.guard_accounts), 1)
        argv, env, cwd = self.guard_accounts[0]
        self.assertEqual(argv[argv.index('--plugin-dir') + 1], str(PLUGIN))
        self.assertIn('-p', argv)
        self.assertEqual(os.path.realpath(cwd), os.path.realpath(str(self.q.root)))
        self.assertNotIn('HFLOW_TASK', env)

    def test_sessions_get_the_daemons_python(self):
        self.new_task()
        self.tick()
        self.assertEqual(self.backend.starts[-1].env['HFLOW_PYTHON'], sys.executable)


class MainWriteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='hflow-main-')).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.flow = self.tmp / '.herdr-flow'
        self.env = {'HFLOW_ROLE': 'daemon-main', 'HFLOW_ROOT': str(self.tmp), 'HFLOW_DIR': str(self.flow)}

    def call(self, tool, **tool_input):
        payload = json.dumps({'tool_name': tool, 'tool_input': tool_input, 'cwd': str(self.tmp)})
        return guard.run('claude', payload, self.env)

    def test_reports_and_input_documents_are_left_to_the_permission_rules(self):
        for path in (self.flow / 'reports' / 'S-1-main.md', self.tmp / '.hflow-input' / 'a' / 'spec.md', '.hflow-input/d.md'):
            for tool in ('Write', 'Edit'):
                self.assertEqual(self.call(tool, file_path=str(path)), guard.passthrough(), (tool, path))

    def test_other_files_are_blocked(self):
        for path in (self.tmp / 'src' / 'a.py', self.tmp / '.claude' / 'settings.json', self.flow / 'queue.db',
                     self.flow / 'config.json', '.hflow-input/../src/a.py', self.flow / 'reports' / '..' / 'config.json'):
            self.assertEqual(self.call('Write', file_path=str(path)).code, 2, path)
        self.assertEqual(self.call('NotebookEdit', notebook_path=str(self.tmp / 'n.ipynb')).code, 2)
        self.assertEqual(self.call('Write').code, 2)

    def test_reading_is_not_affected(self):
        self.assertEqual(self.call('Read', file_path=str(self.tmp / 'src' / 'a.py')), guard.passthrough())

    def test_the_hook_script_applies_to_the_daemon_main(self):
        env = dict({k: os.environ[k] for k in ('PATH', 'SYSTEMROOT') if k in os.environ}, **self.env)
        payload = json.dumps({'tool_name': 'Write', 'tool_input': {'file_path': str(self.tmp / 'x.py')}})
        done = spawn.run([sys.executable, str(PLUGIN / 'hooks/pre_tool_use.py'), 'claude'], input=payload.encode('utf-8'),
                              env=env, capture_output=True, timeout=60)
        self.assertEqual(done.returncode, 2, done.stderr)


class MainArgumentsTest(dsupport.DaemonCase):
    def test_the_main_session_may_edit_only_reports_and_input_documents(self):
        args = self.d._main_tool_args()
        self.assertEqual(args[args.index('--permission-mode') + 1], 'dontAsk')
        self.assertNotIn('Write', args)
        self.assertNotIn('Edit', args)
        rules = [a for a in args if a.startswith('Edit(')]
        root = Path(self.q.root).resolve().as_posix()
        if os.name == 'nt':
            root = '/' + root[0].lower() + root[2:]
        self.assertEqual(sorted(rules), sorted(['Edit(/%s/.herdr-flow/reports/**)' % root, 'Edit(/%s/.hflow-input/**)' % root]))


if __name__ == '__main__':
    unittest.main()
