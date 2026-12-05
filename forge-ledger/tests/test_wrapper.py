"""`scripts/py.sh`: 가짜 `uname`·후보 실행 파일을 PATH 앞에 두고 실제 `sh`로 돌린다."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path
from typing import Optional

from tests.platform_support import child_env, home_env, make_executable, posix_only, windows_only

PLUGIN = Path(__file__).resolve().parent.parent / "plugins" / "forge-ledger"
WRAPPER = PLUGIN / "scripts" / "py.sh"
MESSAGE = "forge-ledger: Python 3.9 이상을 찾지 못함. Python을 설치하거나 FORGE_LEDGER_PYTHON에 python.exe 경로를 지정"
WINDOWS_UNAME = "MINGW64_NT-10.0"
SWITCHES = ("MSYS2_ARG_CONV_EXCL", "MSYS_NO_PATHCONV")

# 버전 검사 호출은 `calls`에, 실제 실행은 이름·인자·표준 입력·환경을 남긴다.
# 버전 검사식은 진짜 Python에서 `sys.version_info`만 바꿔 평가한다.
_CANDIDATE = """#!/bin/sh
name={label}
if [ "$1" = -3 ]; then name="$name -3"; shift; fi
case "$1 $2" in
"-c "*version_info*)
    printf '%s\\n' "$name" >>"$FAKE_OUT/calls"
    cat >/dev/null
    {check}
    ;;
esac
printf '%s' "$name" >"$FAKE_OUT/chosen"
printf '%s\\0' "$@" >"$FAKE_OUT/argv"
cat >"$FAKE_OUT/stdin"
env -0 >"$FAKE_OUT/env"
exit {code}
"""


class WrapperTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()

    def script(self, name: str, text: str, folder: Optional[Path] = None) -> Path:
        path = (folder or self.bin) / name
        path.write_bytes(text.encode("utf-8"))
        make_executable(path)
        return path

    def uname(self, value: str) -> None:
        self.script("uname", f"#!/bin/sh\necho {value}\n")

    def candidate(
        self,
        name: str,
        version: Optional[tuple[int, int]],
        *,
        code: int = 0,
        folder: Optional[Path] = None,
        label: Optional[str] = None,
    ) -> Path:
        """`version`이 None이면 Store 가짜처럼 버전 검사가 실패한다(9009의 하위 바이트 49)."""
        if version is None:
            check = "exit 49"
        else:
            program = f"import sys; sys.version_info = {version!r}; exec(sys.argv[1])"
            check = f'exec {shlex.quote(sys.executable)} -c {shlex.quote(program)} "$2"'
        text = _CANDIDATE.format(label=shlex.quote(label or name), check=check, code=code)
        return self.script(name, text, folder)

    def run_wrapper(
        self, *args: str, env: Optional[Mapping[str, str]] = None, stdin: str = ""
    ) -> subprocess.CompletedProcess[str]:
        values = {"PATH": str(self.bin) + os.pathsep + os.environ.get("PATH", ""), "FAKE_OUT": self.tmp.as_posix()}
        values.update(env or {})
        return subprocess.run(
            ["sh", WRAPPER.as_posix(), *args],
            input=stdin,
            text=True,
            encoding="utf-8",
            capture_output=True,
            env=child_env(values),
            check=False,
            timeout=60,
        )

    def read(self, name: str) -> str:
        path = self.tmp / name
        return path.read_bytes().decode("utf-8") if path.exists() else ""

    def calls(self) -> list[str]:
        return self.read("calls").splitlines()

    def argv(self) -> list[str]:
        return self.read("argv").split("\0")[:-1]

    def seen_env(self) -> dict[str, str]:
        return dict(item.split("=", 1) for item in self.read("env").split("\0") if "=" in item)

    @posix_only
    def test_posix_execs_python3_directly(self) -> None:
        self.uname("Linux")
        self.candidate("python3", (3, 8), code=7)  # 버전 검사를 했다면 걸러진다.
        self.candidate("python", (3, 12))
        proc = self.run_wrapper("/p/l.py", "status", env={"FORGE_LEDGER_PYTHON": "python"}, stdin="{}")
        self.assertEqual((proc.returncode, proc.stderr), (7, ""))
        self.assertEqual((self.read("chosen"), self.calls()), ("python3", []))
        self.assertEqual((self.argv(), self.read("stdin")), (["/p/l.py", "status"], "{}"))
        env = self.seen_env()
        self.assertEqual([key for key in (*SWITCHES, "FORGE_LEDGER_WRAPPED") if key in env], [])

    def test_windows_order_and_version_filter(self) -> None:
        self.uname(WINDOWS_UNAME)
        self.candidate("python3", None)
        self.candidate("py", (3, 8))
        self.candidate("python", (3, 12), code=3)
        proc = self.run_wrapper("l.py", stdin='{"a": 1}')
        self.assertEqual((proc.returncode, proc.stderr), (3, ""))
        chosen, calls = self.read("chosen"), self.calls()
        self.assertEqual(chosen, "python")
        self.assertEqual(calls[:3], ["python3", "py -3", "python"])
        # 후보가 버전 검사에서 표준 입력을 읽어도 훅 입력은 고른 Python에 그대로 간다.
        self.assertEqual(self.read("stdin"), '{"a": 1}')

    def test_windows_py_launcher_gets_dash_3(self) -> None:
        self.uname(WINDOWS_UNAME)
        self.candidate("python3", None)
        self.candidate("py", (3, 9))
        self.script("cygpath", "#!/bin/sh\nprintf '%s\\n' 'C:\\p\\x.py'\n")
        proc = self.run_wrapper("/c/p/x.py", "x")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        # 경로 변환 뒤에 -3이 붙는다.
        self.assertEqual((self.read("chosen"), self.argv()), ("py -3", ["C:\\p\\x.py", "x"]))

    def test_forge_ledger_python_first(self) -> None:
        self.uname(WINDOWS_UNAME)
        folder = self.tmp / "Program Files"
        folder.mkdir()
        custom = self.candidate("python.exe", (3, 12), folder=folder, label="custom")
        self.candidate("python3", (3, 12))
        proc = self.run_wrapper("l.py", env={"FORGE_LEDGER_PYTHON": custom.as_posix()})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual((self.read("chosen"), self.calls()), ("custom", ["custom"]))

    def test_unusable_forge_ledger_python_falls_through(self) -> None:
        self.uname(WINDOWS_UNAME)
        self.candidate("python3", (3, 12))
        proc = self.run_wrapper("l.py", env={"FORGE_LEDGER_PYTHON": (self.tmp / "none.exe").as_posix()})
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        self.assertEqual(self.read("chosen"), "python3")

    def test_none_found_exit_1_with_message(self) -> None:
        self.uname(WINDOWS_UNAME)
        for name in ("python3", "py", "python"):
            self.candidate(name, None)
        proc = self.run_wrapper("l.py")
        rc, err = proc.returncode, proc.stderr
        self.assertEqual((rc, err.strip()), (1, MESSAGE))
        self.assertEqual((proc.stdout, len(err.splitlines()), self.read("chosen")), ("", 1, ""))

    def test_windows_exports_msys_switches(self) -> None:
        self.uname(WINDOWS_UNAME)
        self.candidate("python3", (3, 12))
        saved = tuple("FORGE_LEDGER_SAVED_" + name for name in SWITCHES)
        for original in (None, "kept value", ""):
            with self.subTest(original=original):
                extra = {} if original is None else {name: original for name in SWITCHES}
                proc = self.run_wrapper("l.py", env=extra)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                env = self.seen_env()
                self.assertEqual([env.get(name) for name in SWITCHES], ["*", "1"])
                self.assertEqual(env.get("FORGE_LEDGER_WRAPPED"), "1")
                self.assertEqual([env.get(name) for name in saved], [original, original])

    def test_windows_first_argument_converted_by_cygpath(self) -> None:
        self.uname(WINDOWS_UNAME)
        self.candidate("python3", (3, 12))
        self.script("cygpath", "#!/bin/sh\n[ \"$1 $2\" = '-w /c/p/x.py' ] && printf '%s\\n' 'C:\\p\\x.py'\n")
        proc = self.run_wrapper("/c/p/x.py", "--repo", "/c/p/x.py")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.argv(), ["C:\\p\\x.py", "--repo", "/c/p/x.py"])

    # 가짜 sh 후보에는 MSYS 인자 변환이 일어나지 않아 Windows에서는 뜻이 없다. 그 위험은 아래 진짜 Python 시험이 본다.
    @posix_only
    def test_wrapper_keeps_arguments_with_spaces(self) -> None:
        args = ["/p/l.py", "work", "note", "--did", "a /b c", "C:/Program Files/x"]
        self.candidate("python3", (3, 12))
        self.script("cygpath", "#!/bin/sh\nprintf '%s\\n' \"$2\"\n")
        for system in ("Linux", WINDOWS_UNAME):
            with self.subTest(system=system):
                self.uname(system)
                proc = self.run_wrapper(*args)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                argv = self.argv()
                self.assertEqual(argv, ["/p/l.py", "work", "note", "--did", "a /b c", "C:/Program Files/x"])

    @windows_only
    def test_windows_native_python_keeps_arguments(self) -> None:
        # MSYS 인자 변환은 네이티브 python.exe를 띄울 때만 일어난다. `/p/q`처럼 `/`로 시작하는 문장이 변환 대상이다.
        script = self.tmp / "argv.py"
        script.write_bytes(
            b"import sys\nfrom pathlib import Path\n"
            b'Path(__file__).with_name("argv").write_bytes("".join(a + "\\0" for a in sys.argv[1:]).encode("utf-8"))\n'
        )
        args = ["work", "note", "--did", "a /b c", "C:/Program Files/x", "--next", "/p/q"]
        env = {"FORGE_LEDGER_PYTHON": Path(sys.executable).as_posix()}
        proc = self.run_wrapper(script.as_posix(), *args, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.argv(), args)


class WindowsHookTest(unittest.TestCase):
    @windows_only
    def test_hooks_run_through_wrapper_in_git_bash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = child_env({**home_env(Path(tmp)), "PYTHONDONTWRITEBYTECODE": "1"})
            for name in ("session_start", "pre_tool_use", "stop"):
                with self.subTest(hook=name):
                    proc = subprocess.run(
                        ["sh", WRAPPER.as_posix(), (PLUGIN / "hooks" / f"{name}.py").as_posix()],
                        input="{}",
                        text=True,
                        encoding="utf-8",
                        capture_output=True,
                        env=env,
                        cwd=tmp,
                        check=False,
                        timeout=60,
                    )
                    self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
