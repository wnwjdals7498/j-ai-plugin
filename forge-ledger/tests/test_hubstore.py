from __future__ import annotations

import json
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from typing import Optional

from ledger.hubstore import (
    DB_NAME,
    REGISTRY_NAME,
    SCHEMA_VERSION,
    EntityRow,
    HubStore,
    load_registry,
    save_registry,
    url_digest,
)
from tests.platform_support import nt_rules, posix_only

T1 = "2026-11-25T00:00:00Z"
T2 = "2026-11-25T00:10:00Z"
_PLUGIN_ROOT = str(Path(__file__).resolve().parent.parent / "plugins" / "forge-ledger")
_CONCURRENT_ROUNDS = 10

# 모두 import를 마친 뒤 부모의 신호를 받아 한꺼번에 저장소를 만든다.
_CREATE_STORE = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from ledger.hubstore import HubStore
print("ready", flush=True)
sys.stdin.readline()
assert HubStore(Path(sys.argv[2])).repos() == []
"""

_OPEN_AND_CLOSE_DB = """
import sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
conn.execute("SELECT * FROM repo").fetchall()
conn.close()
"""


@posix_only
def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _corrupt_db(state_dir: Path) -> Path:
    state_dir.mkdir(mode=0o700, parents=True)
    path = state_dir / DB_NAME
    path.write_bytes(b"not sqlite")
    return path


def _mismatched_db(state_dir: Path) -> Path:
    state_dir.mkdir(mode=0o700, parents=True)
    path = state_dir / DB_NAME
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE repo (old TEXT)")
    conn.execute("PRAGMA user_version = 99")
    conn.commit()
    conn.close()
    return path


def _user_version(path: Path) -> int:
    conn = sqlite3.connect(path)
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def _issue(number: str, state: str = "open") -> EntityRow:
    return EntityRow(kind="issue", ext_key=number, state=state, attrs={"number": int(number), "title": "제목"})


class _StoreCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state_dir = Path(tmp.name) / "state"

    def _seed(self, store: HubStore, name: str = "repo") -> tuple[int, int]:
        source = store.source_id("forge", "http://forge.invalid")
        repo = store.upsert_repo("owner", name, f"/work/{name}", "")
        return source, repo


class LastSourceTest(_StoreCase):
    def test_last_source_id_is_role_specific_and_read_only(self) -> None:
        store = HubStore(self.state_dir)
        forge, repo = self._seed(store)
        tracker = store.source_id("tracker", "http://pm.invalid")
        empty = store.upsert_repo("owner", "empty", "/work/empty", "")
        for source in (forge, tracker):
            store.start_run(source, repo, T1)
        self.assertEqual(store.last_source_id(repo, "forge"), forge)
        self.assertEqual(store.last_source_id(repo, "tracker"), tracker)
        self.assertIsNone(store.last_source_id(empty, "tracker"))
        with closing(sqlite3.connect(store.path)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM source").fetchone()[0], 2)


class SchemaTest(_StoreCase):
    def test_recreated_or_missing_database_invalidates_full_marker(self) -> None:
        from datetime import datetime, timezone
        from ledger.hubsync import mark_worklog_full, worklog_full_due

        now = datetime(2026, 11, 25, tzinfo=timezone.utc)
        url = "http://pm.invalid"
        for mode in ("corrupt", "missing"):
            with self.subTest(mode=mode):
                store = HubStore(self.state_dir)
                mark_worklog_full(self.state_dir, now, url)
                if mode == "corrupt":
                    store.path.write_bytes(b"not sqlite")
                else:
                    store.path.unlink()
                HubStore(self.state_dir)
                self.assertTrue(worklog_full_due(self.state_dir, now, url))

    def test_creates_store_with_schema(self) -> None:
        store = HubStore(self.state_dir)
        self.assertEqual(store.path, self.state_dir / DB_NAME)
        self.assertEqual(SCHEMA_VERSION, 3)
        self.assertEqual(_user_version(store.path), SCHEMA_VERSION)

    @posix_only
    def test_creates_files_with_private_modes(self) -> None:
        store = HubStore(self.state_dir)
        self.assertEqual(_mode(self.state_dir), 0o700)
        self.assertEqual(_mode(store.path), 0o600)

    def test_old_closed_database_is_rebuilt_and_registry_kept(self) -> None:
        save_registry(self.state_dir, ["/work/a"])
        with closing(sqlite3.connect(self.state_dir / DB_NAME)) as old:
            old.execute("CREATE TABLE repo (id INTEGER PRIMARY KEY, owner TEXT, name TEXT, plane_workspace TEXT)")
            old.execute("PRAGMA user_version = 1")
            old.commit()
        store = HubStore(self.state_dir)
        self.assertEqual((store.repos(), load_registry(self.state_dir)), ([], ["/work/a"]))
        self.assertEqual(_user_version(store.path), SCHEMA_VERSION)

    @posix_only  # Windows는 다른 연결이 연 파일을 지우지 못해 HubInUseError다(test_oscompat의 Windows 시험)
    def test_old_database_is_rebuilt_and_registry_kept(self) -> None:
        save_registry(self.state_dir, ["/work/a"])
        old = sqlite3.connect(self.state_dir / DB_NAME)
        old.execute("PRAGMA journal_mode=WAL")
        old.execute("CREATE TABLE repo (id INTEGER PRIMARY KEY, owner TEXT, name TEXT, plane_workspace TEXT)")
        old.execute("PRAGMA user_version = 1")
        old.commit()
        self.assertTrue((self.state_dir / f"{DB_NAME}-wal").exists())
        store = HubStore(self.state_dir)
        self.assertEqual((store.repos(), load_registry(self.state_dir)), ([], ["/work/a"]))
        with closing(sqlite3.connect(store.path)) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
        old.close()

    def test_same_owner_name_on_two_forges_are_two_repos(self) -> None:
        store = HubStore(self.state_dir)
        a = store.upsert_repo("o", "n", "/a", "")
        b = store.upsert_repo("o", "n", "/b", "", forge="other")
        self.assertNotEqual(a, b)

    def test_reopen_keeps_data(self) -> None:
        self._seed(HubStore(self.state_dir))
        self.assertEqual([r.name for r in HubStore(self.state_dir).repos()], ["repo"])

    def test_corrupt_db_is_rebuilt(self) -> None:
        _corrupt_db(self.state_dir)
        store = HubStore(self.state_dir)
        self.assertEqual(store.repos(), [])
        self.assertEqual(_user_version(store.path), SCHEMA_VERSION)

    def test_schema_mismatch_rebuilds(self) -> None:
        path = _mismatched_db(self.state_dir)
        store = HubStore(self.state_dir)
        self.assertEqual(_user_version(path), SCHEMA_VERSION)
        self.assertEqual(store.repos(), [])

    @posix_only
    def test_rebuilt_db_is_private(self) -> None:
        for make in (_corrupt_db, _mismatched_db):
            with self.subTest(make=make.__name__):
                state_dir = self.state_dir / make.__name__
                path = make(state_dir)
                HubStore(state_dir)
                self.assertEqual(_mode(path), 0o600)

    def test_reopen_keeps_locks_of_open_connection(self) -> None:
        store = HubStore(self.state_dir)
        conn = sqlite3.connect(store.path, isolation_level=None)
        self.addCleanup(conn.close)
        conn.execute("INSERT INTO source (kind, base_url_digest) VALUES ('forge', 'x')")
        wal = Path(f"{store.path}-wal")
        self.assertTrue(wal.exists())
        HubStore(self.state_dir)
        # 잠금이 풀렸으면 다른 프로세스는 자신이 마지막 연결이라고 보고 닫을 때 -wal을 지운다.
        subprocess.run([sys.executable, "-c", _OPEN_AND_CLOSE_DB, str(store.path)], check=True, timeout=60)
        self.assertTrue(wal.exists())

    def test_concurrent_read_during_write(self) -> None:
        store = HubStore(self.state_dir)
        source, repo = self._seed(store)
        store.apply_kind(source, repo, "issue", [_issue("1")], T1)
        writer = sqlite3.connect(store.path, isolation_level=None)
        self.addCleanup(writer.close)
        writer.execute("BEGIN EXCLUSIVE")
        writer.execute("UPDATE entity SET state = 'closed'")
        self.assertEqual([e.ext_key for e in HubStore(self.state_dir).entities(repo, "issue")], ["1"])
        writer.execute("ROLLBACK")

    def test_no_raw_url_stored(self) -> None:
        store = HubStore(self.state_dir)
        first = store.source_id("forge", "http://h.example/")
        self.assertEqual(store.source_id("forge", "http://h.example"), first)
        self.assertNotEqual(store.source_id("tracker", "http://h.example"), first)
        for path in self.state_dir.iterdir():
            self.assertNotIn(b"h.example", path.read_bytes(), path.name)

    def test_url_digest(self) -> None:
        self.assertEqual(url_digest("http://h.example/"), url_digest("http://h.example"))
        self.assertRegex(url_digest("http://h.example"), r"\A[0-9a-f]{16}\Z")


class ConcurrentCreateTest(_StoreCase):
    def _create_in_four_processes(self, state_dir: Path) -> Path:
        command = [sys.executable, "-c", _CREATE_STORE, _PLUGIN_ROOT, str(state_dir)]
        pipe = subprocess.PIPE
        children = [
            subprocess.Popen(command, stdin=pipe, stdout=pipe, stderr=pipe, text=True, encoding="utf-8")
            for _ in range(4)
        ]
        try:
            for child in children:
                assert child.stdout is not None
                self.assertEqual(child.stdout.readline(), "ready\n")
            for child in children:
                assert child.stdin is not None
                child.stdin.write("go\n")
                child.stdin.flush()
            for child in children:
                _, errors = child.communicate(timeout=60)
                self.assertEqual((child.returncode, errors), (0, ""))
        finally:
            for child in children:
                child.kill()
                child.wait()
                for stream in (child.stdin, child.stdout, child.stderr):
                    if stream is not None:
                        stream.close()
        path = state_dir / DB_NAME
        self.assertEqual(_user_version(path), SCHEMA_VERSION)
        return path

    def test_four_processes_create_new_store(self) -> None:
        for index in range(_CONCURRENT_ROUNDS):
            self._create_in_four_processes(self.state_dir / str(index))

    def test_four_processes_rebuild_corrupt_db(self) -> None:
        for index in range(_CONCURRENT_ROUNDS):
            state_dir = self.state_dir / str(index)
            _corrupt_db(state_dir)
            self._create_in_four_processes(state_dir)

    @posix_only
    def test_four_processes_create_private_db(self) -> None:
        for index in range(_CONCURRENT_ROUNDS):
            created = self._create_in_four_processes(self.state_dir / "new" / str(index))
            rebuilt = self.state_dir / "corrupt" / str(index)
            _corrupt_db(rebuilt)
            self.assertEqual((_mode(created), _mode(self._create_in_four_processes(rebuilt))), (0o600, 0o600))


class EntityTest(_StoreCase):
    def setUp(self) -> None:
        super().setUp()
        self.store = HubStore(self.state_dir)
        self.source, self.repo = self._seed(self.store)

    def _apply(self, kind: str, rows: list[EntityRow], now: str = T1, repo: Optional[int] = None) -> None:
        self.store.apply_kind(self.source, self.repo if repo is None else repo, kind, rows, now)

    def _keys(self, kind: str, repo: Optional[int] = None) -> set[str]:
        return {e.ext_key for e in self.store.entities(self.repo if repo is None else repo, kind)}

    def test_apply_kind_upserts_and_closes_missing(self) -> None:
        self._apply("issue", [_issue("1"), _issue("2")])
        changed = EntityRow("issue", "2", "open", {"number": 2, "title": "새 제목"})
        self._apply("issue", [changed, _issue("3")], T2)
        self.assertEqual(self._keys("issue"), {"2", "3"})
        closed = self.store.entities(self.repo, "issue", states=("closed",))
        self.assertEqual([e.ext_key for e in closed], ["1"])
        everything = {e.ext_key: e for e in self.store.entities(self.repo, "issue", states=None)}
        self.assertEqual(set(everything), {"1", "2", "3"})
        self.assertEqual(everything["2"].attrs, {"number": 2, "title": "새 제목"})
        self.assertIsNone(everything["2"].parent_ext_key)

    def test_apply_kind_empty_rows_closes_all_of_that_kind_only(self) -> None:
        self._apply("issue", [_issue("1")])
        self._apply("pull", [EntityRow("pull", "1", "open", {})])
        self._apply("issue", [], T2)
        self.assertEqual(self._keys("issue"), set())
        self.assertEqual(self._keys("pull"), {"1"})

    def test_apply_kind_close_missing_false_keeps_rows(self) -> None:
        self.store.apply_kind(self.source, self.repo, "ci_run", [EntityRow("ci_run", "10", "open", {})], T1, False)
        self.store.apply_kind(self.source, self.repo, "ci_run", [EntityRow("ci_run", "11", "open", {})], T2, False)
        self.assertEqual(self._keys("ci_run"), {"10", "11"})

    def test_same_ext_key_in_two_repos_stays_separate(self) -> None:
        other = self.store.upsert_repo("owner", "other", "/work/other", "")
        self._apply("issue", [_issue("1")])
        self._apply("issue", [_issue("1")], repo=other)
        self._apply("issue", [], T2, repo=other)
        self.assertEqual(self._keys("issue"), {"1"})
        self.assertEqual(self._keys("issue", other), set())

    def test_close_other_sources_only_touches_same_source_kind_repo_and_kind(self) -> None:
        moved = self.store.source_id("forge", "http://moved.invalid")
        plane = self.store.source_id("tracker", "http://pm.invalid")
        other_repo = self.store.upsert_repo("owner", "other", "/work/other", "")
        self._apply("issue", [_issue("1")])
        self._apply("pull", [EntityRow("pull", "2", "open", {})])
        self._apply("issue", [_issue("1")], repo=other_repo)
        self.store.apply_kind(plane, self.repo, "issue", [_issue("9")], T1)
        self.store.apply_kind(moved, self.repo, "issue", [_issue("3")], T1)
        self.store.close_other_sources(moved, self.repo, "issue", T2)
        self.assertEqual(self._keys("issue"), {"3", "9"})
        self.assertEqual(self._keys("pull"), {"2"})
        self.assertEqual(self._keys("issue", other_repo), {"1"})

    def test_parent_link(self) -> None:
        self._apply("tracker_project", [EntityRow("tracker_project", "HUB", "open", {"key": "HUB"})])
        self._apply("cycle", [EntityRow("cycle", "c1", "open", {}, parent=("tracker_project", "HUB"))])
        self.assertEqual([e.parent_ext_key for e in self.store.entities(self.repo, "cycle")], ["HUB"])

    def test_failed_apply_changes_nothing(self) -> None:
        self._apply("cycle", [EntityRow("cycle", "c1", "open", {})])
        orphan = EntityRow("cycle", "c2", "open", {}, parent=("tracker_project", "NOPE"))
        with self.assertRaises(ValueError):
            self._apply("cycle", [EntityRow("cycle", "c3", "open", {}), orphan], T2)
        self.assertEqual(self._keys("cycle"), {"c1"})

    def test_row_of_other_kind_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self._apply("pull", [_issue("1")])
        self.assertEqual(self.store.entities(self.repo, "issue", states=None), [])


class RepoTest(_StoreCase):
    def test_change_repo_forge_preserves_tracker_and_rolls_back(self) -> None:
        store = HubStore(self.state_dir)
        forge, repo = self._seed(store)
        tracker = store.source_id("tracker", "http://pm.invalid")
        store.set_repo_meta(repo, "main", "http://forge.invalid/owner/repo")
        for source, kind in ((forge, "issue"), (tracker, "cycle")):
            store.apply_kind(source, repo, kind, [EntityRow(kind, "1", "open", {})], T1)
            store.start_run(source, repo, T1)
        with closing(sqlite3.connect(store.path)) as conn, conn:
            conn.execute("CREATE TRIGGER abort_switch BEFORE UPDATE ON repo BEGIN SELECT RAISE(ABORT, 'test'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            store.change_repo_forge(repo, "/work/repo", "gitea", "owner/sub", "repo", "gitlab")
        self.assertEqual(len(store.entities(repo, "issue")), 1)
        self.assertIsNotNone(store.last_source_id(repo, "forge"))
        with closing(sqlite3.connect(store.path)) as conn, conn:
            conn.execute("DROP TRIGGER abort_switch")
        store.change_repo_forge(repo, "/work/repo", "gitea", "owner/sub", "repo", "gitlab")
        [row] = store.repos()
        self.assertEqual(
            (row.id, row.forge, row.owner, row.default_branch, row.html_url), (repo, "gitlab", "owner/sub", "", "")
        )
        self.assertEqual(store.entities(repo, "issue"), [])
        self.assertEqual(len(store.entities(repo, "cycle")), 1)
        self.assertIsNone(store.last_source_id(repo, "forge"))
        self.assertEqual(store.last_source_id(repo, "tracker"), tracker)

    def test_upsert_repo_merges_clones_by_owner_and_name(self) -> None:
        store = HubStore(self.state_dir)
        first = store.upsert_repo("owner", "repo", "/b/repo", "")
        self.assertEqual(store.upsert_repo("owner", "repo", "/a/repo", "ws"), first)
        self.assertEqual(store.upsert_repo("owner", "repo", "/a/repo", "ws"), first)
        store.set_repo_meta(first, "main", "http://forge.invalid/owner/repo")
        [row] = store.repos()
        self.assertEqual(
            (row.id, row.owner, row.name, row.default_branch, row.html_url, row.local_paths, row.tracker_workspace),
            (first, "owner", "repo", "main", "http://forge.invalid/owner/repo", ("/a/repo", "/b/repo"), "ws"),
        )
        self.assertEqual(store.find_repo_by_path("/b/repo"), row)
        self.assertIsNone(store.find_repo_by_path("/b"))


class NtRepoPathTest(_StoreCase):
    """`nt` 규칙에서 대소문자만 다른 경로는 같은 폴더다. 저장한 문자열은 처음 것 그대로다."""

    def test_upsert_repo_keeps_one_path_per_folder(self) -> None:
        store = HubStore(self.state_dir)
        first = store.upsert_repo("o", "n", "/Work/Repo", "")
        with nt_rules():
            self.assertEqual(store.upsert_repo("o", "n", "/work/repo", ""), first)
        [repo] = store.repos()
        self.assertEqual(repo.local_paths, ("/Work/Repo",))

    @posix_only
    def test_upsert_repo_keeps_both_paths_on_posix(self) -> None:
        store = HubStore(self.state_dir)
        store.upsert_repo("o", "n", "/Work/Repo", "")
        store.upsert_repo("o", "n", "/work/repo", "")
        [repo] = store.repos()
        self.assertEqual(repo.local_paths, ("/Work/Repo", "/work/repo"))

    def test_change_repo_forge_accepts_other_case(self) -> None:
        store = HubStore(self.state_dir)
        repo_id = store.upsert_repo("o", "n", "/Work/Repo", "")
        with nt_rules():
            store.change_repo_forge(repo_id, "/work/repo", "gitea", "o", "n", "gitlab")
        [repo] = store.repos()
        self.assertEqual((repo.forge, repo.local_paths), ("gitlab", ("/Work/Repo",)))


class RunTest(_StoreCase):
    def setUp(self) -> None:
        super().setUp()
        self.store = HubStore(self.state_dir)
        self.source, self.repo = self._seed(self.store)

    def _run(self, result: str, error_kind: str = "") -> None:
        run_id = self.store.start_run(self.source, self.repo, T1)
        self.store.finish_run(run_id, result, 3, error_kind, T2)

    def test_last_good_run_skips_failed(self) -> None:
        self._run("ok")
        self._run("failed", "network")
        last = self.store.last_run(self.repo, "forge")
        good = self.store.last_good_run(self.repo, "forge")
        assert last is not None and good is not None
        self.assertEqual((last.result, last.error_kind, last.api_calls), ("failed", "network", 3))
        self.assertEqual((good.result, good.started_at, good.finished_at), ("ok", T1, T2))
        self.assertEqual((good.source_kind, good.repo_id), ("forge", self.repo))

    def test_partial_counts_as_good_and_source_kinds_are_separate(self) -> None:
        self._run("ok")
        self._run("partial")
        self._run("skipped")
        good = self.store.last_good_run(self.repo, "forge")
        assert good is not None
        self.assertEqual(good.result, "partial")
        self.assertIsNone(self.store.last_run(self.repo, "tracker"))
        self.assertIsNone(self.store.last_good_run(self.repo, "tracker"))

    def test_unfinished_run(self) -> None:
        self.store.start_run(self.source, self.repo, T1)
        last = self.store.last_run(self.repo, "forge")
        assert last is not None
        self.assertEqual((last.finished_at, last.result, last.api_calls, last.error_kind), (None, "", 0, ""))
        self.assertIsNone(self.store.last_good_run(self.repo, "forge"))


class RegistryTest(_StoreCase):
    def test_registry_roundtrip(self) -> None:
        self.assertEqual(load_registry(self.state_dir), [])
        save_registry(self.state_dir, ["/b", "/a", "/b"])
        path = self.state_dir / REGISTRY_NAME
        self.assertEqual(load_registry(self.state_dir), ["/a", "/b"])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"version": 1, "paths": ["/a", "/b"]})
        save_registry(self.state_dir, ["/c"])
        self.assertEqual(load_registry(self.state_dir), ["/c"])
        self.assertEqual([p.name for p in self.state_dir.iterdir()], [REGISTRY_NAME])

    @posix_only
    def test_registry_files_are_private(self) -> None:
        save_registry(self.state_dir, ["/a"])
        path = self.state_dir / REGISTRY_NAME
        self.assertEqual(_mode(path), 0o600)
        self.assertEqual(_mode(self.state_dir), 0o700)
        save_registry(self.state_dir, ["/c"])
        self.assertEqual(_mode(path), 0o600)

    def test_broken_registry_reads_as_empty(self) -> None:
        self.state_dir.mkdir(mode=0o700)
        for content in (b"{", b"\xff", b"[]", b'{"version": 2, "paths": ["/a"]}', b'{"version": 1, "paths": [1]}'):
            (self.state_dir / REGISTRY_NAME).write_bytes(content)
            self.assertEqual(load_registry(self.state_dir), [], content)


if __name__ == "__main__":
    unittest.main()
