"""`hflow.proc`: Windows에서 콘솔 창이 뜨지 않게 프로세스를 만드는 유일한 통로.

원인과 설명은 `hflow/proc.py` 머리말을 본다. 아래 Windows 시험은 창을 만들지 않는 방식으로(콘솔 유무·창 핸들·보이는 최상위 창 목록)
검사한다. 고치기 전의 방식(`DETACHED_PROCESS`)으로는 어떤 시험도 돌리지 않는다.
"""
import json
import os
from pathlib import Path
import shutil
import signal
import sys
import tempfile
import time
import unittest
from unittest import mock

import support
from hflow import proc, util

PROBE = support.TESTS / '_console_probe.py'
WINDOWS_ONLY = unittest.skipUnless(os.name == 'nt', 'Windows 전용')


class SpawnKwargsTest(unittest.TestCase):
    def test_windows_children_get_no_window(self):
        kw = proc.spawn_kwargs({}, windows=True)
        self.assertTrue(kw['creationflags'] & proc.CREATE_NO_WINDOW)
        self.assertFalse(kw['creationflags'] & (proc.DETACHED_PROCESS | proc.CREATE_NEW_CONSOLE))
        self.assertNotIn('start_new_session', kw)

    @WINDOWS_ONLY
    def test_windows_children_start_hidden(self):
        import subprocess
        info = proc.spawn_kwargs({}, windows=True)['startupinfo']
        self.assertTrue(info.dwFlags & subprocess.STARTF_USESHOWWINDOW)
        self.assertEqual(info.wShowWindow, 0)

    def test_a_detached_windows_process_is_not_consoleless(self):
        """DETACHED_PROCESS를 쓰면 CREATE_NO_WINDOW가 무시되고 콘솔이 없어져, 그 자식마다 창이 뜬다."""
        flags = proc.spawn_kwargs({}, detach=True, windows=True)['creationflags']
        self.assertEqual(flags, proc.CREATE_NO_WINDOW | proc.CREATE_NEW_PROCESS_GROUP)
        self.assertFalse(flags & proc.DETACHED_PROCESS)

    def test_group_without_detach_on_windows_is_a_new_process_group_only(self):
        flags = proc.spawn_kwargs({}, group=True, windows=True)['creationflags']
        self.assertEqual(flags, proc.CREATE_NO_WINDOW | proc.CREATE_NEW_PROCESS_GROUP)

    def test_callers_flags_are_kept_and_console_creating_flags_are_refused(self):
        kw = proc.spawn_kwargs({'creationflags': 0x4000, 'cwd': 'x'}, windows=True)
        self.assertEqual(kw['creationflags'], 0x4000 | proc.CREATE_NO_WINDOW)
        self.assertEqual(kw['cwd'], 'x')
        for bad in (proc.DETACHED_PROCESS, proc.CREATE_NEW_CONSOLE, proc.DETACHED_PROCESS | proc.CREATE_NO_WINDOW):
            with self.assertRaises(ValueError):
                proc.spawn_kwargs({'creationflags': bad}, windows=True)

    def test_posix_uses_sessions_not_creation_flags(self):
        self.assertEqual(proc.spawn_kwargs({'cwd': 'x'}, windows=False), {'cwd': 'x'})
        self.assertEqual(proc.spawn_kwargs({}, group=True, windows=False), {'start_new_session': True})
        self.assertEqual(proc.spawn_kwargs({}, detach=True, windows=False), {'start_new_session': True})

    def test_the_input_dict_is_not_modified(self):
        original = {'cwd': 'x'}
        proc.spawn_kwargs(original, detach=True, windows=True)
        self.assertEqual(original, {'cwd': 'x'})

    def test_run_popen_and_spawn_detached_pass_through_the_arguments(self):
        with mock.patch.object(proc.subprocess, 'Popen') as popen, mock.patch.object(proc.subprocess, 'run') as run:
            proc.run(['./a'], capture_output=True, timeout=3)
            proc.popen(['./b'], group=True, cwd='c')
            proc.spawn_detached(['./d'], stdout=proc.DEVNULL)
        self.assertEqual(run.call_args[0], (['./a'],))
        self.assertEqual((run.call_args[1]['capture_output'], run.call_args[1]['timeout']), (True, 3))
        self.assertEqual(popen.call_args_list[0][0], (['./b'],))
        self.assertEqual(popen.call_args_list[0][1]['cwd'], 'c')
        self.assertEqual(popen.call_args_list[1][0], (['./d'],))
        self.assertEqual(popen.call_args_list[1][1]['stdout'], proc.DEVNULL)
        if os.name == 'nt':
            for kwargs in (run.call_args[1], popen.call_args_list[0][1], popen.call_args_list[1][1]):
                self.assertTrue(kwargs['creationflags'] & proc.CREATE_NO_WINDOW)
            self.assertTrue(popen.call_args_list[1][1]['creationflags'] & proc.CREATE_NEW_PROCESS_GROUP)
        else:
            self.assertTrue(popen.call_args_list[0][1]['start_new_session'])
            self.assertTrue(popen.call_args_list[1][1]['start_new_session'])
            self.assertNotIn('start_new_session', run.call_args[1])

    def test_kill_tree_reports_whether_it_tried(self):
        with mock.patch.object(proc, 'run') as run:
            self.assertTrue(proc.kill_tree(123, windows=True))
        self.assertEqual(run.call_args[0][0], ['taskkill', '/F', '/T', '/PID', '123'])
        self.assertFalse(proc.kill_tree('not-a-pid', windows=True))


@WINDOWS_ONLY
class CurrentFolderLookupTest(unittest.TestCase):
    """맨이름 프로그램은 PATH에서만 찾는다(현재 폴더에 심은 파일을 실행하지 않는다)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work, self.tools = Path(tmp.name) / 'work', Path(tmp.name) / 'tools'
        for folder in (self.work, self.tools):
            folder.mkdir()
            (folder / 'hfprobe.cmd').write_bytes(('@echo %s\r\n' % folder.name).encode('ascii'))
        shutil.copyfile(os.path.join(os.environ['SystemRoot'], 'System32', 'whoami.exe'), self.work / 'hfexe.exe')
        previous = os.getcwd()
        self.addCleanup(os.chdir, previous)   # 정리는 역순이라 폴더를 지우기 전에 돌아온다
        os.chdir(self.work)
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop('NoDefaultCurrentDirectoryInExePath', None)

    def test_a_planted_program_is_not_found(self):
        self.assertIsNone(proc.which('hfprobe'))
        self.assertIsNone(proc.which('hfexe'))
        for name in ('hfprobe', 'hfexe'):
            with self.subTest(name), self.assertRaises(OSError):
                proc.run([name], capture_output=True, timeout=30)

    def test_the_program_on_path_wins_over_the_current_folder(self):
        os.environ['PATH'] = os.pathsep.join(['.', str(self.tools), os.environ['PATH']])
        self.assertEqual(os.path.normcase(proc.which('hfprobe')), os.path.normcase(str(self.tools / 'hfprobe.cmd')))
        result = proc.run(['hfprobe'], capture_output=True, timeout=30)
        self.assertEqual(result.stdout.strip(), b'tools', result.stderr)
        child = proc.popen(['hfprobe'], stdout=proc.PIPE)
        self.assertEqual(child.communicate(timeout=30)[0].strip(), b'tools')

    def test_names_with_a_folder_and_command_strings_are_left_to_the_caller(self):
        self.assertEqual(proc.run(['.\\hfprobe.cmd'], capture_output=True, timeout=30).stdout.strip(), b'work')
        self.assertEqual(proc.run('.\\hfprobe.cmd', shell=True, capture_output=True, timeout=30).stdout.strip(), b'work')


class PosixKillTreeTest(unittest.TestCase):
    """POSIX `kill_tree`의 대상 선택. 시험은 killpg·kill·getpgid·getpgrp를 모두 대체해 실제 신호를 보내지 않는다.

    (대체하지 않은 시험이 Linux에서 init 그룹·시험 러너 그룹에 SIGKILL을 보내 WSL 세션이 통째로 종료된 적이 있다.
    Windows에는 이 함수들이 없어 create=True로 만든다.)
    """
    SELF_GROUP = 5000

    def run_kill(self, pid, group=True, groups=None):
        groups = groups or {}
        calls = []
        patches = [
            mock.patch.object(os, 'killpg', lambda pgid, sig: calls.append(('killpg', pgid, sig)), create=True),
            mock.patch.object(os, 'kill', lambda target, sig: calls.append(('kill', target, sig)), create=True),
            mock.patch.object(os, 'getpgid', lambda target: groups.get(target, target), create=True),
            mock.patch.object(os, 'getpgrp', lambda: self.SELF_GROUP, create=True),
            mock.patch.object(signal, 'SIGKILL', 9, create=True),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        return proc.kill_tree(pid, group=group, windows=False), calls

    def test_a_child_in_its_own_group_is_killed_as_a_group(self):
        result, calls = self.run_kill(4321, groups={4321: 4321})
        self.assertTrue(result)
        self.assertEqual([c[:2] for c in calls], [('killpg', 4321)])

    def test_group_false_signals_only_that_process(self):
        result, calls = self.run_kill(4321, group=False, groups={4321: 4321})
        self.assertTrue(result)
        self.assertEqual([c[:2] for c in calls], [('kill', 4321)])

    def test_pid_one_and_below_get_no_signal(self):
        for pid in (1, 0, -1, -9999):
            for group in (True, False):
                result, calls = self.run_kill(pid, group=group)
                self.assertFalse(result, (pid, group))
                self.assertEqual(calls, [], (pid, group))

    def test_own_pid_gets_no_signal(self):
        result, calls = self.run_kill(os.getpid(), groups={os.getpid(): self.SELF_GROUP})
        self.assertFalse(result)
        self.assertEqual(calls, [])

    def test_a_child_in_the_callers_group_is_signalled_alone_not_by_group(self):
        result, calls = self.run_kill(4321, groups={4321: self.SELF_GROUP})
        self.assertTrue(result)
        self.assertEqual([c[:2] for c in calls], [('kill', 4321)])

    def test_a_child_whose_group_is_init_is_signalled_alone(self):
        for pgid in (1, 0):
            result, calls = self.run_kill(4321, groups={4321: pgid})
            self.assertTrue(result)
            self.assertEqual([c[:2] for c in calls], [('kill', 4321)], pgid)

    def test_a_missing_process_is_reported_not_raised(self):
        def gone(target):
            raise ProcessLookupError(target)
        with mock.patch.object(os, 'getpgid', gone, create=True), \
                mock.patch.object(os, 'getpgrp', lambda: self.SELF_GROUP, create=True), \
                mock.patch.object(signal, 'SIGKILL', 9, create=True), \
                mock.patch.object(os, 'killpg', mock.Mock(), create=True) as killpg, \
                mock.patch.object(os, 'kill', mock.Mock(), create=True) as kill:
            self.assertFalse(proc.kill_tree(4321, windows=False))
        killpg.assert_not_called()
        kill.assert_not_called()

    def test_non_numeric_pid_is_reported_not_raised(self):
        result, calls = self.run_kill('not-a-pid')
        self.assertFalse(result)
        self.assertEqual(calls, [])


@WINDOWS_ONLY
class WindowsConsoleTest(unittest.TestCase):
    """실제 Windows 프로세스로 확인한다. 정상 구현에서는 어떤 창도 생기지 않는다."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='hflow-con-'))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def start(self, *args):
        out = self.tmp / ('r%d.json' % len(list(self.tmp.iterdir())))
        child = proc.spawn_detached([sys.executable, str(PROBE), args[0], str(out)] + list(args[1:]), stdin=proc.DEVNULL,
                                    stdout=proc.DEVNULL, stderr=proc.DEVNULL)
        self.addCleanup(lambda: child.poll() is None and proc.kill_tree(child.pid))
        return child, out

    def finish(self, child, out):
        child.wait(timeout=60)
        self.assertTrue(out.is_file(), '조사기가 결과를 쓰지 않았다(종료 코드 %s)' % child.returncode)
        return json.loads(out.read_text(encoding='utf-8'))

    def test_a_detached_process_and_its_console_children_open_no_window(self):
        before = support.visible_console_windows()
        child, out = self.start('chain', str(support.PLUGIN))
        result = self.finish(child, out)
        for who in ('self', 'child'):
            self.assertGreaterEqual(result[who]['console_procs'], 1, '%s: 콘솔이 없으면 콘솔 자식이 새 창을 만든다' % who)
            self.assertEqual(result[who]['hwnd'], 0, '%s: 콘솔 창이 보인다' % who)
        self.assertEqual(support.visible_console_windows() - before, set(), '새로 보이는 콘솔 창이 생겼다')

    def test_run_children_get_a_hidden_console_even_from_a_consoleless_parent(self):
        """콘솔 없는 부모에서도 proc.run의 자식은 자기 숨은 콘솔을 갖는다."""
        before = support.visible_console_windows()
        done = proc.run([sys.executable, str(PROBE), 'leaf'], capture_output=True, timeout=60)
        state = json.loads(done.stdout.decode('utf-8'))
        self.assertGreaterEqual(state['console_procs'], 1)
        self.assertEqual(state['hwnd'], 0)
        self.assertEqual(support.visible_console_windows() - before, set())


@WINDOWS_ONLY
class ContainmentTest(unittest.TestCase):
    def test_a_killed_test_process_takes_its_detached_children_with_it(self):
        tmp = Path(tempfile.mkdtemp(prefix='hflow-job-'))
        self.addCleanup(shutil.rmtree, str(tmp), True)
        pid_file = tmp / 'sleeper.pid'
        runner = ("import sys; sys.path.insert(0, %r); import os, support; from hflow import proc; assert os.environ.get('HFLOW_TEST_CONTAINED') == '1', 'no job'\n"
                  "child = proc.spawn_detached([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
                  "open(%r, 'w').write(str(child.pid)); time.sleep(120)") % (str(support.TESTS), str(pid_file))
        env = {k: v for k, v in os.environ.items() if k != 'HFLOW_TEST_CONTAINED'}
        child = proc.popen([sys.executable, '-c', 'import time\n' + runner], env=env)
        sleeper = None
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and not (pid_file.is_file() and pid_file.read_text(encoding='utf-8')):
                time.sleep(0.1)
            self.assertTrue(pid_file.is_file(), '시험 프로세스가 분리 자식을 띄우지 못했다')
            sleeper = int(pid_file.read_text(encoding='utf-8'))
            self.assertTrue(util.process_start(sleeper), '분리 자식이 살아 있어야 한다')
            child.kill()                  # 이 프로세스만 강제 종료(트리째가 아니다)
            child.wait(timeout=30)
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and util.process_start(sleeper):
                time.sleep(0.2)
            self.assertEqual(util.process_start(sleeper), '', '시험 프로세스가 죽었는데 분리 자식이 남았다')
        finally:
            if child.poll() is None:
                proc.kill_tree(child.pid)
            if sleeper and util.process_start(sleeper):
                proc.kill_tree(sleeper)


if __name__ == '__main__':
    unittest.main()
