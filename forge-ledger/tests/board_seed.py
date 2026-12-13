"""작업판 시험용 허브 DB 씨앗. 주소·토큰 없이 `.invalid` 도메인과 가짜 값만 쓴다."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Any

from ledger.adapters import PullInfo, RunInfo
from ledger.hubstore import EntityRow, HubStore, LinkRow

DOC_A = "Hq2kD9xLmA"
DOC_B = "Pz8rT1qWcE"
SHA_X = "c0ffee1" + "0" * 33
SHA_Y = "beef0a2" + "0" * 33


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _item(code: str, state: str, now: datetime, hours: float = 1, **extra: Any) -> EntityRow:
    attrs = {
        "id": f"id-{code}",
        "code": code,
        "project": code.partition("-")[0],
        "title": f"작업 {code}",
        "state": state,
        "priority": "medium",
        "labels": [],
        "parent": "",
        "updated_at": (now - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S.123456Z"),
        "relations_at": "stamp",
        "pins_at": "stamp",
        **extra,
    }
    return EntityRow("work_item", code, "open", attrs)


def seed_board(store: HubStore, repo_id: int, now: datetime) -> None:
    """진행 중 2·바로 시작 2·막힘 3·목록 밖 3·끝남 1건과 D8 변경 하나를 넣는다.

    FL-1 진행 중(문서 변경, 이틀째 갱신 없음) · FL-2 진행 중 · FL-3 시작 가능(높음, PR·CI 있음) ·
    FL-4 시작 가능(끝난 선행 FL-6) · FL-5 FL-1에 막힘(본문·관계 중복) · FL-7 허브에 없는 FL-99에 막힘 ·
    FL-8 `blocked` 라벨만 · FL-9 관계 미수집 · FL-10 보류(D8 변경 문서를 고정) · FL-11 상위 작업(하위 FL-12가 FL-11을
    부모로 가짐) · FL-14 보류인데 FL-1에 막힘 · FL-6 끝남(고정 문서는 바뀌었어도 D8 대상 아님).
    PR #11(제목에 FL-3)은 워크플로 둘 중 하나가 실패, PR #12·#13은 제목의 FL-3A·FL-30이 FL-3과 다르다.
    """
    forge = store.source_id("forge", "http://forge.invalid")
    tracker = store.source_id("tracker", "http://pm.invalid")
    stamp = _iso(now)
    rows = [
        _item("FL-1", "started", now, hours=48, priority="high"),
        _item("FL-2", "started", now, hours=2, priority="urgent"),
        _item("FL-3", "unstarted", now, priority="high"),
        _item("FL-4", "unstarted", now, priority="low"),
        _item("FL-5", "unstarted", now, priority="medium"),
        _item("FL-6", "completed", now),
        _item("FL-7", "unstarted", now),
        _item("FL-8", "unstarted", now, labels=["blocked"]),
        _item("FL-9", "unstarted", now, relations_at=""),
        _item("FL-10", "unstarted", now, labels=["paused"]),
        _item("FL-11", "unstarted", now),
        _item("FL-12", "unstarted", now, parent="FL-11", labels=["paused"]),
        _item("FL-13", "backlog", now),
        _item("FL-14", "unstarted", now, labels=["paused"]),
    ]
    store.apply_kind(tracker, repo_id, "work_item", rows, stamp)
    docs = [
        EntityRow("doc", DOC_A, "open", {"title": "대시보드 설계", "revision": 4, "sha256": "b" * 64}),
        # 판은 올랐지만 본문(sha)이 같아 D8 변경이 아니다
        EntityRow("doc", DOC_B, "open", {"title": "확인 항목", "revision": 3, "sha256": "d" * 64}),
    ]
    store.apply_kind(tracker, repo_id, "doc", docs, stamp)
    commits = [
        EntityRow("commit", SHA_X, "open", {"subject": "feat: 작업판 API 초안"}),
        EntityRow("commit", SHA_Y, "open", {"subject": "fix: 그래프"}),
    ]
    store.apply_kind(forge, repo_id, "commit", commits, stamp)
    pull = PullInfo(11, "feat(FL-3): 작업판", False, stamp)
    pulls = [pull, PullInfo(12, "chore: update FL-3A schema", False, stamp), PullInfo(13, "fix FL-30", False, stamp)]
    store.apply_kind(
        forge, repo_id, "pull", [EntityRow("pull", str(p.number), "open", asdict(p)) for p in pulls], stamp
    )
    # 같은 PR에 워크플로가 둘이다: 번호가 큰 test.yml은 통과, pr-check.yml은 실패(KPI는 실패 1로 센다)
    failed = RunInfo(500, 7, "pull_request", "completed", "failure", "pr-check.yml", "", "abc", (11,), stamp)
    passed = RunInfo(501, 9, "pull_request", "completed", "success", "test.yml", "", "abc", (11,), stamp)
    runs = [EntityRow("ci_run", str(r.run_id), "open", asdict(r)) for r in (failed, passed)]
    store.apply_kind(forge, repo_id, "ci_run", runs, stamp)
    store.add_links(
        repo_id,
        [
            LinkRow("blocks", "work_item", "FL-1", "work_item", "FL-5", "plane_body_blocker"),
            LinkRow("blocks", "work_item", "FL-1", "work_item", "FL-5", "plane_relation"),
            LinkRow("blocks", "work_item", "FL-99", "work_item", "FL-7", "plane_relation", "unresolved"),
            LinkRow("blocks", "work_item", "FL-6", "work_item", "FL-4", "plane_relation"),
            LinkRow("work_doc", "work_item", "FL-1", "doc", f"{DOC_A}@2", "plane_doc_comment", "sha256=" + "a" * 12),
            LinkRow("work_doc", "work_item", "FL-3", "doc", f"{DOC_B}@2", "plane_doc_comment", "sha256=" + "d" * 12),
            LinkRow("work_doc", "work_item", "FL-6", "doc", f"{DOC_A}@2", "plane_doc_comment", "sha256=" + "a" * 12),
            LinkRow("work_doc", "work_item", "FL-10", "doc", f"{DOC_A}@2", "plane_doc_comment", "sha256=" + "a" * 12),
            LinkRow("blocks", "work_item", "FL-1", "work_item", "FL-14", "plane_relation"),
            LinkRow("implements", "commit", SHA_X, "work_item", "FL-1", "commit_trailer"),
            LinkRow("for_doc", "commit", SHA_X, "doc", f"{DOC_A}@3", "commit_trailer"),
        ],
    )


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)
