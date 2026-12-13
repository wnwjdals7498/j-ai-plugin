"""프로세스 생성은 `hflow.proc` 한 곳으로만 한다: 직접 `subprocess`로 프로세스를 만드는 새 코드가 생기면 실패한다.

Windows에서 콘솔 창이 뜨는 결함의 재발 방지다. 소스(`plugins/`)와 시험(`tests/`) 모두 대상이다.
"""
import ast
from pathlib import Path
import unittest

import support  # noqa: F401  (import 경로)

ROOT = support.TESTS.parent
ALLOWED = {support.PLUGIN / 'hflow' / 'proc.py'}
# 프로세스를 만드는 subprocess 함수·클래스. 상수와 예외(PIPE, TimeoutExpired 등)는 막지 않는다.
SUBPROCESS_SPAWNERS = {'run', 'Popen', 'call', 'check_call', 'check_output', 'getoutput', 'getstatusoutput'}
OS_SPAWNERS = {'system', 'popen', 'startfile', 'execv', 'execve', 'execvp', 'execvpe', 'execl', 'execle', 'execlp', 'execlpe',
               'spawnl', 'spawnle', 'spawnlp', 'spawnlpe', 'spawnv', 'spawnve', 'spawnvp', 'spawnvpe',
               'posix_spawn', 'posix_spawnp'}
ASYNCIO_SPAWNERS = {'create_subprocess_exec', 'create_subprocess_shell'}


def violations(source, filename='<src>'):
    """소스에서 `subprocess`·`os`·`asyncio`로 프로세스를 직접 만드는 지점: [(줄, 설명)]."""
    tree = ast.parse(source, filename)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            owner, name = node.value.id, node.attr
            if (owner == 'subprocess' and name in SUBPROCESS_SPAWNERS) or (owner == 'os' and name in OS_SPAWNERS) \
                    or (owner == 'asyncio' and name in ASYNCIO_SPAWNERS):
                found.append((node.lineno, '%s.%s' % (owner, name)))
        elif isinstance(node, ast.ImportFrom) and node.module in ('subprocess', 'os', 'asyncio'):
            allowed = {'subprocess': SUBPROCESS_SPAWNERS, 'os': OS_SPAWNERS, 'asyncio': ASYNCIO_SPAWNERS}[node.module]
            for alias in node.names:
                if alias.name in allowed:
                    found.append((node.lineno, 'from %s import %s' % (node.module, alias.name)))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == '__import__' and node.args \
                and isinstance(node.args[0], ast.Constant) and node.args[0].value == 'subprocess':
            found.append((node.lineno, '__import__("subprocess")'))
    return found


def scan_files():
    for base in (ROOT / 'plugins', ROOT / 'tests'):
        for path in sorted(base.rglob('*.py')):
            if '__pycache__' not in path.parts and path not in ALLOWED and path != Path(__file__).resolve():
                yield path


class DirectSubprocessTest(unittest.TestCase):
    def test_nobody_but_proc_creates_processes(self):
        bad = []
        for path in scan_files():
            for line, what in violations(path.read_text(encoding='utf-8'), str(path)):
                bad.append('%s:%d %s' % (path.relative_to(ROOT).as_posix(), line, what))
        self.assertEqual(bad, [], '프로세스는 hflow.proc(run·popen·spawn_detached)로만 만든다(Windows 콘솔 창 방지):\n' + '\n'.join(bad))

    def test_the_scanner_catches_each_form(self):
        cases = ['import subprocess\nsubprocess.run(["x"])', 'import subprocess\nsubprocess.Popen(["x"])',
                 'import subprocess\nf = subprocess.run', 'import subprocess\nsubprocess.check_output(["x"])',
                 'from subprocess import run', 'from subprocess import Popen as P', 'import os\nos.system("x")',
                 'import os\nos.popen("x")', 'import os\nos.startfile("x")', 'import asyncio\nasyncio.create_subprocess_exec("x")',
                 'x = __import__("subprocess")']
        for source in cases:
            self.assertTrue(violations(source), source)

    def test_constants_and_exceptions_are_allowed(self):
        source = 'import subprocess\nx = (subprocess.PIPE, subprocess.DEVNULL, subprocess.TimeoutExpired, subprocess.CompletedProcess)'
        self.assertEqual(violations(source), [])

    def test_proc_is_the_only_exception(self):
        self.assertTrue(violations((support.PLUGIN / 'hflow' / 'proc.py').read_text(encoding='utf-8')))
        self.assertEqual(ALLOWED, {support.PLUGIN / 'hflow' / 'proc.py'})


if __name__ == '__main__':
    unittest.main()
