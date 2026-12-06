from __future__ import annotations

import argparse
import io
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any, ContextManager
from unittest.mock import patch

from ledger import hubcli, hubstore, oscompat
from ledger.worklog import LocalLog
from tests.platform_support import nt_rules, posix_only, windows_only

IN_USE_TEXT = "허브 DB를 다른 프로세스(대시보드 등)가 쓰는 중. 종료 뒤 다시 실행"


class ReplaceFileTest(unittest.TestCase):
    def test_replace_retries_permission_error_on_nt(self) -> None:
        sleeps: list[float] = []
        with nt_rules(), patch("os.replace", side_effect=[PermissionError(), PermissionError(), None]):
            oscompat.replace_file("a", "b", sleep=sleeps.append)
        self.assertEqual(sleeps, [0.05, 0.1])

    def test_replace_gives_up_after_one_second(self) -> None:
        sleeps: list[float] = []
        with nt_rules(), patch("os.replace", side_effect=PermissionError("replace")):
            with self.assertRaises(PermissionError):
                oscompat.replace_file("a", "b", sleep=sleeps.append)
        self.assertAlmostEqual(sum(sleeps), 1.0)

    @posix_only
    def test_posix_no_retry(self) -> None:
        sleeps: list[float] = []
        with patch("os.replace", side_effect=PermissionError("x")) as rep:
            with self.assertRaises(PermissionError):
                oscompat.replace_file("a", "b", sleep=sleeps.append)
        self.assertEqual((rep.call_count, sleeps), (1, []))

    def test_cleanup_failure_does_not_mask_replace_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            replace_errors = [PermissionError("replace") for _ in range(6)]
            with nt_rules(), patch("time.sleep") as sleep, patch("os.replace", side_effect=replace_errors) as rep:
                with patch.object(Path, "unlink", side_effect=PermissionError("unlink")):
                    with self.assertRaises(PermissionError) as caught:
                        hubstore.save_registry(state, ["a"])
        self.assertEqual(str(caught.exception), "replace")
        self.assertEqual((rep.call_count, sleep.call_count), (6, 5))


class RecreateHubTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "state"
        self.state.mkdir(mode=0o700)
        self.db = self.state / hubstore.DB_NAME
        self.db.write_bytes(b"not sqlite")
        for suffix in ("-wal", "-shm"):
            Path(f"{self.db}{suffix}").write_bytes(b"")

    def _unlink_failing_at(self, name: str, calls: list[str]) -> ContextManager[Any]:
        real_unlink = Path.unlink

        def fake_unlink(path: Path, missing_ok: bool = False) -> None:
            if path.name.startswith(hubstore.DB_NAME):
                calls.append(path.name)
                if path.name == name:
                    raise PermissionError(name)
            real_unlink(path, missing_ok=missing_ok)

        return patch.object(Path, "unlink", autospec=True, side_effect=fake_unlink)

    def test_recreate_delete_failure_raises_in_use(self) -> None:
        calls: list[str] = []
        with nt_rules(), self._unlink_failing_at("hub.sqlite3-shm", calls):
            with self.assertRaises(hubstore.HubInUseError) as caught:
                hubstore.HubStore(self.state)
        self.assertEqual(str(caught.exception), IN_USE_TEXT)
        self.assertIsInstance(caught.exception, sqlite3.OperationalError)
        self.assertEqual(calls, ["hub.sqlite3-wal", "hub.sqlite3-shm"])
        self.assertEqual(self.db.read_bytes(), b"not sqlite")
        self.assertTrue(Path(f"{self.db}-shm").exists())

    def test_recreate_on_nt_rebuilds_when_delete_succeeds(self) -> None:
        with nt_rules():
            store = hubstore.HubStore(self.state)
        self.assertEqual(store.repos(), [])
        conn = sqlite3.connect(self.db)
        try:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], hubstore.SCHEMA_VERSION)
        finally:
            conn.close()

    @posix_only
    def test_recreate_delete_failure_unchanged_on_posix(self) -> None:
        calls: list[str] = []
        with self._unlink_failing_at("hub.sqlite3-shm", calls):
            with self.assertRaises(PermissionError) as caught:
                hubstore.HubStore(self.state)
        self.assertNotIsInstance(caught.exception, sqlite3.Error)
        self.assertEqual(str(caught.exception), "hub.sqlite3-shm")
        self.assertEqual(calls, ["hub.sqlite3", "hub.sqlite3-wal", "hub.sqlite3-shm"])


class HubInUseMessageTest(unittest.TestCase):
    def test_hub_in_use_message_shown(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with patch("ledger.hubcli._run_sync", side_effect=hubstore.HubInUseError()):
            code = hubcli.run_hub(argparse.Namespace(command="sync"), {}, out=out, err=err)
        self.assertEqual(code, 1)
        self.assertIn(IN_USE_TEXT, err.getvalue())
        self.assertNotIn("허브 명령 실패", err.getvalue())


@windows_only
class WindowsOpenFileTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "state"

    def _hold_for_a_moment(self, path: Path) -> threading.Thread:
        opened = threading.Event()

        def reader() -> None:
            with path.open("rb"):
                opened.set()
                time.sleep(0.3)

        thread = threading.Thread(target=reader)
        thread.start()
        self.assertTrue(opened.wait(5))
        return thread

    def test_save_registry_while_reader_holds_file(self) -> None:
        hubstore.save_registry(self.state, ["/work/a"])
        reader = self._hold_for_a_moment(self.state / hubstore.REGISTRY_NAME)
        hubstore.save_registry(self.state, ["/work/b"])
        reader.join()
        self.assertEqual(hubstore.load_registry(self.state), ["/work/b"])
        log = LocalLog(self.state)
        log.mark_sent("one", "c1")
        reader = self._hold_for_a_moment(self.state / "worklog" / "sent.json")
        log.mark_sent("two", "c2")
        reader.join()
        sent = json.loads((self.state / "worklog" / "sent.json").read_text(encoding="utf-8"))
        self.assertEqual(sent, {"one": "c1", "two": "c2"})

    def test_recreate_with_open_db_reports_in_use(self) -> None:
        self.state.mkdir()
        holder = sqlite3.connect(self.state / hubstore.DB_NAME)
        self.addCleanup(holder.close)
        holder.execute("PRAGMA journal_mode=WAL")
        holder.execute("CREATE TABLE old (value TEXT)")
        holder.execute("PRAGMA user_version = 99")
        holder.commit()
        with self.assertRaises(hubstore.HubInUseError):
            hubstore.HubStore(self.state)
        self.assertEqual(holder.execute("PRAGMA user_version").fetchone()[0], 99)


if __name__ == "__main__":
    unittest.main()
