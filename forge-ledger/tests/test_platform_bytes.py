"""새로 쓰는 파일의 바이트는 플랫폼과 무관해야 한다(D91). 기대 바이트는 Linux에서 쓰는 값이다."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from hooks import session_start
from ledger import oscompat
from ledger.config import LedgerConfig, PlaneProject, save_config
from ledger.hubstore import REGISTRY_NAME, save_registry
from ledger.hubsync import mark_worklog_full
from ledger.migrate_apply import AppliedEntry, AppliedState
from ledger.ratelimit import SharedRateLimiter
from ledger.records import RepoLedgerStore
from ledger.worklog import Entry, LocalLog
from tests.platform_support import nt_rules, windows_only

EXPECTED_HISTORY = "# 이력\n\n날짜 | 종류 | ID | Plane 프로젝트 | 제목 | 상세@수정 시각\n".encode()
EXPECTED_CONFIG = (
    "# 비밀값과 접속 주소는 넣지 않는다\n"
    "method_version: 1              # 작성방식 규격 버전\n"
    "plane:\n"
    "  workspace: ws                # 워크스페이스 이름\n"
    "  projects:                    # 이 저장소에 붙은 Plane 프로젝트(D5)\n"
    "    - key: PRJ                 # 작업 항목 식별자 접두어(키 규칙은 P0에서)\n"
    "      title: 제목\n"
    "      default: true            # plan fix, 넘어간 기능, 저장소 전체 결정의 대상(D15·D16)\n"
    "screens:\n"
    "  tool: penpot                 # D14. figma는 자리만\n"
    '  team: ""                     # Penpot 팀 이름\n'
    "  files: []\n"
    'hub: ""                        # 허브 이름. 주소는 PMT 환경 문서와 userConfig\n'
).encode()
EXPECTED_JSONL = "".join(
    f'{{"id": "{identifier}", "at": "2026-11-26T12:00:00+09:00", "host": "pc", "source": "manual", '
    '"text": "작업", "workspace": "", "repo": "", "item": "", "session": ""}\n'
    for identifier in ("a", "b")
).encode()
EXPECTED_SENT = b'{"a": "c1"}'
EXPECTED_REGISTRY = b'{"version": 1, "paths": ["/repo"]}'
EXPECTED_WORKLOG_FULL = b'{"at": "2026-11-26T03:00:00+00:00", "source_digest": "877c59eb4d22ab10", "schema": 2}'
EXPECTED_RATE = b"[1000.0]"
EXPECTED_APPLIED = (
    b'{\n  "version": 1,\n  "entries": {\n    "k": {\n      "target": "g",\n      "applied_at": "t",\n'
    b'      "digest": "d",\n      "remote_updated_at": "u"\n    }\n  }\n}\n'
)
EXPECTED_ENV = b"export A=1\nexport B='x y'\n"


class PlatformBytesTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)

    def test_new_history_and_config_bytes(self) -> None:
        RepoLedgerStore(self.tmp).ensure_history()
        save_config(LedgerConfig(1, "ws", [PlaneProject("PRJ", "제목", True)]), self.tmp / "ledger.yml")
        history_bytes = (self.tmp / ".ledger" / "history.md").read_bytes()
        config_bytes = (self.tmp / "ledger.yml").read_bytes()
        self.assertEqual(history_bytes, EXPECTED_HISTORY)
        self.assertEqual(config_bytes, EXPECTED_CONFIG)
        self.assertNotIn(b"\r", config_bytes)

    def test_worklog_and_sent_bytes(self) -> None:
        log = LocalLog(self.tmp)
        for identifier in ("a", "b"):
            log.append(Entry(identifier, "2026-11-26T12:00:00+09:00", "pc", "manual", "작업", ""))
        log.mark_sent("a", "c1")
        jsonl_bytes = (self.tmp / "worklog" / "2026-11.jsonl").read_bytes()
        sent_bytes = (self.tmp / "worklog" / "sent.json").read_bytes()
        self.assertEqual(jsonl_bytes.count(b"\n"), 2)
        self.assertEqual(jsonl_bytes, EXPECTED_JSONL)
        self.assertEqual(sent_bytes, EXPECTED_SENT)
        self.assertNotIn(b"\r", sent_bytes)

    def test_state_files_bytes(self) -> None:
        save_registry(self.tmp, ["/repo"])
        mark_worklog_full(self.tmp, datetime(2026, 11, 26, 3, tzinfo=timezone.utc), "https://pm.example.invalid")
        SharedRateLimiter(self.tmp, "b", clock=lambda: 1000.0)._write([1000.0])
        entry = AppliedEntry(target="g", applied_at="t", digest="d", remote_updated_at="u")
        AppliedState({"k": entry}).save(self.tmp / "x.applied.json")
        states = [
            (REGISTRY_NAME, EXPECTED_REGISTRY),
            ("hub-worklog.json", EXPECTED_WORKLOG_FULL),
            ("plane-rate-b.json", EXPECTED_RATE),
            ("x.applied.json", EXPECTED_APPLIED),
        ]
        for name, expected in states:
            with self.subTest(name=name):
                data = (self.tmp / name).read_bytes()
                self.assertEqual(data, expected)
                self.assertNotIn(b"\r", data)

    def test_env_file_lines_are_lf(self) -> None:
        env_file = self.tmp / "env"
        session_start._append_exports(env_file, ["export A=1", "export B='x y'"])
        self.assertEqual(env_file.read_bytes(), EXPECTED_ENV)

    def test_oscompat_write_helpers(self) -> None:
        self.assertEqual(oscompat.NONBLOCK_FLAG, getattr(os, "O_NONBLOCK", 0))
        path = self.tmp / "t"
        oscompat.write_text_lf(path, "가\nb\r\n")
        self.assertEqual(path.read_bytes(), "가\nb\r\n".encode())
        with nt_rules():
            self.assertEqual(oscompat.text_encoding(), "utf-8")

    def test_text_encoding_keeps_posix_default(self) -> None:
        self.assertEqual(oscompat.text_encoding(), "utf-8" if oscompat.IS_NT else None)

    @windows_only
    def test_binary_flag_prevents_crlf_on_fd(self) -> None:
        for flag, expected in ((0, b"a\r\n"), (oscompat.BINARY_FLAG, b"a\n")):
            with self.subTest(flag=flag):
                path = self.tmp / f"fd-{flag}"
                fd = os.open(path, os.O_CREAT | os.O_WRONLY | flag, 0o600)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(b"a\n")
                self.assertEqual(path.read_bytes(), expected)

    @windows_only
    def test_env_file_sourced_by_bash_has_no_cr(self) -> None:
        sh = shutil.which("sh")
        assert sh is not None, "Git Bash의 sh가 PATH에 있어야 한다"
        env_file = self.tmp / "env"
        session_start._append_exports(env_file, ["export A=1", "export B='x y'"])
        script = f'. {shlex.quote(env_file.as_posix())}; printf "%s|%s|" "$A" "$B"'
        result = subprocess.run([sh, "-c", script], capture_output=True, check=True)
        self.assertEqual(result.stdout, b"1|x y|")


if __name__ == "__main__":
    unittest.main()
