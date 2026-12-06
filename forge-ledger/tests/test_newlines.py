"""작업 저장소 파일은 기존 줄바꿈을 따르고, 비교할 때는 줄바꿈 차이를 무시한다(D96). 모든 OS에서 같다."""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

from ledger.config import LedgerConfig, PlaneProject, render_config, save_config
from ledger.facts import Fact, upsert_fact
from ledger.flows import Repo
from ledger.history import HistoryEntry, append_entry, empty_history, format_entry
from ledger.migrate_apply import AppliedEntry, AppliedState, Outcome, _apply_file, _sha
from ledger.newlines import all_crlf, append_text, detect, encode, normalize, write_like_existing

_ENTRY = HistoryEntry("2026-11-23", "decision", "D-261123-7f3a", "APP", "제목", "상세")
_CONFIG = LedgerConfig(1, "ws", [PlaneProject("PRJ", "제목", True)])
_FIRST = Fact("F1", "Active", "2026-11-23", "하나", "")
_SECOND = Fact("F2", "Active", "2026-11-24", "둘", "")
_FACTS = "# 사실\n\n| ID | 상태 | 생성 | 내용 | 출처 |\n| --- | --- | --- | --- | --- |\n"
_ROW_1 = "| F1 | Active | 2026-11-23 | 하나 |  |\n"
_ROW_1_DONE = "| F1 | 폐기 | 2026-11-23 | 하나 |  |\n"
_ROW_2 = "| F2 | Active | 2026-11-24 | 둘 |  |\n"


def _crlf(text: str) -> bytes:
    return text.replace("\n", "\r\n").encode()


def _raw(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _recorded(data: bytes) -> AppliedState:
    """`file`에 `data`를 쓴 것으로 남은 적용 기록."""
    return AppliedState({"k": AppliedEntry(target="file", applied_at="t", digest=_raw(data))})


class NewlineTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name).resolve()
        self.path = self.tmp / "file"

    def apply_file(self, state: AppliedState, content: bytes) -> Outcome:
        return _apply_file(Repo(root=self.tmp, name="repo"), state, "k", "file", content, False)

    def digest(self, state: AppliedState) -> str:
        entry = state.get("k")
        assert entry is not None
        return entry.digest

    def test_detect(self) -> None:
        self.assertEqual(detect(b"a\r\nb\n"), b"\r\n")
        self.assertEqual(detect(b"a\nb\r\n"), b"\n")
        self.assertEqual(detect(b"\na\r\n"), b"\n")
        self.assertEqual(detect(b"a"), b"\n")

    def test_normalize_and_encode(self) -> None:
        self.assertEqual(normalize(b"a\r\nb\nc\r"), b"a\nb\nc\r")
        self.assertEqual(encode("a\nb\n", b"\r\n"), b"a\r\nb\r\n")
        self.assertEqual(encode("a\r\nb\n", b"\r\n"), b"a\r\nb\r\n")
        self.assertEqual(encode("a\r\nb\n", b"\n"), b"a\r\nb\n")

    def test_append_follows_first_newline_of_mixed_file(self) -> None:  # Review Focus 4
        self.path.write_bytes(b"# h\r\nx\ny")
        append_text(self.path, "z\n")
        self.assertEqual(self.path.read_bytes(), b"# h\r\nx\ny\r\nz\r\n")

    def test_new_files_are_lf(self) -> None:
        append_text(self.path, "a\n")
        self.assertEqual(self.path.read_bytes(), b"a\n")
        write_like_existing(self.tmp / "other", "b\n")
        self.assertEqual((self.tmp / "other").read_bytes(), b"b\n")

    def test_crlf_history_append_stays_crlf(self) -> None:
        line = format_entry(_ENTRY)
        for existing in (_crlf(empty_history()), _crlf(empty_history()).rstrip(b"\r\n")):
            with self.subTest(existing=existing):
                self.path.write_bytes(existing)
                append_entry(self.path, _ENTRY)
                self.assertEqual(self.path.read_bytes(), _crlf(f"{empty_history()}{line}\n"))

    def test_crlf_facts_upsert_keeps_crlf(self) -> None:
        self.path.write_bytes(_crlf(_FACTS + _ROW_1))
        self.assertEqual(upsert_fact(self.path, _SECOND), "created")
        self.assertEqual(self.path.read_bytes(), _crlf(_FACTS + _ROW_1 + _ROW_2))
        self.assertEqual(upsert_fact(self.path, Fact("F1", "폐기", "2026-11-23", "하나", "")), "updated")
        self.assertEqual(self.path.read_bytes(), _crlf(_FACTS + _ROW_1_DONE + _ROW_2))

    def test_crlf_facts_without_final_newline(self) -> None:
        self.path.write_bytes(_crlf(_FACTS + _ROW_1).rstrip(b"\r\n"))
        upsert_fact(self.path, _SECOND)
        self.assertEqual(self.path.read_bytes(), _crlf(_FACTS + _ROW_1 + _ROW_2))

    def test_crlf_facts_file_without_table(self) -> None:
        table = _FACTS.removeprefix("# 사실\n\n") + _ROW_1
        for existing in (b"# memo\r\n", b"# memo\r\nlast"):
            with self.subTest(existing=existing):
                self.path.write_bytes(existing)
                upsert_fact(self.path, _FIRST)
                gap = b"\r\n" if existing.endswith(b"\n") else b"\r\n\r\n"
                self.assertEqual(self.path.read_bytes(), existing + gap + _crlf(table))

    def test_crlf_ledger_yml_save_keeps_crlf(self) -> None:
        self.path.write_bytes(b"method_version: 1\r\n")
        save_config(_CONFIG, self.path)
        self.assertEqual(self.path.read_bytes(), _crlf(render_config(_CONFIG)))

    def test_migrate_apply_treats_crlf_copy_as_same(self) -> None:
        self.path.write_bytes(b"a\r\nb\r\n")
        state = AppliedState()
        outcome = self.apply_file(state, b"a\nb\n")
        self.assertEqual(outcome.action, "same")
        self.assertEqual(self.path.read_bytes(), b"a\r\nb\r\n")

    def test_all_crlf(self) -> None:
        self.assertTrue(all_crlf(b"a\r\nb\r\n"))
        self.assertTrue(all_crlf(b"a\r\nb"))
        for data in (b"a\r\nb\n", b"a\nb\r\n", b"a\n", b"a", b""):
            with self.subTest(data=data):
                self.assertFalse(all_crlf(data))

    def test_migrate_apply_update_of_all_crlf_file_writes_crlf(self) -> None:
        for content in (b"new\nb\n", b"new\r\nb\nc\n"):
            with self.subTest(content=content):
                self.path.write_bytes(b"a\r\nb\r\n")
                state = _recorded(b"a\r\nb\r\n")
                self.assertEqual(self.apply_file(state, content).action, "updated")
                written = normalize(content).replace(b"\n", b"\r\n")
                self.assertEqual(self.path.read_bytes(), written)
                self.assertEqual(self.digest(state), _raw(written))

    def test_migrate_apply_update_of_other_files_writes_content_as_is(self) -> None:
        content = b"new\nb\r\nc\n"
        for existing in (b"a\r\nb\n", b"a\nb\r\n", b"a\nb\n", b"a"):
            with self.subTest(existing=existing):
                self.path.write_bytes(existing)
                state = _recorded(existing)
                self.assertEqual(self.apply_file(state, content).action, "updated")
                self.assertEqual(self.path.read_bytes(), content)
                self.assertEqual(self.digest(state), _raw(content))

    def test_migrate_apply_crlf_checkout_of_lf_record_is_not_conflict(self) -> None:
        self.path.write_bytes(b"a\r\n")  # LF로 적용한 뒤 CRLF로 다시 체크아웃한 파일
        state = _recorded(b"a\n")
        self.assertEqual(self.apply_file(state, b"b\n").action, "updated")
        self.assertEqual(self.path.read_bytes(), b"b\r\n")

    def test_migrate_apply_after_converted_write_is_not_conflict(self) -> None:
        content = b"new\r\nb\nc\n"
        self.path.write_bytes(b"a\r\n")
        state = _recorded(b"a\r\n")
        self.assertEqual(self.apply_file(state, content).action, "updated")
        written = self.path.read_bytes()
        self.assertEqual(self.apply_file(state, content).action, "same")
        self.assertEqual((self.path.read_bytes(), self.digest(state)), (written, _raw(written)))
        self.assertEqual(self.apply_file(state, b"next\n").action, "updated")
        self.assertEqual(self.path.read_bytes(), b"next\r\n")

    def test_migrate_apply_edited_file_is_still_conflict(self) -> None:
        self.path.write_bytes(b"edited\r\n")
        self.assertEqual(self.apply_file(_recorded(b"a\n"), b"b\n").action, "conflict")
        self.assertEqual(self.path.read_bytes(), b"edited\r\n")

    def test_migrate_recorded_sha_ignores_newlines(self) -> None:
        self.assertEqual(_sha(b"a\r\nb\r\n"), _sha(b"a\nb\n"))

    def test_lf_files_unchanged(self) -> None:
        line = format_entry(_ENTRY)
        history = self.tmp / "history.md"
        history.write_bytes(empty_history().rstrip("\n").encode())
        append_entry(history, _ENTRY)
        self.assertEqual(history.read_bytes(), f"{empty_history()}{line}\n".encode())

        facts = self.tmp / "facts.md"
        facts.write_bytes((_FACTS + _ROW_1).encode())
        upsert_fact(facts, _SECOND)
        self.assertEqual(facts.read_bytes(), (_FACTS + _ROW_1 + _ROW_2).encode())

        config = self.tmp / "ledger.yml"
        config.write_bytes(b"method_version: 1\n")
        save_config(_CONFIG, config)
        self.assertEqual(config.read_bytes(), render_config(_CONFIG).encode())

        self.path.write_bytes(b"a\n")
        state = AppliedState({"k": AppliedEntry(target="file", applied_at="t", digest=_sha(b"a\n"))})
        self.assertEqual(self.apply_file(state, b"a\r\nb\n").action, "updated")
        self.assertEqual(self.path.read_bytes(), b"a\r\nb\n")  # LF 파일에는 받은 바이트 그대로 쓴다.


if __name__ == "__main__":
    unittest.main()
