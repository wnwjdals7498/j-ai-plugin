from __future__ import annotations

import codecs
import io
import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import Mock, call, patch

from hooks import pre_tool_use, session_start, stop
from ledger import cli, flows, migrate_apply, settings
from ledger.stdio import configure, restore_wrapper_env
from tests.fakes import FakePlaneServer
from tests.platform_support import child_env, home_env, nt_rules, windows_only

PLUGIN = Path(__file__).resolve().parent.parent / "plugins" / "forge-ledger"
MESSAGE = "forge-ledger: 입력을 UTF-8로 읽지 못해 검사하지 못함"
SWITCHES = ("MSYS2_ARG_CONV_EXCL", "MSYS_NO_PATHCONV")
FAKE_IP = "10." + "1.2.3"


class FakeStream:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def reconfigure(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)


class FakeStreams:
    def __init__(self) -> None:
        self.stdin = FakeStream()
        self.stdout = FakeStream()
        self.stderr = FakeStream()


class UndecodableStdin:
    def read(self) -> str:
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")


class ConfigureTests(unittest.TestCase):
    def test_configure_noop_on_posix(self) -> None:
        fake = FakeStreams()
        with patch("ledger.oscompat.IS_NT", False):
            configure(streams=fake)
        self.assertEqual((fake.stdin.calls, fake.stdout.calls, fake.stderr.calls), ([], [], []))

    def test_configure_nt_calls(self) -> None:
        fake = FakeStreams()
        with nt_rules():
            configure(streams=fake)
        self.assertEqual(fake.stdin.calls, [{"encoding": "utf-8-sig", "errors": "strict"}])
        self.assertEqual(fake.stdout.calls, [{"encoding": "utf-8", "errors": "replace", "newline": "\n"}])
        self.assertEqual(fake.stderr.calls, fake.stdout.calls)

    def test_configure_nt_skips_replaced_streams(self) -> None:
        # 부르는 쪽이 StringIO로 돌렸거나 스트림이 없으면(None) 건드리지 않는다.
        fake = FakeStreams()
        fake.stdin = None  # type: ignore[assignment]
        fake.stdout = io.StringIO()  # type: ignore[assignment]
        with nt_rules():
            configure(streams=fake)
        self.assertEqual(len(fake.stderr.calls), 1)


class RestoreWrapperEnvTests(unittest.TestCase):
    def test_restore_wrapper_env(self) -> None:
        env = {
            "FORGE_LEDGER_WRAPPED": "1",
            "MSYS2_ARG_CONV_EXCL": "*",
            "MSYS_NO_PATHCONV": "1",
            "FORGE_LEDGER_SAVED_MSYS_NO_PATHCONV": "0",
        }
        restore_wrapper_env(env)
        self.assertEqual(env, {"MSYS_NO_PATHCONV": "0"})

    def test_restore_without_marker_keeps_user_values(self) -> None:
        env = {"MSYS2_ARG_CONV_EXCL": "*", "MSYS_NO_PATHCONV": "1", "FORGE_LEDGER_SAVED_MSYS_NO_PATHCONV": "0"}
        before = dict(env)
        restore_wrapper_env(env)
        self.assertEqual(env, before)


class EntryPointTests(unittest.TestCase):
    def _assert_configures_first(self, run: Any) -> None:
        order = Mock()
        with tempfile.TemporaryDirectory() as tmp:
            env = {**home_env(Path(tmp)), "FORGE_LEDGER_STATE_DIR": str(Path(tmp) / "state")}
            with patch.dict(os.environ, env, clear=True):
                with patch("ledger.stdio.configure", order.configure):
                    with patch("ledger.stdio.restore_wrapper_env", order.restore):
                        with patch("sys.stdin", io.StringIO("{}")), redirect_stdout(io.StringIO()):
                            self.assertEqual(run(), 0)
                self.assertEqual(order.mock_calls, [call.configure(), call.restore(os.environ)])

    def test_hooks_configure_and_restore(self) -> None:
        for module in (pre_tool_use, session_start, stop):
            with self.subTest(hook=module.__name__):
                self._assert_configures_first(module.main)

    def test_ledger_script_configures_and_restores(self) -> None:
        script = runpy.run_path(str(PLUGIN / "scripts" / "ledger.py"), run_name="ledger_script")
        with patch("sys.path", list(sys.path)), patch("ledger.cli.main", return_value=0):
            self._assert_configures_first(script["_run"])


class UndecodableInputTests(unittest.TestCase):
    def _run_hook(self) -> tuple[int, str]:
        err = io.StringIO()
        # 시험 실행기의 진짜 sys.stdout/stderr를 reconfigure하지 않게 막는다.
        with patch.dict(os.environ), patch("ledger.stdio.configure"), patch("sys.stdin", UndecodableStdin()):
            with redirect_stderr(err):
                code = pre_tool_use.main()
        return code, err.getvalue()

    def test_pre_tool_use_reports_undecodable_input_on_nt(self) -> None:
        with nt_rules():
            self.assertEqual(self._run_hook(), (0, MESSAGE + "\n"))

    def test_pre_tool_use_undecodable_input_silent_on_posix(self) -> None:
        with patch("ledger.oscompat.IS_NT", False):
            self.assertEqual(self._run_hook(), (0, ""))


class BomInputTests(unittest.TestCase):
    def test_pre_tool_use_blocks_secret_after_bom_on_nt(self) -> None:
        payload = {
            "tool_name": "Write",
            "tool_input": {"file_path": "C:/r/.ledger/design/data.md", "content": f"서버 주소 {FAKE_IP}"},
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        for name, raw in (("BOM", codecs.BOM_UTF8 + body), ("BOM 없음", body)):
            with self.subTest(input=name):
                # 콘솔 코드 페이지가 UTF-8이 아닌 PC의 stdin. configure가 이 가짜를 utf-8-sig로 바꾼다.
                # stdout·stderr는 reconfigure가 없는 StringIO라 시험 실행기의 진짜 스트림은 바뀌지 않는다.
                stdin = io.TextIOWrapper(io.BytesIO(raw), encoding="cp949")
                err = io.StringIO()
                with nt_rules(), patch.dict(os.environ), patch("sys.stdin", stdin):
                    with redirect_stdout(io.StringIO()), redirect_stderr(err):
                        code = pre_tool_use.main()
                self.assertEqual(code, 2, err.getvalue())
                self.assertIn("forge-ledger: 비밀값(ipv4)이 있어 쓰기를 막았습니다", err.getvalue())


class GitEncodingTests(unittest.TestCase):
    def test_git_calls_use_text_encoding(self) -> None:
        repo = flows.Repo(root=Path("."), name="r")
        calls = (
            ("ledger.settings", lambda: settings._git(Path("."), "remote")),
            ("ledger.flows", lambda: flows.git_toplevel(Path("."))),
            ("ledger.cli", lambda: cli._git_head(Path("."))),
            ("ledger.migrate_apply", lambda: migrate_apply._require_branch(repo, "x")),
        )
        done = subprocess.CompletedProcess([], 0, "migrate/x\n", "")
        for module, run in calls:
            for is_nt, expected in ((True, "utf-8"), (False, None)):
                with self.subTest(module=module, nt=is_nt):
                    with patch("ledger.oscompat.IS_NT", is_nt):
                        with patch(module + ".subprocess.run", return_value=done) as spawn:
                            run()
                    self.assertEqual(spawn.call_args.kwargs.get("encoding", "없음"), expected)


@windows_only
class WindowsStdioTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()

    def test_pre_tool_use_blocks_secret_in_korean_emoji_input(self) -> None:
        payload = {
            "tool_name": "Write",
            "tool_input": {"file_path": "C:/r/.ledger/design/data.md", "content": f"서버 주소 🚀 {FAKE_IP}"},
        }
        # 콘솔 코드 페이지가 UTF-8이 아닌 PC를 흉내 낸다.
        env = child_env({**home_env(self.tmp), "PYTHONIOENCODING": "cp949", "PYTHONDONTWRITEBYTECODE": "1"})
        proc = subprocess.run(
            [sys.executable, str(PLUGIN / "hooks" / "pre_tool_use.py")],
            input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            capture_output=True,
            env=env,
            check=False,
            timeout=60,
        )
        err = proc.stderr.decode("utf-8")
        self.assertEqual(proc.returncode, 2, err)
        self.assertIn("forge-ledger: 비밀값(ipv4)이 있어 쓰기를 막았습니다", err)

    def test_git_root_with_korean_folder(self) -> None:
        repo = self.tmp / "한글 폴더" / "저장소"
        nested = repo / "하위"
        nested.mkdir(parents=True)
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True, capture_output=True)
        self.assertEqual(flows.git_toplevel(nested), repo.resolve())
        self.assertEqual(flows.Repo.discover(nested).root, repo.resolve())

    def test_verify_child_does_not_inherit_msys_switches(self) -> None:
        repo = self.tmp / "work"
        repo.mkdir()
        identity = ("-c", "user.name=tester", "-c", "user.email=tester@example.com")
        for args in (("init", "-q"), (*identity, "commit", "-q", "--allow-empty", "-m", "init")):
            subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
        server = FakePlaneServer()
        self.addCleanup(server.close)
        server.projects["p1"] = {"id": "p1", "identifier": "FL", "name": "sample"}
        server.items["p1"] = {"i1": {"id": "i1", "sequence_id": 1, "assignees": [], "labels": []}}
        env = child_env(
            {
                **home_env(self.tmp),
                "FORGE_LEDGER_PLANE_URL": server.base_url,
                "FORGE_LEDGER_PLANE_WORKSPACE": "forge",
                "FORGE_LEDGER_PLANE_TOKEN": "tok",
                "FORGE_LEDGER_STATE_DIR": str(self.tmp / "state"),
                "FORGE_LEDGER_PYTHON": Path(sys.executable).as_posix(),
                "PYTHONDONTWRITEBYTECODE": "1",
                # 사용자가 원래 정해 둔 값 하나, 정하지 않은 값 하나
                "MSYS_NO_PATHCONV": "0",
            }
        )
        names = (*SWITCHES, "FORGE_LEDGER_WRAPPED", *("FORGE_LEDGER_SAVED_" + name for name in SWITCHES))
        command = "printf '%s\\n' " + " ".join(f'"${{{name}-unset}}"' for name in names) + " > seen"
        proc = subprocess.run(
            [
                "sh",
                (PLUGIN / "scripts" / "py.sh").as_posix(),
                (PLUGIN / "scripts" / "ledger.py").as_posix(),
                *("work", "verify", "FL-1", "--cmd", command, "--run", "--repo", str(repo)),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            cwd=repo,
            check=False,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        seen = (repo / "seen").read_text(encoding="utf-8").splitlines()
        self.assertEqual(seen, ["unset", "0", "unset", "unset", "unset"])


if __name__ == "__main__":
    unittest.main()
