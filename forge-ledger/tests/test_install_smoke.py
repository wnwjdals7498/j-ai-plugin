from __future__ import annotations

import contextlib
import io
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
_CI_DIR = str(ROOT / "ci")
if _CI_DIR not in sys.path:
    sys.path.insert(0, _CI_DIR)

import install_smoke  # noqa: E402

PLUGIN = ROOT / "plugins" / "forge-ledger"
EXPECTED_NAMES = ["cli_help", "hooks_json", "wrapper", "session_start", "pre_tool_use_block", "pre_tool_use_allow"]
FAKE_IP = "10." + "1.2.3"


def _copy_plugin(dest_parent: Path) -> Path:
    dest = dest_parent / "forge-ledger"
    shutil.copytree(PLUGIN, dest, ignore=shutil.ignore_patterns("__pycache__"))
    return dest


class TestInstallSmoke(unittest.TestCase):
    def test_child_env_and_encoding(self) -> None:
        parent = {"PATH": "p", "HOME": "h", **{key: key.lower() for key in install_smoke.WINDOWS_ENV_KEYS}}
        base = {"PATH": "p", "PYTHONDONTWRITEBYTECODE": "1"}
        windows = {**base, **{key: key.lower() for key in install_smoke.WINDOWS_ENV_KEYS}}
        for system, expected in (("posix", base), ("nt", windows)):
            with self.subTest(system=system):
                fake_os = SimpleNamespace(name=system, environ=parent)
                done = subprocess.CompletedProcess([], 0, "", "")
                with patch.object(install_smoke, "os", fake_os):
                    with patch.object(install_smoke.subprocess, "run", return_value=done) as run:
                        install_smoke._run(["x"])
                self.assertEqual(run.call_args.kwargs["env"], expected)
                self.assertEqual(run.call_args.kwargs["encoding"], "utf-8")

    def test_wrapper_uses_given_python_and_names_posix_python3(self) -> None:
        # Windows 래퍼는 FORGE_LEDGER_PYTHON을 먼저 쓰고, Linux·macOS 래퍼는 PATH의 python3를 쓴다.
        done = subprocess.CompletedProcess([], 0, "", "")
        for system, detail in (("posix", install_smoke.POSIX_WRAPPER_NOTE), ("nt", "")):
            with self.subTest(system=system):
                with patch.object(install_smoke, "os", SimpleNamespace(name=system)):
                    with patch.object(install_smoke, "_run", return_value=done) as run:
                        result = install_smoke._check_wrapper(PLUGIN, "py-matrix")
                self.assertEqual(run.call_args.kwargs["extra_env"], {"FORGE_LEDGER_PYTHON": "py-matrix"})
                self.assertEqual(result, install_smoke.SmokeResult("wrapper", True, detail))

    def test_main_prints_korean_on_cp1252_strict_stdout(self) -> None:
        # Windows 러너의 파이프 stdout은 cp1252 strict다. 한국어 결과 줄에서 예외가 나지 않아야 한다.
        # newline="\n": 기본값이면 Windows에서 가짜 스트림 스스로 CRLF로 바꾼다(줄바꿈은 이 시험의 대상이 아니다).
        out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict", newline="\n")
        err = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="backslashreplace", newline="\n")
        results = [
            install_smoke.SmokeResult("cli_help", True, ""),
            install_smoke.SmokeResult("wrapper", False, "종료 1"),
        ]
        with patch.object(install_smoke, "run_smoke", return_value=results), patch.object(sys, "stdout", out):
            with patch.object(sys, "stderr", err):
                code = install_smoke.main(["--root", "r", "--python", "p"])
        out.flush()
        self.assertEqual(code, 1)
        self.assertEqual(out.buffer.getvalue().decode("utf-8"), "cli_help: 통과\nwrapper: 실패 종료 1\n")
        # 인코딩만 바꾸고 원래 오류 처리 방식은 지킨다.
        self.assertEqual((out.encoding, out.errors), ("utf-8", "strict"))
        self.assertEqual((err.encoding, err.errors), ("utf-8", "backslashreplace"))

    def test_repo_plugin_passes_all_checks(self) -> None:
        results = install_smoke.run_smoke(PLUGIN, sys.executable)
        self.assertEqual([r.name for r in results], EXPECTED_NAMES)
        for result in results:
            self.assertTrue(result.ok, f"{result.name}: {result.detail}")

    def test_detects_hook_that_does_not_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_plugin(Path(tmp))
            (root / "hooks" / "pre_tool_use.py").write_text("import sys; sys.exit(0)\n", encoding="utf-8")
            results = install_smoke.run_smoke(root, sys.executable)
        self.assertEqual([r.name for r in results], EXPECTED_NAMES)
        by_name = {r.name: r.ok for r in results}
        self.assertFalse(by_name["pre_tool_use_block"])
        for name in EXPECTED_NAMES:
            if name != "pre_tool_use_block":
                self.assertTrue(by_name[name], name)

    def test_detects_missing_hook_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_plugin(Path(tmp))
            (root / "hooks" / "session_start.py").unlink()
            results = install_smoke.run_smoke(root, sys.executable)
        by_name = {r.name: r.ok for r in results}
        self.assertFalse(by_name["hooks_json"])
        self.assertFalse(by_name["session_start"])
        self.assertTrue(by_name["cli_help"])

    def test_detects_wrapper_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_plugin(Path(tmp))
            (root / "scripts" / "py.sh").write_bytes(b"exit 3\n")
            results = install_smoke.run_smoke(root, sys.executable)
        by_name = {r.name: (r.ok, r.detail) for r in results}
        self.assertEqual(by_name["wrapper"], (False, "종료 3"))
        self.assertTrue(by_name["cli_help"][0])

    def test_main_exit_codes_and_output(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = install_smoke.main(["--root", str(PLUGIN), "--python", sys.executable])
        self.assertEqual(code, 0)
        self.assertIn("pre_tool_use_block: 통과", out.getvalue())

        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_plugin(Path(tmp))
            (root / "hooks" / "pre_tool_use.py").write_text("import sys; sys.exit(0)\n", encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                code = install_smoke.main(["--root", str(root), "--python", sys.executable])
        self.assertEqual(code, 1)
        self.assertIn("실패", out.getvalue())

    def test_output_has_no_fake_secret(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            install_smoke.main(["--root", str(PLUGIN), "--python", sys.executable])
        self.assertNotIn(FAKE_IP, out.getvalue())
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_plugin(Path(tmp))
            # 훅이 비밀값을 그대로 되풀이해 출력해도 detail에는 담기지 않아야 한다.
            (root / "hooks" / "pre_tool_use.py").write_text(
                "import sys\nsys.stderr.write(sys.stdin.read())\nsys.exit(0)\n", encoding="utf-8"
            )
            results = install_smoke.run_smoke(root, sys.executable)
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                install_smoke.main(["--root", str(root), "--python", sys.executable])
        for result in results:
            self.assertNotIn(FAKE_IP, result.detail)
        self.assertNotIn(FAKE_IP, out.getvalue())


if __name__ == "__main__":
    unittest.main()
