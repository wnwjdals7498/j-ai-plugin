"""허브 DB v3(`link`·`blocks`·`work_doc`)·커밋 전수 수집·`ledger trace`·호출 예산 시험(가짜 서버·가짜 어댑터만 쓴다)."""

from __future__ import annotations

import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import patch

from ledger.adapters import CycleInfo, DocDetail, DocSummary, ProjectInfo
from ledger.config import PlaneProject
from ledger.errors import ServiceError
from ledger.gitea import GiteaClient, GiteaSettings
from ledger.hubcli import run_hub
from ledger.hubstore import SCHEMA_VERSION, HubStore, LinkRow
from ledger.hubsync import RepoRef, SyncOptions, commit_trailers, sync_repo
from ledger.hubview import doc_change_warnings, parallel_ready, render_session, repo_summary, trace
from ledger.plane import PlaneUnavailable
from tests.hub_fakes import FakeGiteaServer
from tests.platform_support import home_env

TOKEN = "tok" + "e" * 30
STATE_IDS = {"s-todo": "unstarted", "s-doing": "started", "s-done": "completed", "s-cancel": "cancelled"}
LABELS = {"l-paused": "paused", "l-blocked": "blocked"}
DOC_A = "aB3kX9mP2q"
DOC_B = "zZ9yY8xX7w"
SHA256_A = "a" * 64


def _now() -> datetime:
    return datetime(2026, 12, 12, 1, 2, 3, tzinfo=timezone.utc)


def _sha(number: int) -> str:
    return f"{number:040x}"


def _gitea_commit(number: int, trailers: str = "") -> dict[str, Any]:
    message = f"feat: 커밋 {number}" + (f"\n\n본문\n\n{trailers}" if trailers else "")
    return {
        "sha": _sha(number),
        "html_url": f"https://forge.example.invalid/o/n/commit/{_sha(number)}",
        "commit": {"message": message, "author": {"name": "작성자", "date": "2026-11-20T09:00:00+09:00"}},
        "parents": [{"sha": _sha(number - 1)}] if number > 1 else [],
    }


class FakePlane:
    """프로젝트 하나(`HUB`)의 작업 항목·관계·댓글을 돌려주고 호출을 센다."""

    def __init__(self) -> None:
        self.calls = 0
        self.names: list[str] = []
        self.errors: dict[str, Exception] = {}
        self.items: list[dict[str, Any]] = []
        self.relations: dict[str, list[str]] = {}
        self.comments: dict[str, list[dict[str, Any]]] = {}

    def add_item(
        self,
        number: int,
        state: str = "s-todo",
        *,
        title: str = "",
        labels: tuple[str, ...] = (),
        body: str = "",
        parent: str = "",
        priority: str = "none",
    ) -> dict[str, Any]:
        item = {
            "id": f"id-{number}",
            "sequence_id": number,
            "name": title or f"작업 {number}",
            "state": state,
            "labels": list(labels),
            "description_html": body,
            "parent": parent or None,
            "priority": priority,
            "updated_at": f"2026-12-01T00:00:{number % 60:02d}Z",
        }
        self.items.append(item)
        return item

    def touch(self, number: int) -> None:
        for item in self.items:
            if item["sequence_id"] == number:
                item["updated_at"] = "2026-12-10T00:00:00Z"

    def _call(self, name: str) -> None:
        self.calls += 1
        self.names.append(name)
        if name in self.errors:
            raise self.errors[name]

    def whoami(self) -> str:
        return "tester"

    def list_project_infos(self) -> list[ProjectInfo]:
        self._call("list_project_infos")
        return [ProjectInfo("p1", "HUB", "허브")]

    def current_cycle(self, project_id: str) -> Optional[CycleInfo]:
        self._call("current_cycle")
        return None

    def list_items(self, project_id: str) -> list[dict[str, Any]]:
        self._call("list_items")
        return [dict(item) for item in self.items]

    def list_states(self, project_id: str) -> list[dict[str, Any]]:
        self._call("list_states")
        return [{"id": key, "group": group} for key, group in STATE_IDS.items()]

    def list_labels(self, project_id: str) -> list[dict[str, Any]]:
        self._call("list_labels")
        return [{"id": key, "name": name} for key, name in LABELS.items()]

    def list_relations(self, project_id: str, item_id: str) -> dict[str, Any]:
        self._call("list_relations")
        return {"blocked_by": list(self.relations.get(item_id, []))}

    def list_comments(self, project_id: str, item_id: str) -> list[dict[str, Any]]:
        self._call("list_comments")
        return list(self.comments.get(item_id, []))


class FakeOutline:
    def __init__(self) -> None:
        self.calls = 0
        self.errors: dict[str, Exception] = {}
        self.docs: dict[str, DocDetail] = {}

    def set_doc(self, doc_id: str, revision: int, text: str, title: str = "문서") -> None:
        self.docs[doc_id] = DocDetail(doc_id, f"uuid-{doc_id}", title, revision, "2026-12-01T00:00:00Z", text)

    def _call(self, name: str) -> None:
        self.calls += 1
        if name in self.errors:
            raise self.errors[name]

    def find_collection(self, name_or_id: str) -> tuple[str, str]:
        self._call("find_collection")
        return "col-1", name_or_id

    def list_documents(self, collection_id: str) -> list[DocSummary]:
        self._call("list_documents")
        return [DocSummary(d.doc_id, d.uuid, d.title, d.revision, d.updated_at) for d in self.docs.values()]

    def get_document(self, doc_id: str) -> DocDetail:
        self._call("get_document")
        return self.docs[doc_id]


def _pin(doc_id: str, revision: int, sha12: str, stamp: str = "2026-12-02T00:00:00Z") -> dict[str, Any]:
    return {
        "id": f"c-{doc_id}-{revision}",
        "actor": "u",
        "created_at": stamp,
        "comment_html": f"<p>[문서] {doc_id}@{revision} id=uuid-{doc_id} sha256={sha12}</p>",
    }


class _HubCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.state_dir = self.tmp / "state"
        self.store = HubStore(self.state_dir)
        self.gitea = FakeGiteaServer()
        self.addCleanup(self.gitea.close)
        self.forge = GiteaClient(
            GiteaSettings(base_url=self.gitea.base_url, token=TOKEN), sleep=lambda _: None, notify=lambda _: None
        )
        self.plane = FakePlane()
        self.outline = FakeOutline()
        self.events: list[dict[str, Any]] = []

    def ref(self) -> RepoRef:
        root = self.tmp / "work"
        root.mkdir(exist_ok=True)
        projects = (PlaneProject("HUB", "허브", True),)
        return RepoRef(str(root), "o", "n", "ws", ("HUB",), projects=projects)

    def sync(
        self, options: Optional[SyncOptions] = None, *, docs: bool = False, store: Optional[HubStore] = None
    ) -> dict[str, Any]:
        options = options or SyncOptions(collect_doc_pins=docs, docs_collection="문서" if docs else "")
        outcomes = sync_repo(
            store or self.store,
            self.ref(),
            self.forge,
            self.gitea.base_url,
            self.plane,  # type: ignore[arg-type]
            "http://pm.invalid",
            _now,
            self.events.append,
            {},
            options=options,
            docs=self.outline if options.docs_collection else None,  # type: ignore[arg-type]
            docs_url="http://docs.invalid",
        )
        return {outcome.source: outcome for outcome in outcomes}

    def repo_id(self, store: Optional[HubStore] = None) -> int:
        [repo] = (store or self.store).repos()
        return repo.id

    def snapshot(self, store: Optional[HubStore] = None) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
        """시각을 뺀 엔터티·관계 집합. DB를 새로 만들어도 같아야 한다."""
        db = (store or self.store).path
        with closing(sqlite3.connect(db)) as conn:
            entities = conn.execute(
                "SELECT s.kind, e.kind, e.ext_key, e.state, e.attrs FROM entity e JOIN source s ON s.id = e.source_id "
                "ORDER BY s.kind, e.kind, e.ext_key"
            ).fetchall()
            links = conn.execute(
                "SELECT kind, from_kind, from_key, to_kind, to_key, source, extra FROM link ORDER BY 1, 2, 3, 4, 5, 6"
            ).fetchall()
        return entities, links


class TrailerParseTest(unittest.TestCase):
    def test_reads_last_paragraph_only(self) -> None:
        text = f"feat: 제목\n\n본문 Work: X-1\n\nWork: HUB-12\nDoc: {DOC_A}@5\nCo-Authored-By: x\n"
        self.assertEqual(commit_trailers(text), (["HUB-12"], [f"{DOC_A}@5"]))

    def test_subject_only_and_invalid_values(self) -> None:
        self.assertEqual(commit_trailers("Work: HUB-1"), ([], []))
        self.assertEqual(commit_trailers("제목\n\nWork: bad\nDoc: short@1\nWork: HUB-3\nWork: HUB-3"), (["HUB-3"], []))
        self.assertEqual(commit_trailers("제목\r\n\r\nWork: HUB-4\r\n"), (["HUB-4"], []))


class SchemaPromotionTest(unittest.TestCase):
    def test_version_two_database_is_recreated_with_link_table(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "hub.sqlite3").unlink(missing_ok=True)
            with closing(sqlite3.connect(state / "hub.sqlite3")) as old:
                old.execute("CREATE TABLE entity (id INTEGER PRIMARY KEY, marker TEXT)")
                old.execute("INSERT INTO entity (marker) VALUES ('v2')")
                old.execute("PRAGMA user_version = 2")
                old.commit()
            (state / "hub-worklog.json").write_text("{}", encoding="utf-8")
            store = HubStore(state)
            with closing(sqlite3.connect(store.path)) as conn:
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
                self.assertIn("link", tables)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM entity").fetchone()[0], 0)
                columns = {row[1] for row in conn.execute("PRAGMA table_info(sync_run)")}
                self.assertTrue({"truncated", "cursor"} <= columns)
            self.assertFalse((state / "hub-worklog.json").exists())  # 일지 전수 수집 기록도 함께 비운다


class CommitRestoreTest(_HubCase):
    def _fill(self, count: int) -> None:
        self.gitea.commits = [
            _gitea_commit(number, f"Work: HUB-{number % 7 + 1}\nDoc: {DOC_A}@{number % 3 + 1}" if number % 2 else "")
            for number in range(count, 0, -1)
        ]

    def test_over_200_commits_rebuild_gives_same_entities_and_links(self) -> None:
        self._fill(260)
        self.plane.add_item(1, "s-done")
        self.plane.add_item(2)
        self.plane.relations["id-2"] = ["id-1"]
        self.assertEqual(self.sync()["gitea"].result, "ok")
        entities, links = self.snapshot()
        self.assertEqual(sum(1 for row in entities if row[1] == "commit"), 260)
        self.assertEqual(sum(1 for row in links if row[5] == "commit_trailer"), 130 * 2)
        run = self.store.last_good_run(self.repo_id(), "forge")
        assert run is not None
        self.assertEqual((run.truncated, run.cursor), (False, _sha(260)))

        # 평시 증분: 새 커밋 두 건만 더 읽는다
        self.gitea.commits.insert(0, _gitea_commit(262, "Work: HUB-2"))
        self.gitea.commits.insert(0, _gitea_commit(263))
        self.sync()
        incremental = self.snapshot()

        # DB를 지우고 처음부터 다시 모아도 같다
        fresh_store = HubStore(self.tmp / "fresh")
        self.sync(store=fresh_store)
        self.assertEqual(self.snapshot(fresh_store), incremental)
        self.assertEqual(sum(1 for row in incremental[0] if row[1] == "commit"), 262)

    def test_incremental_sync_stops_at_last_sha(self) -> None:
        self._fill(120)
        self.sync()
        before = len(self.gitea.requests)
        self.sync()
        commit_paths = [path for _, path, _ in self.gitea.requests[before:] if "/commits" in path]
        self.assertEqual(len(commit_paths), 1)  # 첫 쪽에서 직전 커밋을 만나 멈춘다

    def test_commit_limit_marks_truncated_and_warns(self) -> None:
        self._fill(30)
        with patch("ledger.hubsync.DEFAULT_MAX_COMMIT_PAGES", 1):
            self.assertEqual(self.sync()["gitea"].result, "ok")
        self.gitea.commits = [_gitea_commit(n) for n in range(130, 0, -1)]
        # 쪽 상한은 어댑터에 넘어간다. 한 쪽(50건)만 읽도록 작은 상한을 직접 준다
        with patch("ledger.hubsync.DEFAULT_MAX_COMMIT_PAGES", 1):
            self.sync(SyncOptions(full_commits=True))
        run = self.store.last_good_run(self.repo_id(), "forge")
        assert run is not None
        self.assertTrue(run.truncated)
        self.assertEqual(run.cursor, _sha(130))
        # 평시 증분은 잘림 표시를 이어받는다(오래된 쪽은 여전히 못 읽음)
        self.sync()
        again = self.store.last_good_run(self.repo_id(), "forge")
        assert again is not None
        self.assertTrue(again.truncated)
        summary = repo_summary(self.store, self.store.repos()[0], _now())
        self.assertTrue(any("--full-commits" in line for line in summary["warnings"]))
        self.assertIn("경고: 불완전 동기화", render_session(summary, _now()))

    def test_links_since_commit_stops_walk_without_truncation(self) -> None:
        self._fill(260)
        outcome = self.sync(SyncOptions(links_since_commit=_sha(100)))["gitea"]
        self.assertEqual(outcome.result, "ok")
        entities, _ = self.snapshot()
        self.assertEqual(sum(1 for row in entities if row[1] == "commit"), 160)
        run = self.store.last_good_run(self.repo_id(), "forge")
        assert run is not None
        self.assertFalse(run.truncated)

    def test_commit_failure_keeps_previous_cursor(self) -> None:
        self._fill(5)
        self.sync()
        self.gitea.commits.insert(0, _gitea_commit(6, "Work: HUB-1"))
        self.gitea.status_queue = [200] * 4 + [500] * 4  # 저장소·이슈·PR·실행은 성공, 커밋 쪽은 재시도까지 실패
        outcome = self.sync()["gitea"]
        self.assertEqual(outcome.result, "partial")
        run = self.store.last_good_run(self.repo_id(), "forge")
        assert run is not None
        self.assertEqual(run.cursor, _sha(5))  # 지점이 앞서가지 않았다
        self.sync()  # 다음 대조에서 다시 읽는다
        self.assertEqual(self.store.last_good_run(self.repo_id(), "forge").cursor, _sha(6))  # type: ignore[union-attr]
        keys = {link.to_key for link in self.store.links(self.repo_id(), kind="implements", to_kind="work_item")}
        self.assertIn("HUB-1", keys)

    def test_empty_repository_has_no_cursor(self) -> None:
        self.assertEqual(self.sync()["gitea"].result, "ok")
        run = self.store.last_good_run(self.repo_id(), "forge")
        assert run is not None
        self.assertEqual((run.truncated, run.cursor), (False, ""))


class BlocksTest(_HubCase):
    def test_body_blocker_and_relation_make_blocks_links(self) -> None:
        self.plane.add_item(1, "s-done")
        self.plane.add_item(2, "s-doing")
        self.plane.add_item(3, body="<p>차단: HUB-1, HUB-2</p>")
        self.plane.add_item(4)
        self.plane.relations["id-4"] = ["id-2"]
        self.sync()
        links = {(link.from_key, link.to_key, link.source) for link in self.store.links(self.repo_id(), kind="blocks")}
        self.assertEqual(
            links,
            {
                ("HUB-1", "HUB-3", "plane_body_blocker"),
                ("HUB-2", "HUB-3", "plane_body_blocker"),
                ("HUB-2", "HUB-4", "plane_relation"),
            },
        )

    def test_parallel_ready_uses_blocks_paused_children_and_priority(self) -> None:
        self.plane.add_item(1, "s-done")  # 끝난 선행
        self.plane.add_item(2, "s-doing")  # 진행 중 선행
        self.plane.add_item(3, body="<p>차단: HUB-1</p>", priority="low")  # 선행이 끝남 → 시작 가능
        self.plane.add_item(4, body="<p>차단: HUB-2</p>")  # 선행 진행 중 → 막힘
        self.plane.add_item(5, labels=("l-paused",))  # 보류
        self.plane.add_item(6)  # 하위 항목이 있는 상위 작업
        self.plane.add_item(7, parent="id-6", priority="urgent")
        self.plane.add_item(8, labels=("l-blocked",))  # 선행 정보 없이 막아 둔 것
        self.plane.add_item(9, body="<p>차단: OTHER-1</p>")  # 허브에 없는 선행은 끝나지 않은 것
        self.plane.add_item(10, "s-cancel")
        self.plane.add_item(11, body="<p>차단: HUB-10</p>")  # 취소된 선행은 끝난 것
        self.sync()
        ready = parallel_ready(self.store, self.repo_id())
        self.assertEqual([row["code"] for row in ready], ["HUB-7", "HUB-3", "HUB-11"])
        text = render_session(repo_summary(self.store, self.store.repos()[0], _now()), _now())
        self.assertIn("병렬 시작 가능 3건: HUB-7 작업 7, HUB-3 작업 3, HUB-11 작업 11", text)

    def test_relation_overrides_when_item_changes(self) -> None:
        self.plane.add_item(1)
        self.plane.add_item(2)
        self.plane.relations["id-2"] = ["id-1"]
        self.sync()
        self.assertEqual([row["code"] for row in parallel_ready(self.store, self.repo_id())], ["HUB-1"])
        self.plane.relations["id-2"] = []
        self.plane.touch(2)
        self.sync()
        self.assertEqual([row["code"] for row in parallel_ready(self.store, self.repo_id())], ["HUB-1", "HUB-2"])
        self.assertEqual(self.store.links(self.repo_id(), kind="blocks"), [])


class PlaneBudgetTest(_HubCase):
    def test_steady_state_calls_stay_within_baseline(self) -> None:
        self.plane.add_item(1, "s-done")
        self.plane.add_item(2, body="<p>차단: HUB-1</p>", labels=("l-paused",))
        self.plane.relations["id-2"] = ["id-1"]
        first = self.sync()
        self.assertEqual(first["plane"].result, "ok")
        self.assertGreater(first["plane"].api_calls, 3)  # 처음에는 상태·라벨 표와 항목별 관계를 읽는다
        steady = self.sync()
        self.assertLessEqual(steady["gitea"].api_calls, 5)
        self.assertLessEqual(steady["plane"].api_calls, 3)
        self.assertEqual(self.plane.names[-3:], ["list_project_infos", "current_cycle", "list_items"])

    def test_unknown_state_and_label_ids_do_not_reread_tables_every_sync(self) -> None:
        self.plane.add_item(1, "s-ghost", labels=("l-ghost",))
        self.sync()
        self.assertEqual(self.plane.names.count("list_states"), 1)
        self.assertEqual(self.plane.names.count("list_labels"), 1)
        [view] = self.store.entities(self.repo_id(), "work_item")
        self.assertEqual((view.attrs["state"], view.attrs["labels"]), ("", []))  # 모르는 상태는 빈 값
        steady = self.sync()
        self.assertEqual(steady["plane"].api_calls, 3)
        self.assertEqual(self.plane.names.count("list_states"), 1)

    def test_restore_shares_one_budget_between_relations_and_comments_and_resumes(self) -> None:
        for number in range(1, 41):
            self.plane.add_item(number)
        self.plane.relations["id-2"] = ["id-1"]
        self.plane.comments["id-3"] = [_pin(DOC_A, 5, "a" * 12)]
        self.outline.set_doc(DOC_A, 5, "본문")
        first = self.sync(docs=True)["plane"]
        self.assertLessEqual(first.api_calls, 3 + 30)  # 프로젝트·cycle·항목 + 상세 예산 30(상태·라벨 표 포함)
        run = self.store.last_good_run(self.repo_id(), "tracker")
        assert run is not None
        self.assertTrue(run.truncated)
        self.assertTrue(run.cursor.startswith("HUB-"))
        detail_calls = [name for name in self.plane.names if name in ("list_relations", "list_comments")]
        self.assertLessEqual(len(detail_calls), 28)
        done_first = sum(1 for view in self.store.entities(self.repo_id(), "work_item") if view.attrs["detail_at"])
        self.assertLess(done_first, 40)
        # 다음 동기화가 이어받는다. 항목이 바뀌지 않아도 못 읽은 항목만 읽는다
        self.plane.names.clear()
        second = self.sync(docs=True)["plane"]
        self.assertLessEqual(second.api_calls, 3 + 30)
        done_second = sum(1 for view in self.store.entities(self.repo_id(), "work_item") if view.attrs["detail_at"])
        self.assertGreater(done_second, done_first)
        for _ in range(3):
            self.sync(docs=True)
        run = self.store.last_good_run(self.repo_id(), "tracker")
        assert run is not None
        self.assertFalse(run.truncated)
        self.assertEqual(run.cursor, "")
        self.assertTrue(all(v.attrs["detail_at"] for v in self.store.entities(self.repo_id(), "work_item")))
        self.assertIn(
            ("HUB-1", "HUB-2"),
            {(link.from_key, link.to_key) for link in self.store.links(self.repo_id(), kind="blocks")},
        )

    def test_only_changed_items_are_read_again(self) -> None:
        for number in range(1, 6):
            self.plane.add_item(number)
        self.sync(docs=True)
        self.plane.names.clear()
        self.plane.touch(4)
        self.sync(docs=True)
        self.assertEqual(
            [n for n in self.plane.names if n in ("list_relations", "list_comments")],
            ["list_relations", "list_comments"],
        )

    def test_items_without_updated_at_are_read_once(self) -> None:
        item = self.plane.add_item(1)
        item["updated_at"] = ""
        self.plane.relations["id-1"] = []
        self.sync()
        self.assertEqual(self.plane.names.count("list_relations"), 1)
        self.sync()
        self.assertEqual(self.plane.names.count("list_relations"), 1)  # 다시 읽지 않는다

    def test_plane_docs_without_outline_skip_comments(self) -> None:
        self.plane.add_item(1)
        self.sync()
        self.assertNotIn("list_comments", self.plane.names)
        self.assertEqual(self.plane.names.count("list_relations"), 1)

    def test_relation_failure_is_partial_and_retried(self) -> None:
        self.plane.add_item(1)
        self.plane.add_item(2)
        self.plane.errors["list_relations"] = PlaneUnavailable("연결 실패")
        outcome = self.sync()["plane"]
        self.assertEqual((outcome.result, outcome.error_kind), ("partial", "unavailable"))
        self.assertEqual(self.plane.names.count("list_relations"), 1)  # 한 번 실패하면 이번 대조에서는 다시 안 부른다
        self.assertEqual([v.attrs["detail_at"] for v in self.store.entities(self.repo_id(), "work_item")], ["", ""])
        del self.plane.errors["list_relations"]
        self.plane.relations["id-2"] = ["id-1"]
        self.assertEqual(self.sync()["plane"].result, "ok")
        self.assertEqual(len(self.store.links(self.repo_id(), kind="blocks")), 1)

    def test_item_list_failure_keeps_projects_and_reports_partial(self) -> None:
        self.plane.errors["list_items"] = ServiceError("목록 실패")
        outcome = self.sync()["plane"]
        self.assertEqual(outcome.result, "partial")
        self.assertEqual([v.ext_key for v in self.store.entities(self.repo_id(), "tracker_project")], ["HUB"])


class DocsAndPinsTest(_HubCase):
    def test_outline_docs_pins_and_d8_warning(self) -> None:
        self.outline.set_doc(DOC_A, 6, "바뀐 본문", "설계 문서")
        self.plane.add_item(1)
        self.plane.add_item(2, "s-done")
        # 작업 1은 @5로 고정(본문 해시 앞 12자가 다름) → 변경 경고. 작업 2는 끝났으므로 경고 없음
        self.plane.comments["id-1"] = [_pin(DOC_A, 4, "b" * 12, "2026-12-01T00:00:00Z"), _pin(DOC_A, 5, "b" * 12)]
        self.plane.comments["id-2"] = [_pin(DOC_A, 5, "b" * 12)]
        outcomes = self.sync(docs=True)
        self.assertEqual(outcomes["outline"].result, "ok")
        repo = self.repo_id()
        [doc] = self.store.entities(repo, "doc")
        self.assertEqual((doc.ext_key, doc.attrs["revision"], doc.attrs["title"]), (DOC_A, 6, "설계 문서"))
        self.assertEqual(len(doc.attrs["sha256"]), 64)
        self.assertEqual([v.ext_key for v in self.store.entities(repo, "docs_collection")], ["col-1"])
        pins = {(link.from_key, link.to_key, link.extra) for link in self.store.links(repo, kind="work_doc")}
        self.assertEqual(
            pins, {("HUB-1", f"{DOC_A}@5", "sha256=" + "b" * 12), ("HUB-2", f"{DOC_A}@5", "sha256=" + "b" * 12)}
        )
        self.assertEqual(
            doc_change_warnings(self.store, repo), [f"고정 문서 변경됨: HUB-1 {DOC_A}@5 → 최신 @6 (설계 문서)"]
        )

    def test_same_body_with_new_revision_is_not_a_change(self) -> None:
        from ledger.outline import text_sha256

        text = "본문"
        self.outline.set_doc(DOC_A, 7, text)
        self.plane.add_item(1)
        self.plane.comments["id-1"] = [_pin(DOC_A, 5, text_sha256(text)[:12])]
        self.sync(docs=True)
        self.assertEqual(doc_change_warnings(self.store, self.repo_id()), [])

    def test_docs_calls_stay_small_and_only_changed_docs_are_read(self) -> None:
        self.outline.set_doc(DOC_A, 1, "가")
        self.outline.set_doc(DOC_B, 1, "나")
        self.sync(docs=True)
        self.outline.calls = 0
        self.sync(docs=True)
        self.assertLessEqual(self.outline.calls, 3)
        self.assertEqual(self.outline.calls, 2)  # 컬렉션·목록. 본문은 다시 읽지 않는다
        self.outline.set_doc(DOC_B, 2, "다")
        self.outline.calls = 0
        self.sync(docs=True)
        self.assertEqual(self.outline.calls, 3)
        by_key = {v.ext_key: v.attrs for v in self.store.entities(self.repo_id(), "doc")}
        self.assertEqual(by_key[DOC_B]["revision"], 2)

    def test_doc_detail_budget_truncates_and_resumes(self) -> None:
        for number in range(5):
            self.outline.set_doc(f"doc{number}XXXXXXX", 1, f"본문 {number}")
        options = SyncOptions(docs_collection="문서", collect_doc_pins=True, detail_budget=3)
        self.sync(options)
        run = self.store.last_good_run(self.repo_id(), "docs")
        assert run is not None
        self.assertTrue(run.truncated)
        self.assertEqual(sum(1 for v in self.store.entities(self.repo_id(), "doc") if v.attrs["sha256"]), 3)
        self.sync(options)
        run = self.store.last_good_run(self.repo_id(), "docs")
        assert run is not None
        self.assertFalse(run.truncated)
        self.assertTrue(all(v.attrs["sha256"] for v in self.store.entities(self.repo_id(), "doc")))

    def test_docs_failure_does_not_stop_other_sources(self) -> None:
        self.outline.errors["list_documents"] = ServiceError("목록 실패")
        outcomes = self.sync(docs=True)
        self.assertEqual((outcomes["gitea"].result, outcomes["plane"].result), ("ok", "ok"))
        self.assertEqual(outcomes["outline"].result, "failed")

    def test_no_docs_source_without_outline_collection(self) -> None:
        self.assertNotIn("outline", self.sync())
        self.assertIsNone(self.store.last_run(self.repo_id(), "docs"))


class TraceTest(_HubCase):
    def setUp(self) -> None:
        super().setUp()
        self.outline.set_doc(DOC_A, 5, "본문", "설계 문서")
        self.plane.add_item(1, "s-done", title="선행 작업")
        self.plane.add_item(2, title="구현 작업")
        self.plane.add_item(3, title="후행 작업", body="<p>차단: HUB-2</p>")
        self.plane.comments["id-2"] = [_pin(DOC_A, 5, "c" * 12)]
        self.plane.relations["id-2"] = ["id-1"]
        self.gitea.commits = [
            _gitea_commit(2, f"Work: HUB-2\nDoc: {DOC_A}@5"),
            _gitea_commit(1, "Work: HUB-1"),
        ]
        self.sync(docs=True)
        self.repo = self.store.repos()[0]

    def test_trace_by_work_doc_and_commit(self) -> None:
        [work] = trace(self.store, self.repo, "HUB-2")
        self.assertEqual((work["kind"], work["title"], work["state"]), ("work_item", "구현 작업", "unstarted"))
        self.assertEqual([r["code"] for r in work["blocked_by"]], ["HUB-1"])
        self.assertEqual([r["code"] for r in work["blocks"]], ["HUB-3"])
        self.assertEqual({r["source"] for r in work["docs"]}, {"pinned"})  # 같은 문서판은 한 번만 보인다
        self.assertEqual([r["sha"] for r in work["commits"]], [_sha(2)])
        self.assertEqual(work["docs"][0]["title"], "설계 문서")

        [doc] = trace(self.store, self.repo, DOC_A)
        self.assertEqual((doc["kind"], doc["title"], doc["revision"]), ("doc", "설계 문서", 5))
        self.assertEqual([r["code"] for r in doc["pinned_by"]], ["HUB-2"])
        self.assertEqual([r["sha"] for r in doc["commits"]], [_sha(2)])
        self.assertEqual([r["code"] for r in doc["works"]], ["HUB-2"])

        self.assertEqual(len(trace(self.store, self.repo, _sha(2)[:39])), 2)  # 접두어가 둘에 맞으면 둘 다 보인다
        [commit] = trace(self.store, self.repo, _sha(2))
        self.assertEqual((commit["kind"], commit["title"]), ("commit", "feat: 커밋 2"))
        self.assertEqual([r["code"] for r in commit["works"]], ["HUB-2"])
        self.assertEqual([r["ref"] for r in commit["docs"]], [f"{DOC_A}@5"])
        self.assertEqual(trace(self.store, self.repo, "HUB-99"), [])

    def test_trace_command_reads_database_only(self) -> None:
        env = {**home_env(self.tmp), "FORGE_LEDGER_STATE_DIR": str(self.state_dir)}
        out, err = io.StringIO(), io.StringIO()
        args = SimpleNamespace(command="trace", target="HUB-2", repo=None, as_json=False)
        with patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("네트워크 호출")):
            with patch("http.client.HTTPConnection.connect", side_effect=AssertionError("네트워크 호출")):
                before = len(self.gitea.requests)
                with redirect_stdout(out), redirect_stderr(err):
                    code = run_hub(args, env, out=out, err=err)
        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual(len(self.gitea.requests), before)  # 서버에 요청이 가지 않았다
        text = out.getvalue()
        self.assertIn("작업 HUB-2 구현 작업", text)
        self.assertIn("선행 작업:", text)
        self.assertIn("HUB-1 선행 작업 [completed]", text)
        self.assertIn(f"{DOC_A}@5 설계 문서 (고정)", text)
        self.assertIn("feat: 커밋 2", text)

        args = SimpleNamespace(command="trace", target=DOC_A, repo=None, as_json=True)
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(run_hub(args, env, out=out, err=err), 0)
        [row] = json.loads(out.getvalue())
        self.assertEqual((row["repo"], row["kind"], row["key"]), ("o/n", "doc", DOC_A))

    def test_next_titles_come_from_the_hub_database(self) -> None:
        from ledger.hubcli import hub_doc_titles

        env = {**home_env(self.tmp), "FORGE_LEDGER_STATE_DIR": str(self.state_dir)}
        self.assertEqual(hub_doc_titles(self.tmp / "work", env), {DOC_A: "설계 문서"})
        self.assertEqual(hub_doc_titles(self.tmp / "unknown", env), {})
        self.assertEqual(
            hub_doc_titles(self.tmp / "work", {**env, "FORGE_LEDGER_STATE_DIR": str(self.tmp / "none")}), {}
        )

    def test_trace_command_missing_target_exits_one(self) -> None:
        env = {**home_env(self.tmp), "FORGE_LEDGER_STATE_DIR": str(self.state_dir)}
        out, err = io.StringIO(), io.StringIO()
        args = SimpleNamespace(command="trace", target="HUB-99", repo=None, as_json=False)
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(run_hub(args, env, out=out, err=err), 1)
        self.assertIn("연결된 항목 없음", err.getvalue())


class LinkStoreTest(unittest.TestCase):
    def test_replace_scope_and_prune(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = HubStore(Path(tmp))
            repo = store.upsert_repo("o", "n", str(Path(tmp) / "w"), "")
            keep = LinkRow("blocks", "work_item", "A-1", "work_item", "A-2", "plane_relation")
            other = LinkRow("blocks", "work_item", "A-1", "work_item", "A-3", "plane_body_blocker")
            store.replace_links(repo, "plane_relation", [keep])
            store.replace_links(repo, "plane_body_blocker", [other])
            store.replace_links(repo, "plane_relation", [], column="to_key", keys=["A-2"])
            self.assertEqual(store.links(repo), [other])  # 다른 원본은 건드리지 않는다
            store.replace_links(repo, "plane_relation", [keep])
            store.prune_links(repo, "plane_relation", "to_key", {"A-9"})
            self.assertEqual(store.links(repo), [other])
            store.add_links(repo, [other, keep])  # 있는 것은 그대로
            self.assertEqual(len(store.links(repo)), 2)
            with self.assertRaises(ValueError):
                store.replace_links(repo, "x", [], column="kind", keys=["a"])


if __name__ == "__main__":
    unittest.main()
