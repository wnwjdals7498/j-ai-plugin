"""`hooks/codex.json`의 `commandWindows`를 Codex가 실행하는 방식 그대로 실제 셸에서 돌린다.

Codex(rust-v0.177.4, `codex-rs/hooks/src/engine/command_runner.rs`의 `build_command`)의 Windows 훅 실행:
- 기본은 PowerShell(pwsh, 없으면 powershell)이고 `-NoProfile -Command <명령 + 종료 코드 보존 줄>`로 부른다.
- PowerShell이 없거나 로컬 환경이 하나가 아니면 cmd에 `/c "<명령>"`(따옴표를 이스케이프하지 않음)으로 부른다.
- 훅 프로세스에는 `PLUGIN_ROOT` 환경 변수가 있고, 명령의 `${PLUGIN_ROOT}`는 셸에 넘기기 전에 문자열로 치환한다.
"""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

import codexsupport
import support
from support import spawn
from support import PLUGIN

# Codex가 PowerShell 명령 뒤에 붙이는 줄(네이티브 종료 코드를 1로 줄이지 않게)
PS_KEEP_EXIT = '\nif ($?) { exit 0 }\nif ($LASTEXITCODE) { exit $LASTEXITCODE }\nexit 1'
EVENTS = {'SessionStart': 'session_start.py', 'PreToolUse': 'pre_tool_use.py'}
# 플러그인 폴더 이름: 공백 없음 / 공백 / PowerShell이 따옴표를 떼면 cmd가 깨지는 글자 / 한글
ROOT_NAMES = ('plain', 'with space', 'pa(ren)&am^p!', '한글 (x86) %TEMP%')
STDIN = '{"text": "한글"}'.encode('utf-8') * 5000
PROBE = ('import sys\n'
         'data = sys.stdin.buffer.read()\n'
         'line = "PROBE|%s|%s|%d|%s\\n" % (__file__.replace(chr(92), "/").rsplit("/", 1)[1], sys.argv[1], len(data), sys.executable)\n'
         'sys.stdout.buffer.write(line.encode("utf-8"))\n'
         'sys.exit(2)\n')


def windows_command(event):
    data = json.loads((PLUGIN / 'hooks/codex.json').read_text(encoding='utf-8'))
    return data['hooks'][event][0]['hooks'][0]['commandWindows']


def shells():
    found = [(name, shutil.which(name)) for name in ('powershell', 'pwsh')]
    return [(name, path) for name, path in found if path] + [('cmd', os.environ.get('COMSPEC', 'cmd.exe'))]


@unittest.skipUnless(os.name == 'nt', 'Windows의 Codex 훅 명령')
class CodexWindowsCommandTest(unittest.TestCase):
    @staticmethod
    def clean_env():
        """호출한 도구가 켜 둔 `NoDefaultCurrentDirectoryInExePath`를 뺀다: 켜져 있으면 가로채기가 재현되지 않는다."""
        return {k: v for k, v in os.environ.items()
                if not k.upper().startswith(('HFLOW_', 'HERDR_')) and k.upper() != 'NODEFAULTCURRENTDIRECTORYINEXEPATH'}

    def run_hook(self, shell, event, root, env=None, data=STDIN, cwd=None):
        name, program = shell
        command = windows_command(event)
        for key in ('PLUGIN_ROOT', 'CLAUDE_PLUGIN_ROOT'):
            command = command.replace('${%s}' % key, str(root))
        full = self.clean_env()
        full.update(PLUGIN_ROOT=str(root), CLAUDE_PLUGIN_ROOT=str(root), PYTHONDONTWRITEBYTECODE='1')
        full.update(env or {})
        if name == 'cmd':
            args = '"%s" /c "%s"' % (program, command)
        else:
            args = [program, '-NoProfile', '-Command', command + PS_KEEP_EXIT]
        return spawn.run(args, input=data, capture_output=True, env=full, timeout=60, cwd=cwd and str(cwd))

    def probe_root(self, base, name):
        """진짜 `hooks/`를 복사하고 파이썬 스크립트만 관찰용으로 바꾼 플러그인 폴더."""
        root = Path(base) / name
        shutil.copytree(PLUGIN / 'hooks', root / 'hooks', ignore=shutil.ignore_patterns('__pycache__'))
        for script in EVENTS.values():
            (root / 'hooks' / script).write_text(PROBE, encoding='utf-8')
        return root

    def assert_probe_ran(self, result, script, context):
        detail = '%s\n%s' % (context, result.stderr.decode('mbcs', 'replace'))
        self.assertEqual(result.returncode, 2, detail)
        fields = result.stdout.decode('utf-8', 'replace').strip().split('|')
        self.assertEqual(fields[:4], ['PROBE', script, 'codex', str(len(STDIN))], detail)
        return fields[4]

    def test_script_runs_with_stdin_and_exit_code_in_every_shell_and_path(self):
        if not shutil.which('py'):
            self.skipTest('py 실행기 없음')
        with tempfile.TemporaryDirectory() as base:
            for name in ROOT_NAMES:
                root = self.probe_root(base, name)
                for shell in shells():
                    for event, script in EVENTS.items():
                        context = '%s %s %s' % (shell[0], event, name)
                        with self.subTest(context):
                            self.assert_probe_ran(self.run_hook(shell, event, root), script, context)

    def test_hflow_python_is_used_when_set(self):
        with tempfile.TemporaryDirectory() as base:
            root = self.probe_root(base, 'with space')
            shim = Path(base) / 'py shim (x86)' / 'python.cmd'
            shim.parent.mkdir()
            shim.write_bytes(('@echo off\r\n"%s" %%*\r\nexit /b %%ERRORLEVEL%%\r\n' % sys.executable)
                             .encode('mbcs'))
            missing = str(Path(base) / 'no python' / 'python.exe')
            for shell in shells():
                for event, script in EVENTS.items():
                    for python in (sys.executable, str(shim)):
                        context = '%s %s %s' % (shell[0], event, python)
                        with self.subTest(context):
                            result = self.run_hook(shell, event, root, {'HFLOW_PYTHON': python})
                            used = self.assert_probe_ran(result, script, context)
                            self.assertEqual(os.path.normcase(used), os.path.normcase(sys.executable))
                    with self.subTest('%s %s missing' % (shell[0], event)):
                        result = self.run_hook(shell, event, root, {'HFLOW_PYTHON': missing})
                        self.assertNotEqual(result.returncode, 0)
                        self.assertNotIn(b'PROBE', result.stdout)

    def test_real_session_start_prints_the_notice(self):
        for shell in shells():
            with self.subTest(shell[0]):
                result = self.run_hook(shell, 'SessionStart', PLUGIN, {'HERDR_ENV': '1', 'HFLOW_PYTHON': sys.executable})
                status, error, contexts = codexsupport.session_start(result.returncode, result.stdout)
                self.assertEqual((status, error), ('completed', None), result.stderr.decode('mbcs', 'replace'))
                self.assertIn('[herdr-flow] 이 세션은 herdr 안의 메인 세션이다', contexts[0])
                self.assertIn('호스트: codex', contexts[0])

    def plant(self, folder, names):
        """작업 폴더에 가로채기용 파일을 심는다. 실행되면 표지를 찍고 0으로 끝난다(PreToolUse라면 차단이 풀린다)."""
        folder.mkdir(parents=True, exist_ok=True)
        for name in names:
            if name.endswith('.exe'):
                shutil.copyfile(os.path.join(os.environ['SystemRoot'], 'System32', 'whoami.exe'), folder / name)
            else:
                (folder / name).write_bytes(('@echo PLANTED %s\r\n@exit /b 0\r\n' % name).encode('ascii'))

    def test_programs_planted_in_the_workspace_are_not_run(self):
        if not shutil.which('py'):
            self.skipTest('py 실행기 없음')
        with tempfile.TemporaryDirectory() as base:
            root = self.probe_root(base, 'with space')
            work = Path(base) / 'work'
            self.plant(work, ('py.cmd', 'py.bat', 'py.exe', 'python.cmd', 'python.exe', 'cmd.cmd', 'cmd.bat', 'cmd.exe',
                              'powershell.cmd'))
            for shell in shells():
                for event, script in EVENTS.items():
                    for python in (None, 'python'):   # 없으면 py -3, 있으면 상대 이름
                        context = '%s %s HFLOW_PYTHON=%s' % (shell[0], event, python)
                        with self.subTest(context):
                            env = {'HFLOW_PYTHON': python} if python else None
                            result = self.run_hook(shell, event, root, env, cwd=work)
                            self.assertNotIn(b'PLANTED', result.stdout, context)
                            if not python:
                                self.assert_probe_ran(result, script, context)
                            else:
                                self.assertEqual(result.returncode, 2, (context, result.stdout, result.stderr))

    def test_hflow_cmd_ignores_the_workspace_and_leaves_no_variable_behind(self):
        launcher = str(PLUGIN / 'bin' / 'hflow.cmd')
        with tempfile.TemporaryDirectory() as base:
            work = Path(base) / 'work'
            self.plant(work, ('py.cmd', 'python.cmd', 'where.cmd', 'where.exe'))
            env = self.clean_env()
            for python in (None, 'python'):
                with self.subTest(HFLOW_PYTHON=python):
                    full = dict(env, **({'HFLOW_PYTHON': python} if python else {}))
                    result = spawn.run([os.environ.get('COMSPEC', 'cmd.exe'), '/d', '/c', launcher, '--version'],
                                       capture_output=True, env=full, cwd=str(work), timeout=60)
                    self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                    self.assertEqual(result.stdout.split()[:1], [b'hflow'], result.stdout)
            # hflow.py는 런처가 켠 변수만 지운다(hflow가 띄우는 명령은 전과 같이 동작한다)
            code = ('import os, runpy, sys\n'
                    'sys.argv = ["hflow", "--version"]\n'
                    'try:\n    runpy.run_path(sys.argv_path, run_name="__main__")\n'
                    'except SystemExit:\n    print(os.environ.get("NoDefaultCurrentDirectoryInExePath", "unset"))\n')
            code = code.replace('sys.argv_path', repr(str(PLUGIN / 'scripts' / 'hflow.py')))
            for extra, expected in (({'HFLOW_CWD_GUARD': '1'}, 'unset'), ({}, '7')):
                with self.subTest(extra=extra):
                    full = dict(env, NoDefaultCurrentDirectoryInExePath='7', **extra)
                    result = spawn.run([sys.executable, '-B', '-c', code], capture_output=True, env=full, timeout=60)
                    self.assertEqual(result.stdout.decode().split()[-1], expected, result.stderr)

    def test_real_security_hook_passes_and_blocks(self):
        for shell in shells():
            with self.subTest(shell[0] + ' 적용 대상 아님'):
                result = self.run_hook(shell, 'PreToolUse', PLUGIN, {'HFLOW_PYTHON': sys.executable}, b'not json')
                self.assertEqual((result.returncode, result.stdout), (0, b''), result.stderr.decode('mbcs', 'replace'))
            with self.subTest(shell[0] + ' 작업 세션'):
                env = {'HFLOW_PYTHON': sys.executable, 'HFLOW_TASK': 'codex-hook-test'}
                result = self.run_hook(shell, 'PreToolUse', PLUGIN, env, b'not json')
                self.assertEqual(result.returncode, 2, result.stderr.decode('mbcs', 'replace'))
                self.assertIn('herdr-flow 보안 훅', result.stderr.decode('utf-8', 'replace'))


if __name__ == '__main__':
    unittest.main()
