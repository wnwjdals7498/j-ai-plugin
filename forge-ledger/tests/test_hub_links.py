"""허브 DB v3(`link`·`blocks`·`work_doc`)·커밋 전수 수집·`ledger trace`·호출 예산 시험(가짜 서버·가짜 어댑터만 쓴다)."""

from __future__ import annotations

import io
import json
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import patch

from ledger.adapters import CycleInfo, DocDetail, DocSummary, ProjectInfo
from ledger.config import LedgerConfig, PlaneProject, save_config
from ledger.errors import ServiceError
from ledger.gitea import GiteaClient, GiteaSettings
from ledger.hubcli import run_hub
from ledger.hubstore import SCHEMA_VERSION, EntityRow, HubStore, LinkRow
from ledger.hubsync import RepoRef, SyncOptions, _record_missing_path, commit_trailers, sync_paths, sync_repo
from ledger.hubview import doc_change_warnings, parallel_ready, render_session, repo_summary, trace
from ledger.plane import PlaneUnavailable
from tests.hub_fakes import FakeGiteaServer
from tests.platform_support import home_env, state_env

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
        self.ops_items: list[dict[str, Any]] = []  # 두 번째 프로젝트(`OPS`)의 항목. 비어 있으면 프로젝트는 하나다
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
        project: str = "HUB",
    ) -> dict[str, Any]:
        item = {
            "id": f"id-{number}" if project == "HUB" else f"ops-id-{number}",
            "sequence_id": number,
            "name": title or f"작업 {number}",
            "state": state,
            "labels": list(labels),
            "description_html": body,
            "parent": parent or None,
            "priority": priority,
            "updated_at": f"2026-12-01T00:00:{number % 60:02d}Z",
        }
        (self.items if project == "HUB" else self.ops_items).append(item)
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
        infos = [ProjectInfo("p1", "HUB", "허브")]
        return infos + [ProjectInfo("p2", "OPS", "운영")] if self.ops_items else infos

    def current_cycle(self, project_id: str) -> Optional[CycleInfo]:
        self._call("current_cycle")
        return None

    def list_items(self, project_id: str) -> list[dict[str, Any]]:
        self._call("list_items")
        return [dict(item) for item in (self.ops_items if project_id == "p2" else self.items)]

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
        keys = ("HUB", "OPS") if self.plane.ops_items else ("HUB",)
        projects = tuple(PlaneProject(key, key, index == 0) for index, key in enumerate(keys))
        return RepoRef(str(root), "o", "n", "ws", keys, projects=projects)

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

    # 같은 입력을 `git interpret-trailers`로 해석하는 2단계 규칙(`trailers.parse_commit_trailers`)과 비교한다.
    CASES = {
        "plain": f"feat: 제목\n\nWork: HUB-12\nDoc: {DOC_A}@5\n",
        "prose in last paragraph": "docs: 규칙 설명\n\n아래처럼 적는다:\nWork: HUB-12\n일반 본문 줄\n",
        "folded value": "feat: x\n\nWork:\n  HUB-12\n",
        "space before colon": "feat: x\n\nWork : HUB-12\n",
        "folded after other trailer": f"feat: x\n\nSigned-off-by: a\nDoc:\n {DOC_A}@5\nWork: HUB-3\n",
        "known trailer rescues prose": "feat: x\n\n설명 줄 하나\n설명 줄 둘\nSigned-off-by: a\nWork: HUB-4\n",
        "mostly prose": "feat: x\n\nSigned-off-by: a\n설명 줄 하나\n설명 줄 둘\n설명 줄 셋\nWork: HUB-4\n",
        "no blank line": "feat: x\nWork: HUB-5\n",
        "title only trailer": "Work: HUB-5\n",
        "trailer in middle paragraph": "feat: x\n\nWork: HUB-6\n\n끝 문단\n",
        "cherry picked": "fix: x\n\nWork: HUB-7\n(cherry picked from commit 0123456789abcdef)\n",
        "crlf": "feat: x\r\n\r\nWork: HUB-8\r\n",
        "duplicates and invalid": "feat: x\n\nWork: HUB-9\nWork: HUB-9\nWork: bad\nDoc: short@1\n",
        "lowercase key": "feat: x\n\nwork: HUB-10\n",
        "trailing blanks": "feat: x\n\nWork: HUB-11\n\n\n",
        "tab continuation": f"feat: x\n\nDoc:\t\n\t{DOC_B}@2\n",
        "bad separator name": "feat: x\n\nWork items: HUB-12\n",
        # `#` 주석 줄은 git 기본 동작(commentChar)처럼 건너뛴다
        "comment line before trailer": "feat: x\n\n# comment\nWork: HUB-1\n",
        "comment line between trailers": f"feat: x\n\nWork: HUB-2\n# 주석\nDoc: {DOC_A}@5\n",
        "comment line in title": "# 주석\nfeat: x\n\nWork: HUB-3\n",
        "comment only paragraph": "feat: x\n\n# 주석 하나\n# 주석 둘\n",
        "comment line as blank separator": "feat: x\n# 주석\nWork: HUB-4\n",
        # git의 공백은 ASCII 공백·탭뿐이다(NBSP·전각 공백·VT·FF는 공백이 아니다)
        "nbsp-only line is not blank": "feat: x\n\u00a0\nWork: HUB-5\n",
        "ideographic space line is not blank": "feat: x\n\u3000\nWork: HUB-6\n",
        "vt line is not blank": "feat: x\n\x0b\nWork: HUB-7\n",
        "ff line is not blank": "feat: x\n\x0c\nWork: HUB-8\n",
        "nbsp value": "feat: x\n\nWork:\u00a0HUB-9\n",
        "nbsp before colon": "feat: x\n\nWork\u00a0: HUB-10\n",
        "nbsp continuation": f"feat: x\n\nDoc:\n\u00a0{DOC_A}@5\n",
        "space-only blank line": "feat: x\n \t \nWork: HUB-11\n",
    }

    def test_same_result_as_git_interpret_trailers(self) -> None:
        from ledger.trailers import parse_commit_trailers

        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "init", "-q"], cwd=tmp, check=True, capture_output=True)
            for name, message in self.CASES.items():
                with self.subTest(case=name):
                    git = parse_commit_trailers(message, cwd=Path(tmp))
                    self.assertEqual(commit_trailers(message), (list(git.works), list(git.docs)))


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
        done_first = sum(1 for view in self.store.entities(self.repo_id(), "work_item") if view.attrs["relations_at"])
        self.assertLess(done_first, 40)
        # 다음 동기화가 이어받는다. 항목이 바뀌지 않아도 못 읽은 항목만 읽는다
        self.plane.names.clear()
        second = self.sync(docs=True)["plane"]
        self.assertLessEqual(second.api_calls, 3 + 30)
        done_second = sum(1 for view in self.store.entities(self.repo_id(), "work_item") if view.attrs["relations_at"])
        self.assertGreater(done_second, done_first)
        for _ in range(3):
            self.sync(docs=True)
        run = self.store.last_good_run(self.repo_id(), "tracker")
        assert run is not None
        self.assertFalse(run.truncated)
        self.assertEqual(run.cursor, "")
        self.assertTrue(all(v.attrs["relations_at"] for v in self.store.entities(self.repo_id(), "work_item")))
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
        self.assertEqual([v.attrs["relations_at"] for v in self.store.entities(self.repo_id(), "work_item")], ["", ""])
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


class ReviewFixesTest(_HubCase):
    """4단계 검토 결함 수정. 증분 결과가 DB를 지우고 다시 모은 결과와 같아야 하는 시나리오를 확인한다."""

    def assert_same_as_fresh(self, options: SyncOptions, *, docs: bool = False) -> None:
        fresh = HubStore(self.tmp / f"fresh-{len(list(self.tmp.glob('fresh-*')))}")
        self.sync(options, store=fresh, docs=docs)
        self.assertEqual(self.snapshot(), self.snapshot(fresh))

    def _outline_options(self, **kwargs: Any) -> SyncOptions:
        return SyncOptions(collect_doc_pins=True, docs_collection="문서", **kwargs)

    # 1. 관계 읽기 실패 뒤 남은 항목의 관계 링크가 지워지고 완료 표지가 붙던 문제
    def test_relation_failure_keeps_links_and_retries_with_outline_docs(self) -> None:
        self.outline.set_doc(DOC_A, 1, "본문")
        for number in (1, 2, 3):
            self.plane.add_item(number)
        self.plane.relations["id-2"] = ["id-1"]
        self.plane.relations["id-3"] = ["id-1"]
        options = self._outline_options()
        self.sync(options)
        self.assertEqual(len(self.store.links(self.repo_id(), kind="blocks")), 2)
        for number in (2, 3):  # 두 항목이 바뀌었는데 관계 API가 죽는다
            self.plane.touch(number)
        self.plane.errors["list_relations"] = PlaneUnavailable("연결 실패")
        outcome = self.sync(options)["plane"]
        self.assertEqual((outcome.result, outcome.error_kind), ("partial", "unavailable"))
        self.assertEqual(len(self.store.links(self.repo_id(), kind="blocks")), 2)  # 기존 관계는 그대로
        by_code = {v.ext_key: v.attrs for v in self.store.entities(self.repo_id(), "work_item")}
        self.assertEqual(by_code["HUB-2"]["relations_at"], "2026-12-01T00:00:02Z")  # 새 판의 관계는 읽지 못했다
        self.assertEqual(by_code["HUB-2"]["pins_at"], "2026-12-10T00:00:00Z")  # 댓글은 따로 읽었다
        del self.plane.errors["list_relations"]
        self.sync(options)
        self.assert_same_as_fresh(options)

    def test_relation_failure_on_first_sync_then_recover_equals_fresh(self) -> None:
        for number in (1, 2, 3):
            self.plane.add_item(number)
        self.plane.relations["id-2"] = ["id-1"]
        self.plane.relations["id-3"] = ["id-1"]
        options = self._outline_options()
        self.outline.set_doc(DOC_A, 1, "본문")
        self.plane.errors["list_relations"] = PlaneUnavailable("연결 실패")
        self.sync(options)
        self.assertEqual(self.store.links(self.repo_id(), kind="blocks"), [])
        self.assertEqual(
            [r["code"] for r in parallel_ready(self.store, self.repo_id())], []
        )  # 선행 미확인은 시작 가능이 아니다
        del self.plane.errors["list_relations"]
        self.assertEqual(self.sync(options)["plane"].result, "ok")
        self.assertEqual(len(self.store.links(self.repo_id(), kind="blocks")), 2)
        self.assert_same_as_fresh(options)

    # 2. docs: plane → outline 전환 뒤 기존 작업의 [문서] 댓글이 영구 미수집이던 문제
    def test_switching_to_outline_reads_pins_of_existing_items(self) -> None:
        self.outline.set_doc(DOC_A, 6, "바뀐 본문", "설계 문서")
        self.plane.add_item(1)
        self.plane.comments["id-1"] = [_pin(DOC_A, 5, "b" * 12)]
        self.sync()  # docs: plane
        self.assertEqual(self.store.links(self.repo_id(), kind="work_doc"), [])
        options = self._outline_options()
        self.sync(options)  # 항목은 바뀌지 않았지만 댓글은 아직 읽은 적이 없다
        self.assertEqual(len(self.store.links(self.repo_id(), kind="work_doc")), 1)
        self.assertEqual(len(doc_change_warnings(self.store, self.repo_id())), 1)
        self.assert_same_as_fresh(options)

    def test_switching_back_to_plane_clears_pins_and_docs(self) -> None:
        self.outline.set_doc(DOC_A, 6, "본문")
        self.plane.add_item(1)
        self.plane.comments["id-1"] = [_pin(DOC_A, 5, "b" * 12)]
        self.sync(self._outline_options())
        self.sync()  # docs: plane으로 되돌림
        self.assertEqual(self.store.links(self.repo_id(), kind="work_doc"), [])
        self.assertEqual(self.store.entities(self.repo_id(), "doc"), [])
        self.assertEqual(doc_change_warnings(self.store, self.repo_id()), [])

    # 4. tracker가 잘린 채 다음 대조의 목록 조회가 실패해도 경고가 남는다
    def test_tracker_truncation_survives_item_list_failure(self) -> None:
        for number in range(1, 41):
            self.plane.add_item(number)
        self.sync(SyncOptions(detail_budget=5))
        before = self.store.last_good_run(self.repo_id(), "tracker")
        assert before is not None and before.truncated
        self.plane.errors["list_items"] = ServiceError("목록 실패")
        self.assertEqual(self.sync(SyncOptions(detail_budget=5))["plane"].result, "partial")
        after = self.store.last_good_run(self.repo_id(), "tracker")
        assert after is not None
        self.assertEqual((after.truncated, after.cursor), (True, before.cursor))
        summary = repo_summary(self.store, self.store.repos()[0], _now())
        self.assertTrue(any("작업 상세" in line for line in summary["warnings"]))

    # 5. ledger.yml이 없어지면 작업 항목·표·tracker 관계도 닫는다 / 포지 전환 시 트레일러 관계도 지운다
    def test_removing_ledger_closes_work_items_and_tracker_links(self) -> None:
        self.outline.set_doc(DOC_A, 1, "본문")
        self.plane.add_item(1)
        self.plane.add_item(2, body="<p>차단: HUB-1</p>")
        self.plane.add_item(3)
        self.plane.relations["id-3"] = ["id-1"]
        self.plane.comments["id-1"] = [_pin(DOC_A, 1, "b" * 12)]
        self.sync(self._outline_options())
        repo = self.repo_id()
        self.assertTrue(self.store.links(repo, kind="blocks"))
        no_ledger = RepoRef(self.ref().path, "o", "n", "", ())
        sync_repo(
            self.store, no_ledger, self.forge, self.gitea.base_url, None, "http://pm.invalid", _now, lambda _: None, {}
        )
        for kind in ("work_item", "tracker_meta", "tracker_project"):
            self.assertEqual(self.store.entities(repo, kind), [], kind)
        self.assertEqual(self.store.links(repo, kind="blocks"), [])
        self.assertEqual(self.store.links(repo, kind="work_doc"), [])
        self.assertEqual(parallel_ready(self.store, repo), [])

    def test_changing_forge_drops_commit_trailer_links(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = HubStore(Path(tmp))
            path = str(Path(tmp) / "w")
            repo = store.upsert_repo("o", "n", path, "")
            store.add_links(repo, [LinkRow("implements", "commit", "a" * 40, "work_item", "HUB-1", "commit_trailer")])
            store.replace_links(
                repo,
                "plane_relation",
                [LinkRow("blocks", "work_item", "HUB-1", "work_item", "HUB-2", "plane_relation")],
            )
            store.change_repo_forge(repo, path, "gitea", "g/n", "n", "gitlab")
            self.assertEqual([link.source for link in store.links(repo)], ["plane_relation"])

    # 6. 전수 복원은 상태·라벨 표도 다시 읽는다
    def test_full_commits_rereads_state_and_label_tables(self) -> None:
        self.plane.add_item(1, labels=("l-blocked",))
        self.plane.add_item(2)
        self.sync()
        LABELS["l-blocked"] = "paused"  # 라벨 이름이 바뀌었다
        self.addCleanup(LABELS.__setitem__, "l-blocked", "blocked")
        self.sync()
        stale = {v.ext_key: v.attrs["labels"] for v in self.store.entities(self.repo_id(), "work_item")}
        self.assertEqual(stale["HUB-1"], ["blocked"])  # 평시 대조는 표를 다시 읽지 않는다(호출 수 기준선)
        self.assertEqual(self.sync()["plane"].api_calls, 3)
        full = SyncOptions(full_commits=True)
        self.sync(full)
        now = {v.ext_key: v.attrs["labels"] for v in self.store.entities(self.repo_id(), "work_item")}
        self.assertEqual(now["HUB-1"], ["paused"])
        self.assertEqual([r["code"] for r in parallel_ready(self.store, self.repo_id())], ["HUB-2"])
        self.assert_same_as_fresh(SyncOptions())

    # 7. trace: 본문+관계 중복 선후 관계는 한 번만, 등록되지 않은 --repo는 다른 저장소를 대신 보이지 않는다
    def test_trace_shows_duplicate_blocks_once_and_rejects_unregistered_repo(self) -> None:
        self.plane.add_item(1)
        self.plane.add_item(2, body="<p>차단: HUB-1</p>")
        self.plane.relations["id-2"] = ["id-1"]
        self.sync()
        repo = self.store.repos()[0]
        self.assertEqual(len(self.store.links(repo.id, kind="blocks")), 2)  # 원본이 둘이다
        [two] = trace(self.store, repo, "HUB-2")
        [one] = trace(self.store, repo, "HUB-1")
        self.assertEqual([r["code"] for r in two["blocked_by"]], ["HUB-1"])
        self.assertEqual([r["code"] for r in one["blocks"]], ["HUB-2"])
        self.assertEqual(render_session({**repo_summary(self.store, repo, _now())}, _now()).count("HUB-"), 1)
        other = self.tmp / "other"
        other.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=other, check=True, capture_output=True)
        env = {**home_env(self.tmp), "FORGE_LEDGER_STATE_DIR": str(self.state_dir)}
        out, err = io.StringIO(), io.StringIO()
        args = SimpleNamespace(command="trace", target="HUB-2", repo=str(other), as_json=False)
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(run_hub(args, env, out=out, err=err), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("등록되지 않은", err.getvalue())

    # 8. 관계를 아직 읽지 못한 항목은 병렬 시작 가능으로 추천하지 않는다
    def test_unread_relations_are_not_ready(self) -> None:
        for number in range(1, 7):
            self.plane.add_item(number)
        self.plane.relations["id-6"] = ["id-1"]
        self.sync(SyncOptions(detail_budget=4))  # 표 1회 + 항목 3건만 읽는다
        read = {v.ext_key for v in self.store.entities(self.repo_id(), "work_item") if v.attrs["relations_at"]}
        self.assertEqual(read, {"HUB-1", "HUB-2", "HUB-3"})
        self.assertEqual([r["code"] for r in parallel_ready(self.store, self.repo_id())], ["HUB-1", "HUB-2", "HUB-3"])
        self.sync(SyncOptions(detail_budget=4))
        self.sync(SyncOptions(detail_budget=4))
        self.assertEqual(
            [r["code"] for r in parallel_ready(self.store, self.repo_id())],
            ["HUB-1", "HUB-2", "HUB-3", "HUB-4", "HUB-5"],
        )

    # 9. 문서 한 건의 본문 읽기 실패가 나머지 저장을 막지 않는다
    def test_one_document_failure_keeps_the_others(self) -> None:
        self.outline.set_doc(DOC_A, 1, "가", "문서 가")
        self.outline.set_doc(DOC_B, 1, "나", "문서 나")
        original = self.outline.get_document

        def flaky(doc_id: str) -> DocDetail:
            if doc_id == DOC_A:
                raise ServiceError("읽기 실패")
            return original(doc_id)

        options = self._outline_options()
        with patch.object(self.outline, "get_document", flaky):
            outcome = self.sync(options)["outline"]
        self.assertEqual((outcome.result, outcome.error_kind), ("partial", "error"))
        by_key = {v.ext_key: v.attrs for v in self.store.entities(self.repo_id(), "doc")}
        self.assertEqual((by_key[DOC_A]["sha256"], len(by_key[DOC_B]["sha256"])), ("", 64))
        run = self.store.last_good_run(self.repo_id(), "docs")
        assert run is not None
        self.assertEqual((run.truncated, run.cursor), (True, DOC_A))
        self.assertEqual([v.ext_key for v in self.store.entities(self.repo_id(), "docs_collection")], ["col-1"])
        self.assertEqual(self.sync(options)["outline"].result, "ok")
        self.assert_same_as_fresh(options)

    def test_document_detail_wins_over_list_summary(self) -> None:
        """목록 뒤 본문을 읽는 사이 문서가 바뀌면 해시와 같은 판의 revision·제목을 저장한다."""
        self.outline.set_doc(DOC_A, 1, "처음", "옛 제목")
        original = self.outline.get_document

        def newer(doc_id: str) -> DocDetail:
            self.outline.set_doc(DOC_A, 2, "나중", "새 제목")
            return self.outline.docs[doc_id]

        with patch.object(self.outline, "get_document", newer):
            self.sync(self._outline_options())
        self.assertIsNotNone(original)
        [doc] = self.store.entities(self.repo_id(), "doc")
        self.assertEqual((doc.attrs["revision"], doc.attrs["title"]), (2, "새 제목"))

    # 10. 같은 http 주소라도 평문 허용 목록이 다르면 문서 클라이언트를 공유하지 않는다
    def test_docs_cache_key_includes_plaintext_hosts(self) -> None:
        from ledger.hubcli import _docs_cache_key
        from ledger.profiles import Connection

        env = {"FORGE_LEDGER_OUTLINE_URL": "http://wiki.invalid", "FORGE_LEDGER_OUTLINE_TOKEN": "t" * 20}
        allowed = SimpleNamespace(docs_conn=Connection("outline", allow_plaintext_hosts=("wiki.invalid",)))
        denied = SimpleNamespace(docs_conn=Connection("outline"))
        self.assertNotEqual(_docs_cache_key(allowed, env), _docs_cache_key(denied, env))  # type: ignore[arg-type]
        self.assertEqual(_docs_cache_key(allowed, env), _docs_cache_key(allowed, env))  # type: ignore[arg-type]

    # 11. 다른 프로젝트의 선행도 본문 `차단:`으로 풀린다
    def test_body_blocker_resolves_across_projects(self) -> None:
        self.plane.add_item(1)
        self.plane.add_item(1, project="OPS")
        self.plane.add_item(2, body="<p>차단: OPS-1</p>")
        self.sync()
        [link] = self.store.links(self.repo_id(), kind="blocks")
        self.assertEqual((link.from_key, link.to_key, link.extra), ("OPS-1", "HUB-2", ""))
        self.assertNotIn("HUB-2", [r["code"] for r in parallel_ready(self.store, self.repo_id())])

    # 12. 닫힌 옛 소스의 문서보다 열린 문서를 쓰고, 폴더가 없어지면 문서 소스도 건너뜀으로 기록한다
    def test_trace_doc_prefers_open_row_and_missing_path_records_docs(self) -> None:
        self.outline.set_doc(DOC_A, 3, "본문", "새 제목")
        self.ref()  # 작업 폴더를 만든다
        repo_id = self.store.upsert_repo("o", "n", str(self.tmp / "work"), "ws")
        old = self.store.source_id("docs", "http://old.invalid")  # 주소가 바뀌기 전 소스가 먼저 만든 행
        self.store.apply_kind(
            old,
            repo_id,
            "doc",
            [EntityRow("doc", DOC_A, "open", {"title": "옛 제목", "revision": 1})],
            "2026-12-01T00:00:00Z",
        )
        self.sync(self._outline_options())  # 현재 소스를 모으면 옛 소스의 행은 닫힌다
        repo = self.store.repos()[0]
        states = [(row.state, row.attrs["title"]) for row in self.store.entities(repo.id, "doc", None)]
        self.assertEqual(states, [("closed", "옛 제목"), ("open", "새 제목")])  # 닫힌 행이 먼저 나온다
        [doc] = trace(self.store, repo, DOC_A)
        self.assertEqual(doc["title"], "새 제목")
        shutil.rmtree(self.tmp / "work")
        outcomes = _record_missing_path(self.store, str(self.tmp / "work"), _now, lambda _: None, {})
        self.assertEqual(sorted(o.source for o in outcomes), ["gitea", "outline", "plane"])
        self.assertTrue(all((o.result, o.error_kind) == ("skipped", "path_missing") for o in outcomes))


class MultiCloneDocsTest(_HubCase):
    """같은 저장소의 복제본마다 `docs` 설정이 다를 때, `docs: outline`이 아닌 복제본의 대조가 문서 결과를 지우지 않는다."""

    def setUp(self) -> None:
        super().setUp()
        self.outline.set_doc(DOC_A, 6, "바뀐 본문", "설계 문서")
        self.plane.add_item(1)
        self.plane.comments["id-1"] = [_pin(DOC_A, 5, "b" * 12)]
        self.clone_a = self._clone("a", docs="outline")

    def _clone(self, name: str, *, docs: Optional[str]) -> Path:
        root = self.tmp / name
        root.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
        subprocess.run(
            ["git", "remote", "add", "origin", "git@host:o/n.git"], cwd=root, check=True, capture_output=True
        )
        if docs is not None:
            config = LedgerConfig(
                method_version=1,
                workspace="ws",
                projects=[PlaneProject("HUB", "허브", True)],
                docs=docs,
                outline_collection="문서" if docs == "outline" else "",
            )
            save_config(config, root / ".ledger" / "ledger.yml")
        return root

    def run_paths(self, *clones: Path, docs_for: bool = True, store: Optional[HubStore] = None) -> None:
        sync_paths(
            store or self.store,
            [str(clone) for clone in clones],
            lambda: (self.forge, self.gitea.base_url),
            lambda _: (self.plane, "http://pm.invalid"),  # type: ignore[arg-type, return-value]
            _now,
            self.events.append,
            env=state_env(self.tmp),
            docs_for=(lambda _: (self.outline, "http://docs.invalid")) if docs_for else None,  # type: ignore[arg-type, return-value]
        )

    def open_docs(self) -> list[str]:
        return [v.ext_key for v in self.store.entities(self.repo_id(), "doc")]

    def assert_docs_intact(self) -> None:
        repo = self.repo_id()
        self.assertEqual(self.open_docs(), [DOC_A])
        self.assertEqual([v.ext_key for v in self.store.entities(repo, "docs_collection")], ["col-1"])
        self.assertEqual(len(self.store.links(repo, kind="work_doc")), 1)
        self.assertEqual(len(doc_change_warnings(self.store, repo)), 1)  # D8 경고

    def _alternate(self, other: Path) -> None:
        self.run_paths(self.clone_a)
        self.assert_docs_intact()
        for _ in range(2):  # 교대로 대조해도 문서 결과가 남고, 평시 호출 수 기준이 유지된다
            self.run_paths(other)
            self.assert_docs_intact()
            self.outline.calls = 0
            comments_before = self.plane.names.count("list_comments")
            self.run_paths(self.clone_a)
            self.assert_docs_intact()
            self.assertEqual(self.outline.calls, 2)  # 컬렉션·목록. 본문은 다시 읽지 않는다
            self.assertEqual(self.plane.names.count("list_comments"), comments_before)  # 댓글도 다시 읽지 않는다
        fresh = HubStore(self.tmp / "fresh")
        self.run_paths(self.clone_a, store=fresh)
        self.assertEqual(self.snapshot(), self.snapshot(fresh))  # 증분 = 재수집

    def test_plane_docs_clone_does_not_clear_outline_clone_results(self) -> None:
        self._alternate(self._clone("b", docs="plane"))

    def test_clone_without_ledger_does_not_clear_outline_clone_results(self) -> None:
        self._alternate(self._clone("b", docs=None))

    def test_skipping_docs_sync_does_not_close_outline_rows(self) -> None:
        self.run_paths(self.clone_a)
        self.run_paths(self.clone_a, docs_for=False)  # 문서 대조만 생략(어댑터 없음)
        self.assert_docs_intact()
        self.assertEqual(self.plane.names.count("list_comments"), 1)

    def test_last_outline_clone_switching_to_plane_still_cleans_up(self) -> None:
        self.run_paths(self.clone_a)
        self.assert_docs_intact()
        save_config(
            LedgerConfig(method_version=1, workspace="ws", projects=[PlaneProject("HUB", "허브", True)]),
            self.clone_a / ".ledger" / "ledger.yml",
        )
        self.run_paths(self.clone_a)
        repo = self.repo_id()
        self.assertEqual(self.open_docs(), [])
        self.assertEqual(self.store.links(repo, kind="work_doc"), [])


if __name__ == "__main__":
    unittest.main()
