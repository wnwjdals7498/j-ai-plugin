from __future__ import annotations

import io
import os
import queue
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from unittest.mock import Mock, patch

from ledger import proc
from ledger.dashboard import DashboardApp, make_server, serve
from ledger.hubstore import HubStore
from ledger.proc import ShellNotFound
from tests import test_work
from tests.platform_support import child_env, nt_rules, windows_only

_PLUGIN = Path(__file__).resolve().parent.parent / "plugins" / "forge-ledger"
_NO_SH = "검증 명령을 실행할 sh가 없음(Git for Windows 필요)"
_NEW_GROUP = 0x00000200
_BREAKAWAY = 0x01000000
_NO_WINDOW = 0x08000000
_DETACHED_PROCESS = 0x00000008
_QUIET = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}


class SpawnDetachedTest(unittest.TestCase):
    def test_posix_spawn_kwargs_unchanged(self) -> None:
        popen = Mock()
        with patch("ledger.oscompat.IS_NT", False):
            proc.spawn_detached(["x"], {"A": "1"}, popen=popen)
        popen.assert_called_once_with(["x"], env={"A": "1"}, start_new_session=True, **_QUIET)

    def test_nt_spawn_flags_without_window(self) -> None:
        popen = Mock()
        with nt_rules():
            proc.spawn_detached(["x"], {"A": "1"}, popen=popen)
        popen.assert_called_once_with(
            ["x"], env={"A": "1"}, creationflags=_NEW_GROUP | _BREAKAWAY | _NO_WINDOW, **_QUIET
        )

    def test_nt_spawn_retries_without_breakaway(self) -> None:
        calls: list[dict[str, Any]] = []

        def popen(argv: list[str], **kwargs: Any) -> None:
            calls.append({"argv": argv, **kwargs})
            if len(calls) == 1:
                raise PermissionError("작업 개체가 이탈을 막음")

        with nt_rules():
            proc.spawn_detached(["x"], {"A": "1"}, popen=popen)
        self.assertEqual(
            calls,
            [
                {"argv": ["x"], "env": {"A": "1"}, "creationflags": _NEW_GROUP | _BREAKAWAY | _NO_WINDOW, **_QUIET},
                {"argv": ["x"], "env": {"A": "1"}, "creationflags": _NEW_GROUP | _NO_WINDOW, **_QUIET},
            ],
        )

    def test_nt_spawn_second_failure_propagates(self) -> None:
        popen = Mock(side_effect=OSError("실행 불가"))
        with nt_rules(), self.assertRaises(OSError):
            proc.spawn_detached(["x"], {}, popen=popen)
        self.assertEqual(popen.call_count, 2)

    def test_baseline_popen_patch_reaches_spawn(self) -> None:
        with patch("ledger.oscompat.IS_NT", False), patch("subprocess.Popen") as popen:
            proc.spawn_detached(["x"], {"A": "1"})
        popen.assert_called_once()
        self.assertIs(popen.call_args.kwargs["start_new_session"], True)

    @windows_only
    def test_detached_child_outlives_parent_without_window(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        marker = Path(tmp.name) / "marker.txt"
        child = (
            "import pathlib, subprocess, sys, time\n"
            "time.sleep(1)\n"
            "out = subprocess.run(['git', '--version'], capture_output=True, text=True).stdout\n"
            "pathlib.Path(sys.argv[1]).write_text(out, encoding='utf-8')\n"
        )
        parent = (
            "import os, sys\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from ledger import proc\n"
            "proc.spawn_detached([sys.executable, '-c', sys.argv[2], sys.argv[3]], dict(os.environ))\n"
        )
        done = subprocess.run(
            [sys.executable, "-c", parent, str(_PLUGIN), child, str(marker)], env=child_env({}), timeout=30
        )
        self.assertEqual(done.returncode, 0)
        deadline = time.monotonic() + 30
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertIn("git version", marker.read_text(encoding="utf-8"))  # 부모가 끝난 뒤 손자 git까지 돌았다
        # 창이 뜨지 않음은 플래그로 대신 본다: 숨은 콘솔을 물려주고, 콘솔 없는 실행은 쓰지 않는다.
        popen = Mock()
        proc.spawn_detached(["x"], {}, popen=popen)
        flags = popen.call_args.kwargs["creationflags"]
        self.assertTrue(flags & _NO_WINDOW)
        self.assertFalse(flags & _DETACHED_PROCESS)


class FindShTest(unittest.TestCase):
    def test_posix_uses_plain_sh(self) -> None:
        which = Mock(return_value=None)
        with patch("ledger.oscompat.IS_NT", False):
            self.assertEqual(proc.find_sh({}, which=which), "sh")
        which.assert_not_called()

    def test_find_sh_nt_order(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        bash = Path(tmp.name) / "bash.exe"
        bash.write_bytes(b"")
        env = {"CLAUDE_CODE_GIT_BASH_PATH": str(bash)}
        with nt_rules():
            found = Mock(return_value="C:/Program Files/Git/usr/bin/sh.exe")
            self.assertEqual(proc.find_sh(env, which=found), "C:/Program Files/Git/usr/bin/sh.exe")
            found.assert_called_once_with("sh")
            self.assertEqual(proc.find_sh(env, which=lambda _: None), str(bash))
            for missing in ({}, {"CLAUDE_CODE_GIT_BASH_PATH": str(Path(tmp.name) / "none.exe")}):
                with self.subTest(env=missing), self.assertRaises(ShellNotFound) as raised:
                    proc.find_sh(missing, which=lambda _: None)
                self.assertEqual(str(raised.exception), _NO_SH)
                self.assertIsInstance(raised.exception, ValueError)

    def test_default_which_is_looked_up_at_call_time(self) -> None:
        with nt_rules(), patch("shutil.which", return_value="C:/Git/bin/sh.exe") as which:
            self.assertEqual(proc.find_sh({}), "C:/Git/bin/sh.exe")
        which.assert_called_once_with("sh")


class VerifyShellTest(unittest.TestCase):
    # `work` CLI 시험의 준비(가짜 Plane, 커밋 하나인 저장소)를 그대로 쓴다.
    setUp = test_work.WorkCliTest.setUp
    _git = test_work.WorkCliTest._git
    _run = test_work.WorkCliTest._run
    _comments = test_work.WorkCliTest._comments

    def test_verify_without_sh_records_nothing(self) -> None:
        with patch("ledger.proc.find_sh", side_effect=ShellNotFound(_NO_SH)):
            rc, out, err = self._run("verify", "FL-1", "--cmd", "exit 0", "--run")
        self.assertEqual(rc, 1, out)
        self.assertIn("검증 명령을 실행할 sh가 없음", err)
        self.assertEqual(self._comments(), [])

    def test_verify_run_uses_found_shell(self) -> None:
        with patch("ledger.proc.find_sh", return_value="sh") as find:
            rc, _, err = self._run("verify", "FL-1", "--cmd", "exit 0", "--run")
        self.assertEqual(rc, 0, err)
        find.assert_called_once_with(os.environ)

    @windows_only
    def test_verify_run_records_exit_code_3(self) -> None:
        rc, out, err = self._run("verify", "FL-1", "--cmd", "exit 3", "--run")
        self.assertEqual(rc, 1, err)
        self.assertIn("exit=3", out)
        self.assertEqual(self._comments(), [f"<p>[검증] head={self.head[:7]} exit=3 cmd=exit 3</p>"])


class _RecordingEvent(threading.Event):
    def __init__(self) -> None:
        super().__init__()
        self.timeouts: list[Optional[float]] = []

    def wait(self, timeout: Optional[float] = None) -> bool:
        self.timeouts.append(timeout)
        return super().wait(timeout)


class DashboardWaitTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.app = DashboardApp(
            HubStore(self.tmp), "t" * 32, 600, _PLUGIN / "dashboard", lambda: datetime.now(timezone.utc)
        )

    def test_serve_stops_when_event_set(self) -> None:
        stop = _RecordingEvent()
        out = io.StringIO()
        done: list[int] = []
        runner = threading.Thread(target=lambda: done.append(serve(self.app, "127.0.0.1", 0, lambda: None, out, stop)))
        runner.start()
        deadline = time.monotonic() + 5
        while not out.getvalue() and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.05)
        stop.set()
        runner.join(1.5)
        self.assertFalse(runner.is_alive())
        self.assertEqual(done, [0])
        self.assertIn(1.0, stop.timeouts)  # 시간 제한 없는 대기는 Windows에서 Ctrl+C로 깨지 않는다
        self.assertNotIn(None, stop.timeouts)

    def test_server_reuse_address_off_only_on_nt(self) -> None:
        for nt, expected in ((False, True), (True, False)):
            with self.subTest(nt=nt), patch("ledger.oscompat.IS_NT", nt):
                server = make_server(self.app, "127.0.0.1", 0)
                server.server_close()
                self.assertEqual(bool(server.allow_reuse_address), expected)

    @windows_only
    def test_dashboard_port_not_shared(self) -> None:
        first = make_server(self.app, "127.0.0.1", 0)
        self.addCleanup(first.server_close)
        with self.assertRaises(OSError):
            make_server(self.app, "127.0.0.1", first.server_address[1]).server_close()

    @windows_only
    def test_dashboard_ctrl_break_exits_0(self) -> None:
        child = subprocess.Popen(
            [sys.executable, str(_PLUGIN / "scripts" / "ledger.py"), "dashboard"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=child_env({"FORGE_LEDGER_STATE_DIR": str(self.tmp / "state")}),
            creationflags=_NEW_GROUP,
        )
        stream = child.stdout
        assert stream is not None
        self.addCleanup(stream.close)
        self.addCleanup(child.kill)
        lines: queue.Queue[bytes] = queue.Queue()
        threading.Thread(target=lambda: lines.put(stream.readline()), daemon=True).start()
        self.assertIn("대시보드: http://127.0.0.1:", lines.get(timeout=20).decode("utf-8"))
        child.send_signal(signal.CTRL_BREAK_EVENT)
        self.assertEqual(child.wait(20), 0)
