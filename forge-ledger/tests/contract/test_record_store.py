from dataclasses import replace
from datetime import date
from pathlib import Path
import tempfile
import unittest

from ledger.history import HistoryEntry
from ledger.profiles import Instructions
from ledger.records import AgentMemoryStore, RepoLedgerStore, make_record_store
from ledger.settings import resolve_settings
from ledger.flows import SecretFound
from tests.platform_support import home_env


def snapshot(root: Path) -> dict[str, tuple[str, bytes]]:
    return {
        str(p.relative_to(root)): ("file", p.read_bytes()) if p.is_file() else ("dir", b"") for p in root.rglob("*")
    }


class RecordStoreTest(unittest.TestCase):
    def test_history_and_search(self) -> None:
        instructions = Instructions(("저장 {kind} {repo} {other}",), "찾기 {repo}")
        with tempfile.TemporaryDirectory() as tmp:
            disk = RepoLedgerStore(Path(tmp))
            memory = AgentMemoryStore("{kind}", instructions, search_line="보관한 찾기")
            for number in range(1, 5):
                entry = HistoryEntry("2026-12-02", "decision", f"D{number}", "P", "결정", "")
                self.assertEqual(disk.add_history(entry), "")
                notice = memory.add_history(entry)
                self.assertIn("저장 이력 {kind} {other}", notice)
            self.assertEqual(disk.recent_decisions(3), ["- D4 결정", "- D3 결정", "- D2 결정"])
            self.assertIsNone(memory.recent_facts(3))
            self.assertEqual(memory.search_hint(), "보관한 찾기")
            self.assertEqual(AgentMemoryStore("{kind}", instructions).search_hint(), "찾기 {kind}")

    def test_memory_history_rejects_invalid_fields_without_original(self) -> None:
        memory = AgentMemoryStore("sample", Instructions(("기록",), "찾기"))
        entry = HistoryEntry("2026-12-02", "decision", "D1", "P", "제목", "상세")
        for field, value in (("title", "제목|원문"), ("title", "제목\n원문"), ("kind", "wrong-kind")):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError) as caught:
                memory.add_history(replace(entry, **{field: value}))
            self.assertNotIn(value, str(caught.exception))
            self.assertIn(field, str(caught.exception))
            self.assertTrue(caught.exception.__suppress_context__)

    def test_file_history_rejects_exposures_in_all_fields(self) -> None:
        entry = HistoryEntry("2026-12-02", "decision", "D1", "P", "제목", "상세")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = RepoLedgerStore(root)
            for field in ("date", "kind", "ref_id", "projects", "title", "detail"):
                with self.subTest(field=field):
                    before = snapshot(root)
                    with self.assertRaises(SecretFound):
                        store.add_history(replace(entry, **{field: "/home/" + "someone"}))
                    self.assertEqual(snapshot(root), before)
            with self.assertRaisesRegex(ValueError, "제목[|]원문"):
                store.add_history(replace(entry, title="제목|원문"))
            self.assertEqual(snapshot(root), {})

    def test_make_record_store(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = resolve_settings(root, home_env(Path(tmp)), exact_root=True)
            self.assertIsInstance(make_record_store(settings), RepoLedgerStore)
            memory_settings = replace(
                settings,
                storage="agent-memory",
                instructions=Instructions(("기록",), "찾기 {repo}"),
                search_line="보관한 검색 안내",
            )
            store = make_record_store(memory_settings)
            self.assertIsInstance(store, AgentMemoryStore)
            self.assertEqual(store.search_hint(), "보관한 검색 안내")

    def test_same_records_in_two_stores(self) -> None:
        instructions = Instructions(("기록 {kind} {repo}",), "찾기 {repo}")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            disk = RepoLedgerStore(root / "disk")
            memory_repo = root / "memory"
            memory_repo.mkdir()
            memory = AgentMemoryStore("sample", instructions)
            before = snapshot(memory_repo)
            self.assertEqual(disk.add_fact("사실", "근거", date(2026, 12, 2)), "F1")
            self.assertEqual(memory.recent_decisions(3), None)
            lines = memory.add_fact("인계 시험", "점검 근거", date(2026, 12, 2)).splitlines()
            start = lines.index("----- 기록할 내용 시작 -----")
            end = lines.index("----- 기록할 내용 끝 -----", start + 1)
            self.assertEqual(
                lines[start + 1 : end], ["종류: 사실", "저장소: sample", "내용: 인계 시험", "근거: 점검 근거"]
            )
            self.assertEqual(snapshot(memory_repo), before)
            for field in ("text", "ref", "repo"):
                for value in ("a\nb", "----- 기록할 내용 시작 -----", "----- 기록할 내용 끝 -----"):
                    with self.subTest(field=field, value=value), self.assertRaises(ValueError) as caught:
                        AgentMemoryStore(value if field == "repo" else "sample", instructions).add_fact(
                            value if field == "text" else "사실", value if field == "ref" else "근거", date.today()
                        )
                    self.assertNotIn(value, str(caught.exception))
                    self.assertEqual(snapshot(memory_repo), before)
            self.assertIn("{kind}", AgentMemoryStore("{kind}", instructions).add_fact("사실", "", date.today()))
            for store in (disk, memory):
                for operation in (
                    lambda: store.add_fact("/home/" + "someone", "", date.today()),
                    lambda: store.add_history(
                        HistoryEntry("2026-12-02", "decision", "D1", "P", "/home/" + "someone", "")
                    ),
                ):
                    old = snapshot(root)
                    with self.assertRaises(SecretFound):
                        operation()
                    self.assertEqual(snapshot(root), old)
