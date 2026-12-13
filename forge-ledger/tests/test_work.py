from __future__ import annotations

import html
import inspect
import io
import os
import re
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

from ledger import work
from ledger.cli import main
from ledger.flows import Repo, SecretFound
from ledger.errors import OutlineError
from ledger.plane import PlaneUnavailable
from ledger.plane_tracker import PlaneTracker
from ledger.factory import OutlineDocWatch, make_doc_watch
from ledger.outline import OutlineClient
from ledger.outline_documents import OutlineDocuments
from tests.fakes import FakePlane, FakePlaneServer
from tests.outline_fakes import COLLECTION_NAME, TOKEN, FakeOpener, FakeOutline, FakeOutlineServer
from tests.fixtures_replay import ReplayPlane, require_fixture, require_synthetic_fixture
from tests.platform_support import posix_only, state_env

NOW = datetime(2026, 11, 26, 12, 0, 0, tzinfo=timezone.utc)
HEAD = "a" * 40
OTHER_HEAD = "b" * 40
ME = "user-1"
OTHER = "user-2"


def _stamp(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class _Tracker(FakePlane):
    """댓글 시각을 시험이 정하고, 댓글을 최신순으로 돌려주는 트래커(서버 순서는 보장되지 않는다)."""

    def __init__(self) -> None:
        super().__init__()
        self.now = NOW
        self._written = 0
        self.after_create: list[tuple[str, datetime, str]] = []  # 내 댓글 직후에 끼워 넣을 댓글
        self.next_ids: list[str] = []  # 다음에 쓰는 댓글들의 id
        self.same_time = False  # 켜면 이어 쓰는 댓글이 같은 작성 시각을 받는다
        self.lose_response = False  # 다음 댓글은 저장한 뒤 응답을 잃는다
        self.project_id = self.create_project("sample", "FL")["id"]
        item = self.create_item(self.project_id, "작업", "", [])
        self.item_id = str(item["id"])
        self.calls.clear()

    def create_comment(self, project_id: str, item_id: str, html: str) -> dict[str, Any]:
        created = super().create_comment(project_id, item_id, html)
        self._written += 0 if self.same_time and self._written else 1
        created["created_at"] = _stamp(self.now + timedelta(milliseconds=self._written))
        if self.next_ids:
            created["id"] = self.next_ids.pop(0)
        self._project_by_id(project_id).comments[item_id][-1].update(created)
        pending, self.after_create = self.after_create, []
        for text, at, actor in pending:
            self.add(text, at, actor)
        if self.lose_response:
            self.lose_response = False
            raise PlaneUnavailable("Plane 연결 실패")
        return created

    def list_comments(self, project_id: str, item_id: str) -> list[dict[str, Any]]:
        return list(reversed(super().list_comments(project_id, item_id)))

    # --- 시험 도우미 ---

    def add(self, text: str, at: datetime, actor: str = OTHER, comment_id: str = "") -> str:
        comments = self._project_by_id(self.project_id).comments.setdefault(self.item_id, [])
        comment_id = comment_id or f"seed-{len(comments)}"
        comments.append(
            {
                "id": comment_id,
                "comment_html": f'<p class="editor">{html.escape(text, quote=False)}</p>',
                "created_at": _stamp(at),
                "actor": actor,
            }
        )
        return comment_id

    def ids(self) -> list[str]:
        return [str(c["id"]) for c in self._project_by_id(self.project_id).comments.get(self.item_id, [])]

    def assign(self, *user_ids: str) -> None:
        self._stored_item(self.project_id, self.item_id)["assignees"] = list(user_ids)

    def item(self) -> dict[str, Any]:
        return self._copy_item(self._stored_item(self.project_id, self.item_id))

    def lines(self) -> list[str]:
        comments = sorted(
            self._project_by_id(self.project_id).comments.get(self.item_id, []), key=lambda c: c["created_at"]
        )
        return [html.unescape(re.sub(r"<[^>]+>", "", c["comment_html"].split("</p>")[0])) for c in comments]

    def group(self) -> str:
        return str(self.item()["state"]).rsplit("-", 1)[-1]

    def label_names(self) -> list[str]:
        names = {label["id"]: label["name"] for label in self._project_by_id(self.project_id).labels}
        return sorted(names[i] for i in self.item()["labels"])

    def writes(self) -> list[str]:
        return [c[0] for c in self.calls if c[0] in ("create_comment", "update_item", "create_label")]


class WorkTest(unittest.TestCase):
    def setUp(self) -> None:
        self.t = _Tracker()
        self.w = PlaneTracker(self.t)

    def _later(self, minutes: int) -> datetime:
        self.t.now = NOW + timedelta(minutes=minutes)
        return self.t.now

    # 정상 흐름

    def test_end_refuses_other_user_or_host_before_writing(self) -> None:
        for actor, host in ((OTHER, "beta"), (ME, "beta")):
            with self.subTest(actor=actor, host=host):
                t = _Tracker()
                t.assign(actor)
                t.add(f"[착수] {host} 2026-11-26T11:59:00+00:00", NOW - timedelta(minutes=1), actor)
                before = (t.item(), t.lines())
                t.calls.clear()
                with self.assertRaises(work.WorkError):
                    work.end(PlaneTracker(t), "FL-1", "pause", NOW, "", host="alpha")
                self.assertEqual((t.item(), t.lines()), before)
                self.assertEqual(t.writes(), [])

    def test_end_refuses_when_current_claim_was_transferred(self) -> None:
        work.start(self.w, "FL-1", "alpha", NOW)
        self.t.add("[착수] beta 2026-11-26T12:01:00+00:00", NOW + timedelta(minutes=1), OTHER)
        before = (self.t.item(), self.t.lines())
        self.t.calls.clear()
        with self.assertRaises(work.WorkError):
            work.end(self.w, "FL-1", "pause", NOW + timedelta(minutes=2), "", host="alpha")
        self.assertEqual((self.t.item(), self.t.lines()), before)
        self.assertEqual(self.t.writes(), [])

    def test_full_cycle(self) -> None:
        work.start(self.w, "FL-1", "alpha", NOW)
        self.assertEqual(self.t.group(), "started")
        self.assertEqual(self.t.item()["assignees"], [ME])
        work.note(self.w, "FL-1", "모듈 작성", "시험 추가", self._later(1))
        work.verify(self.w, "FL-1", "pytest -q", 0, HEAD, self._later(2))
        work.end(self.w, "FL-1", "done", self._later(3), HEAD, host="alpha", result="완료")

        self.assertEqual(self.t.group(), "completed")
        self.assertEqual(
            self.t.lines(),
            [
                "[착수] alpha 2026-11-26T12:00:00+00:00",
                "[인계] did: 모듈 작성 / next: 시험 추가",
                "[검증] head=aaaaaaa exit=0 cmd=pytest -q",
                f"[종료] done result: 완료 ref={self.t.ids()[0]}",
            ],
        )

    def test_verify_limits_go_below_the_first_line(self) -> None:
        work.verify(self.w, "FL-1", "pytest", 1, HEAD, NOW, limits="통합 시험 제외")
        comment = self.t.list_comments(self.t.project_id, self.t.item_id)[0]["comment_html"]
        self.assertEqual(comment, "<p>[검증] head=aaaaaaa exit=1 cmd=pytest</p><p>한계: 통합 시험 제외</p>")

    def test_multiline_values_stay_on_the_first_line(self) -> None:
        work.note(self.w, "FL-1", "첫 줄\n둘째 줄", "a < b", NOW)
        self.assertEqual(self.t.lines(), ["[인계] did: 첫 줄 둘째 줄 / next: a < b"])

    # 점유

    def _claimed_by_other(self, minutes_ago: int) -> None:
        self.t.assign(OTHER)
        self.t.add("[착수] beta 2026-11-26T11:00:00+00:00", NOW - timedelta(minutes=minutes_ago))

    def test_fresh_claim_is_refused_even_with_take(self) -> None:
        self._claimed_by_other(10)
        for take in (False, True):
            with self.assertRaisesRegex(work.WorkError, f"^점유 중: {OTHER} 10분 전$"):
                work.start(self.w, "FL-1", "alpha", NOW, take=take)
        self.assertEqual(self.t.writes(), [])

    def test_claim_is_fresh_at_exactly_the_limit(self) -> None:
        self._claimed_by_other(work.CLAIM_STALE_MINUTES)
        with self.assertRaisesRegex(work.WorkError, "30분 전$"):
            work.start(self.w, "FL-1", "alpha", NOW, take=True)

    def test_stale_claim_needs_take(self) -> None:
        self._claimed_by_other(40)
        with self.assertRaisesRegex(work.WorkError, f"점유 중: {OTHER} 40분 전.*--take"):
            work.start(self.w, "FL-1", "alpha", NOW)
        self.assertEqual(self.t.writes(), [])

        work.start(self.w, "FL-1", "alpha", NOW, take=True)
        self.assertEqual(self.t.item()["assignees"], [ME])
        self.assertEqual(self.t.group(), "started")

    def test_heartbeat_comments_keep_the_claim(self) -> None:
        for text in (
            "[인계] did: a / next: b",
            "[진행] beta 문서 수정 aB3kX9mP2q@5",
            "[검증] head=aaaaaaa exit=0 cmd=x",
        ):
            with self.subTest(text=text):
                t = _Tracker()
                t.assign(OTHER)
                t.add("[착수] beta 2026-11-26T11:00:00+00:00", NOW - timedelta(minutes=50))
                t.add(text, NOW - timedelta(minutes=5))
                t.add("관계없는 댓글", NOW - timedelta(minutes=1))
                with self.assertRaisesRegex(work.WorkError, "5분 전$"):
                    work.start(PlaneTracker(t), "FL-1", "alpha", NOW, take=True)

    def test_assigned_by_hand_without_records_needs_take(self) -> None:
        self.t.assign(OTHER)
        with self.assertRaisesRegex(work.WorkError, f"점유 중: {OTHER}.*--take"):
            work.start(self.w, "FL-1", "alpha", NOW)
        work.start(self.w, "FL-1", "alpha", NOW, take=True)
        self.assertEqual(self.t.item()["assignees"], [ME])

    def test_ended_claim_is_free(self) -> None:
        self._claimed_by_other(10)
        self.t.add("[종료] pause", NOW - timedelta(minutes=2))
        work.start(self.w, "FL-1", "alpha", NOW)
        self.assertEqual(self.t.item()["assignees"], [ME])

    def test_same_user_other_host_within_window_is_refused(self) -> None:
        self.t.assign(ME)
        self.t.add("[착수] beta 2026-11-26T11:50:00+00:00", NOW - timedelta(minutes=10), ME)
        with self.assertRaisesRegex(work.WorkError, "beta"):
            work.start(self.w, "FL-1", "alpha", NOW)
        self.assertEqual(self.t.item()["assignees"], [ME])
        self.assertEqual(self.t.lines()[-1], f"[착수 취소] alpha 2026-11-26T12:00:00+00:00 ref={self.t.ids()[-2]}")
        self.assertNotIn("update_item", self.t.writes())

    def test_same_host_can_start_again(self) -> None:
        work.start(self.w, "FL-1", "alpha", NOW)
        work.start(self.w, "FL-1", "alpha", self._later(5))
        self.assertEqual([line.split()[0] for line in self.t.lines()], ["[착수]", "[착수]"])

    def test_pause_then_another_host_starts_at_once(self) -> None:
        work.start(self.w, "FL-1", "alpha", NOW)
        work.end(self.w, "FL-1", "pause", self._later(1), HEAD, host="alpha")
        work.start(self.w, "FL-1", "beta", self._later(2))
        self.assertEqual(self.t.group(), "started")
        self.assertEqual(self.t.label_names(), [])

    # 경합

    def test_race_loser_leaves_the_item_untouched_and_records_cancel(self) -> None:
        before = self.t.item()
        self.t.after_create = [("[착수] beta 2026-11-26T11:59:59+00:00", NOW - timedelta(seconds=1), OTHER)]
        with self.assertRaisesRegex(work.WorkError, "beta"):
            work.start(self.w, "FL-1", "alpha", NOW)

        after = self.t.item()
        self.assertEqual((after["assignees"], after["state"]), (before["assignees"], before["state"]))
        stamp = "2026-11-26T12:00:00+00:00"
        self.assertEqual(
            self.t.lines(),
            [
                "[착수] beta 2026-11-26T11:59:59+00:00",
                f"[착수] alpha {stamp}",
                f"[착수 취소] alpha {stamp} ref={self.t.ids()[0]}",
            ],
        )

    def test_race_loser_does_not_remove_the_winner_assignment(self) -> None:
        # 이긴 쪽이 담당자를 바꾼 뒤에 진 쪽이 끝나도 이긴 쪽 담당이 남는다.
        original = self.t.create_comment

        def create_comment(project_id: str, item_id: str, body: str) -> dict[str, Any]:
            created = original(project_id, item_id, body)
            self.t.assign(OTHER)
            return created

        self.t.after_create = [("[착수] beta 2026-11-26T11:59:59+00:00", NOW - timedelta(seconds=1), OTHER)]
        with patch.object(self.t, "create_comment", create_comment), self.assertRaises(work.WorkError):
            work.start(self.w, "FL-1", "alpha", NOW)
        self.assertEqual(self.t.item()["assignees"], [OTHER])

    def test_same_timestamp_race_with_reversed_ids_makes_the_later_starter_lose(self) -> None:
        work.start(self.w, "FL-1", "alpha", NOW)
        comments = self.t._project_by_id(self.t.project_id).comments[self.t.item_id]
        comments[0]["id"] = "z-first"  # 먼저 쓴 댓글의 id가 뒤에 정렬된다
        self.t._written = 0  # 다음 댓글도 같은 작성 시각을 받는다
        with self.assertRaisesRegex(work.WorkError, "alpha"):
            work.start(self.w, "FL-1", "beta", NOW)

        self.assertEqual(comments[0]["created_at"], comments[1]["created_at"])
        self.assertLess(comments[1]["id"], comments[0]["id"])
        self.assertEqual(
            comments[-1]["comment_html"],
            f"<p>[착수 취소] beta 2026-11-26T12:00:00+00:00 ref={comments[1]['id']}</p>",
        )

    def test_race_winner_ignores_later_start(self) -> None:
        self.t.after_create = [("[착수] beta 2026-11-26T12:00:01+00:00", NOW + timedelta(seconds=1), OTHER)]
        work.start(self.w, "FL-1", "alpha", NOW)
        self.assertEqual(self.t.item()["assignees"], [ME])
        self.assertFalse(any(line.startswith("[착수 취소]") for line in self.t.lines()))

    def test_cancelled_and_old_starts_are_not_rivals(self) -> None:
        self.t.add("[착수] gamma 2026-11-26T11:00:00+00:00", NOW - timedelta(minutes=31))
        beta = self.t.add("[착수] beta 2026-11-26T11:50:00+00:00", NOW - timedelta(minutes=10))
        self.t.add(f"[착수 취소] beta 2026-11-26T11:50:01+00:00 ref={beta}", NOW - timedelta(minutes=9))
        work.start(self.w, "FL-1", "alpha", NOW)
        self.assertEqual(self.t.item()["assignees"], [ME])

    def test_cancelled_start_is_not_a_heartbeat(self) -> None:
        self._claimed_by_other(40)
        gamma = self.t.add("[착수] gamma 2026-11-26T11:55:00+00:00", NOW - timedelta(minutes=5))
        self.t.add(f"[착수 취소] gamma 2026-11-26T11:55:01+00:00 ref={gamma}", NOW - timedelta(minutes=4))
        work.start(self.w, "FL-1", "alpha", NOW, take=True)
        self.assertEqual(self.t.item()["assignees"], [ME])

    def test_same_timestamp_cancel_with_reversed_ids_allows_retry(self) -> None:
        self.t.next_ids, self.t.same_time = ["z-start", "a-cancel"], True
        gamma_at = NOW - timedelta(seconds=1)
        self.t.after_create = [("[착수] gamma 2026-11-26T11:59:59+00:00", gamma_at, OTHER)]
        with self.assertRaisesRegex(work.WorkError, "gamma"):
            work.start(self.w, "FL-1", "beta", NOW)
        self.assertEqual(self.t.lines()[-1], "[착수 취소] beta 2026-11-26T12:00:00+00:00 ref=z-start")
        gamma = next(i for i in self.t.ids() if i.startswith("seed-"))
        self.t.add(f"[착수 취소] gamma 2026-11-26T12:00:00+00:00 ref={gamma}", NOW)

        self.t.same_time = False
        work.start(self.w, "FL-1", "delta", self._later(1))
        self.assertEqual(self.t.item()["assignees"], [ME])

    def test_cancel_removes_exactly_the_referenced_start(self) -> None:
        self.t.add("[착수] beta 2026-11-26T11:50:00+00:00", NOW - timedelta(minutes=10), comment_id="b-keep")
        at = NOW - timedelta(minutes=5)
        self.t.add("[착수] beta 2026-11-26T11:55:00+00:00", at, comment_id="z-start")
        self.t.add("[착수 취소] beta 2026-11-26T11:55:00+00:00 ref=z-start", at, comment_id="a-cancel")
        with self.assertRaisesRegex(work.WorkError, "beta의 착수.10분 전"):
            work.start(self.w, "FL-1", "alpha", NOW)

    # 입력 검사

    def test_note_length_limit(self) -> None:
        for did, next_ in (("가" * 401, "b"), ("a", "가" * 401)):
            with self.assertRaisesRegex(work.WorkError, "400자"):
                work.note(self.w, "FL-1", did, next_, NOW)
        self.assertEqual(self.t.writes(), [])
        work.note(self.w, "FL-1", "가" * 400, "나" * 400, NOW)
        self.assertEqual(self.t.writes(), ["create_comment"])

    def test_empty_values_are_rejected(self) -> None:
        with self.assertRaises(work.WorkError):
            work.note(self.w, "FL-1", " ", "b", NOW)
        with self.assertRaises(work.WorkError):
            work.verify(self.w, "FL-1", "", 0, HEAD, NOW)
        with self.assertRaises(work.WorkError):
            work.verify(self.w, "FL-1", "pytest", 0, "", NOW)
        self.assertEqual(self.t.writes(), [])

    def test_exposures_are_never_written(self) -> None:
        leak = "/home/someone/project"
        calls = (
            lambda: work.start(self.w, "FL-1", leak, NOW),
            lambda: work.note(self.w, "FL-1", f"{leak} 수정", "b", NOW),
            lambda: work.verify(self.w, "FL-1", f"pytest {leak}", 0, HEAD, NOW),
            lambda: work.verify(self.w, "FL-1", "pytest", 0, HEAD, NOW, limits=leak),
            lambda: work.end(self.w, "FL-1", "fail", NOW, HEAD, host="alpha", cause=leak, fix="b"),
            lambda: work.end(self.w, "FL-1", "done", NOW, HEAD, host="alpha", result="r", unverified=leak),
        )
        for call in calls:
            with self.assertRaisesRegex(SecretFound, "home_path") as caught:
                call()
            self.assertNotIn(leak, str(caught.exception))
        self.assertEqual(self.t.writes(), [])

    # 종료

    def test_done_requires_verify_of_current_head(self) -> None:
        work.start(self.w, "FL-1", "alpha", NOW)
        work.verify(self.w, "FL-1", "pytest", 0, OTHER_HEAD, NOW)
        self.t.calls.clear()
        with self.assertRaisesRegex(work.WorkError, "unverified"):
            work.end(self.w, "FL-1", "done", NOW, HEAD, host="alpha", result="완료")
        self.assertEqual(self.t.writes(), [])

        work.end(self.w, "FL-1", "done", self._later(1), HEAD, host="alpha", result="완료", unverified="문서만 수정")
        self.assertEqual(
            self.t.lines()[-1], f"[종료] done result: 완료 / unverified: 문서만 수정 ref={self.t.ids()[0]}"
        )
        self.assertEqual(self.t.group(), "completed")

    def test_end_modes_map_to_state_and_label(self) -> None:
        cases: tuple[tuple[str, dict[str, str], str, list[str], str], ...] = (
            ("pause", {}, "unstarted", ["paused"], "[종료] pause"),
            ("fail", {"cause": "원인", "fix": "조치"}, "cancelled", ["failed"], "[종료] fail cause: 원인 / fix: 조치"),
            ("skip", {"reason": "불필요"}, "cancelled", ["skipped"], "[종료] skip reason: 불필요"),
        )
        for mode, fields, group, labels, line in cases:
            with self.subTest(mode=mode):
                t = _Tracker()
                work.start(PlaneTracker(t), "FL-1", "alpha", NOW)
                work.end(PlaneTracker(t), "FL-1", mode, NOW, "", host="alpha", **fields)  # type: ignore[arg-type]
                self.assertEqual(
                    (t.group(), t.label_names(), t.lines()[-1]), (group, labels, f"{line} ref={t.ids()[0]}")
                )

    def test_status_labels_are_replaced_and_others_kept(self) -> None:
        keep = self.t.create_label(self.t.project_id, "blocked", "#000000")
        old = self.t.create_label(self.t.project_id, "paused", "#000000")
        self.t.update_item(self.t.project_id, self.t.item_id, {"labels": [keep["id"], old["id"]]})
        work.start(self.w, "FL-1", "alpha", NOW)
        self.assertEqual(self.t.label_names(), ["blocked"])
        work.end(self.w, "FL-1", "skip", self._later(1), "", host="alpha", reason="불필요")
        self.assertEqual(self.t.label_names(), ["blocked", "skipped"])

    def test_end_requires_mode_fields(self) -> None:
        cases: tuple[tuple[str, dict[str, str]], ...] = (
            ("done", {"unverified": "x"}),
            ("fail", {"cause": "x"}),
            ("fail", {"fix": "x"}),
            ("skip", {}),
            ("later", {}),
        )
        for mode, fields in cases:
            with self.subTest(mode=mode, fields=fields), self.assertRaises(work.WorkError):
                work.end(self.w, "FL-1", mode, NOW, HEAD, host="alpha", **fields)  # type: ignore[arg-type]
        self.assertEqual(self.t.writes(), [])

    # 쓰기 실패

    def test_end_state_update_failure_leaves_no_end_comment_and_rerun_works(self) -> None:
        work.start(self.w, "FL-1", "alpha", NOW)
        self.t.fail_on["update_item"] = PlaneUnavailable("Plane 요청 실패: HTTP 500")
        with self.assertRaises(PlaneUnavailable):
            work.end(self.w, "FL-1", "pause", self._later(1), HEAD, host="alpha")
        self.assertEqual([line.split()[0] for line in self.t.lines()], ["[착수]"])
        self.assertEqual(self.t.group(), "started")

        del self.t.fail_on["update_item"]
        work.end(self.w, "FL-1", "pause", self._later(2), HEAD, host="alpha")
        self.assertEqual((self.t.group(), self.t.label_names()), ("unstarted", ["paused"]))
        self.assertEqual(self.t.lines()[1:], [f"[종료] pause ref={self.t.ids()[0]}"])

    def test_end_comment_failure_asks_for_rerun_which_writes_only_the_comment(self) -> None:
        work.start(self.w, "FL-1", "alpha", NOW)
        self.t.calls.clear()
        self.t.fail_on["create_comment"] = PlaneUnavailable("Plane 요청 실패: HTTP 500")
        with self.assertRaisesRegex(work.WorkError, "end를 다시 실행.*HTTP 500"):
            work.end(self.w, "FL-1", "pause", NOW, HEAD, host="alpha")
        self.assertEqual(self.t.writes(), ["create_label", "update_item", "create_comment"])  # 댓글은 한 번만 시도

        del self.t.fail_on["create_comment"]
        self.t.calls.clear()
        work.end(self.w, "FL-1", "pause", self._later(1), HEAD, host="alpha")
        self.assertEqual(self.t.writes(), ["create_comment"])
        self.assertEqual(self.t.lines()[-1], f"[종료] pause ref={self.t.ids()[0]}")

    def _end_with_lost_response(self) -> None:
        work.start(self.w, "FL-1", "alpha", NOW)
        self.t.lose_response = True
        with self.assertRaisesRegex(work.WorkError, "end를 다시 실행"):
            work.end(self.w, "FL-1", "pause", self._later(1), HEAD, host="alpha")

    def test_end_rerun_after_lost_response_is_refused_once_another_host_started(self) -> None:
        self._end_with_lost_response()
        work.start(self.w, "FL-1", "beta", self._later(2))  # 같은 계정의 다른 컴퓨터
        before = (self.t.item(), self.t.lines())
        self.t.calls.clear()
        with self.assertRaisesRegex(work.WorkError, "beta"):
            work.end(self.w, "FL-1", "pause", self._later(3), HEAD, host="alpha")
        self.assertEqual(self.t.writes(), [])
        self.assertEqual((self.t.item(), self.t.lines()), before)

    def test_end_rerun_after_lost_response_succeeds_without_a_second_end_comment(self) -> None:
        self._end_with_lost_response()
        before = self.t.item()
        self.t.calls.clear()
        message = work.end(self.w, "FL-1", "pause", self._later(2), HEAD, host="alpha")
        self.assertIn("[종료] pause", message)
        self.assertEqual(self.t.writes(), [])
        self.assertEqual(self.t.item(), before)
        self.assertEqual([line.split()[0] for line in self.t.lines()], ["[착수]", "[종료]"])

    def test_end_without_a_start_is_refused(self) -> None:
        with self.assertRaisesRegex(work.WorkError, "유효한 착수"):
            work.end(self.w, "FL-1", "skip", NOW, "", reason="불필요", host="alpha")
        self.assertEqual(self.t.writes(), [])

    def test_cancelled_attempt_by_another_host_does_not_block_end(self) -> None:
        work.start(self.w, "FL-1", "alpha", NOW)
        with self.assertRaises(work.WorkError):
            work.start(self.w, "FL-1", "beta", self._later(5))
        work.end(self.w, "FL-1", "pause", self._later(6), HEAD, host="alpha")
        self.assertEqual(self.t.group(), "unstarted")
        self.assertEqual(self.t.lines()[-1], f"[종료] pause ref={self.t.ids()[0]}")

    def test_same_host_name_of_another_user_counts_as_another_computer(self) -> None:
        work.start(self.w, "FL-1", "alpha", NOW)
        self.t.add("[착수] alpha 2026-11-26T12:40:00+00:00", NOW + timedelta(minutes=40), OTHER)
        with self.assertRaisesRegex(work.WorkError, "거부"):
            work.end(self.w, "FL-1", "pause", self._later(41), HEAD, host="alpha")

    def test_previous_cycle_end_at_the_same_time_does_not_end_the_new_cycle(self) -> None:
        work.start(self.w, "FL-1", "alpha", NOW)
        work.end(self.w, "FL-1", "pause", self._later(1), HEAD, host="alpha")
        self.t.same_time = True  # 다음 착수가 이전 `[종료]`와 같은 작성 시각을 받는다
        work.start(self.w, "FL-1", "alpha", self._later(1))
        comments = self.t._project_by_id(self.t.project_id).comments[self.t.item_id]
        self.assertEqual(comments[1]["created_at"], comments[2]["created_at"])

        self.t.same_time = False
        work.end(self.w, "FL-1", "pause", self._later(2), HEAD, host="alpha")
        self.assertEqual(self.t.group(), "unstarted")
        self.assertEqual(self.t.lines()[-1], f"[종료] pause ref={comments[2]['id']}")
        self.assertEqual(len(comments), 4)

    def test_same_timestamp_previous_start_end_and_new_start_is_ambiguous(self) -> None:
        self.t.same_time = True
        self.t.next_ids = ["z-old", "m-end", "a-new", "n-end"]
        work.start(self.w, "FL-1", "alpha", NOW)
        work.end(self.w, "FL-1", "pause", NOW, HEAD, host="alpha")
        work.start(self.w, "FL-1", "alpha", NOW)
        self.t.calls.clear()
        with self.assertRaisesRegex(work.WorkError, "착수.*구분"):
            work.end(self.w, "FL-1", "pause", NOW, HEAD, host="alpha")
        comments = self.t._project_by_id(self.t.project_id).comments[self.t.item_id]
        self.assertEqual(len({c["created_at"] for c in comments}), 1)
        self.assertEqual(self.t.group(), "started")
        self.assertEqual(len(comments), 3)
        self.assertEqual(self.t.writes(), [])

    def test_simultaneous_live_starts_on_same_host_are_ambiguous(self) -> None:
        self.t.add("[착수] alpha 2026-11-26T12:00:00+00:00", NOW, ME, "z-start")
        self.t.add("[착수] alpha 2026-11-26T12:00:00+00:00", NOW, ME, "a-start")
        self.t.calls.clear()
        with self.assertRaisesRegex(work.WorkError, "착수.*구분"):
            work.end(self.w, "FL-1", "pause", NOW, HEAD, host="alpha")
        self.assertEqual(self.t.writes(), [])

    def test_previous_cycle_end_at_the_same_time_keeps_the_new_claim_whatever_the_ids(self) -> None:
        work.start(self.w, "FL-1", "alpha", NOW)
        work.end(self.w, "FL-1", "pause", self._later(1), HEAD, host="alpha")
        self.t.same_time, self.t.next_ids = True, ["a-new"]  # 새 착수의 id가 이전 `[종료]`보다 앞에 정렬된다
        work.start(self.w, "FL-1", "alpha", self._later(1))

        self.t.same_time = False
        with self.assertRaisesRegex(work.WorkError, "alpha"):
            work.start(self.w, "FL-1", "beta", self._later(2))

    def test_start_ended_at_the_same_time_is_not_a_claim_whatever_the_ids(self) -> None:
        at = NOW - timedelta(minutes=5)
        self.t.add("[착수] beta 2026-11-26T11:55:00+00:00", at, comment_id="z-start")
        self.t.add("[종료] pause ref=z-start", at, comment_id="a-end")
        work.start(self.w, "FL-1", "alpha", NOW)
        self.assertEqual(self.t.item()["assignees"], [ME])

    def test_end_with_another_mode_after_ending_is_refused(self) -> None:
        work.start(self.w, "FL-1", "alpha", NOW)
        work.end(self.w, "FL-1", "pause", self._later(1), HEAD, host="alpha")
        before = (self.t.item(), self.t.lines())
        self.t.calls.clear()
        with self.assertRaisesRegex(work.WorkError, "pause.*start"):
            work.end(self.w, "FL-1", "done", self._later(2), HEAD, host="alpha", result="완료", unverified="x")
        self.assertEqual(self.t.writes(), [])
        self.assertEqual((self.t.item(), self.t.lines()), before)

    def test_end_keeps_the_specified_signature_and_defaults_to_this_host(self) -> None:
        parameters = inspect.signature(work.end).parameters.values()
        self.assertEqual(
            [p.name for p in parameters if p.kind != p.KEYWORD_ONLY],
            ["t", "code", "mode", "now", "head", "result", "unverified", "cause", "fix", "reason"],
        )
        self.assertTrue(all(p.default is not p.empty for p in parameters if p.kind == p.KEYWORD_ONLY))
        with patch("socket.gethostname", return_value="alpha.local"):
            work.start(self.w, "FL-1", "alpha", NOW)
            self.t.lose_response = True
            with self.assertRaises(work.WorkError):
                work.end(self.w, "FL-1", "pause", self._later(1), HEAD)
            self.t.calls.clear()
            work.end(self.w, "FL-1", "pause", self._later(2), HEAD)  # 이 컴퓨터의 착수를 알아본다
        self.assertEqual(self.t.writes(), [])

    def test_only_starting_computer_can_end(self) -> None:
        work.start(self.w, "FL-1", "alpha", NOW)
        self.t.calls.clear()
        with self.assertRaises(work.WorkError):
            work.end(self.w, "FL-1", "pause", self._later(1), HEAD, host="beta")
        self.assertEqual(self.t.writes(), [])
        work.end(self.w, "FL-1", "pause", self._later(2), HEAD, host="alpha")
        self.assertEqual(self.t.lines()[-1], f"[종료] pause ref={self.t.ids()[0]}")

    def test_next_cycle_on_the_same_host_can_end_again(self) -> None:
        for minute in (0, 2):
            work.start(self.w, "FL-1", "alpha", self._later(minute))
            work.end(self.w, "FL-1", "pause", self._later(minute + 1), HEAD, host="alpha")
        self.assertEqual([line.split()[0] for line in self.t.lines()], ["[착수]", "[종료]"] * 2)

    def test_repeated_start_then_end_rerun_uses_latest_start(self) -> None:
        work.start(self.w, "FL-1", "alpha", NOW)
        work.start(self.w, "FL-1", "alpha", self._later(1))
        work.end(self.w, "FL-1", "done", self._later(2), HEAD, host="alpha", result="완료", unverified="사유")
        before = (self.t.item(), self.t.lines())
        self.assertEqual(before[1][-1], f"[종료] done result: 완료 / unverified: 사유 ref={self.t.ids()[1]}")
        self.t.calls.clear()
        work.end(self.w, "FL-1", "done", self._later(3), HEAD, host="alpha", result="완료", unverified="사유")
        with self.assertRaisesRegex(work.WorkError, "done.*start"):
            work.end(self.w, "FL-1", "pause", self._later(4), HEAD, host="alpha")
        self.assertEqual(self.t.writes(), [])
        self.assertEqual((self.t.item(), self.t.lines()), before)

    def test_start_comment_failure_surfaces_and_changes_nothing(self) -> None:
        self.t.fail_on["create_comment"] = PlaneUnavailable("Plane 요청 실패: HTTP 500")
        with self.assertRaises(PlaneUnavailable):
            work.start(self.w, "FL-1", "alpha", NOW)
        self.assertEqual(self.t.writes(), ["create_comment"])  # 한 번만 시도한다


class WorkCliTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "sample-app"
        self.repo.mkdir()
        self._git("init", "--quiet")
        identity = ("-c", "user.name=tester", "-c", "user.email=tester@example.com")
        self._git(*identity, "commit", "--quiet", "--allow-empty", "-m", "init")
        self.head = self._git("rev-parse", "HEAD")
        # 원격이 없는 저장소는 push 판정을 하지 않으므로, 판정 시험을 위해 (닿지 않는) 원격을 둔다
        self._git("remote", "add", "origin", str(Path(tmp.name) / "origin.git"))
        self.server = FakePlaneServer()
        self.addCleanup(self.server.close)
        self.env = {
            "FORGE_LEDGER_PLANE_URL": self.server.base_url,
            "FORGE_LEDGER_PLANE_WORKSPACE": "forge",
            "FORGE_LEDGER_PLANE_TOKEN": "plane_api_" + "0" * 32,
            "FORGE_LEDGER_STATE_DIR": str(Path(tmp.name) / "state"),
        }
        self.server.projects["p1"] = {"id": "p1", "identifier": "FL", "name": "sample"}
        self.server.states["p1"] = [
            {"id": f"state-{group}", "group": group}
            for group in ("backlog", "unstarted", "started", "completed", "cancelled")
        ]
        self.server.items["p1"] = {
            "i1": {"id": "i1", "sequence_id": 1, "assignees": [], "labels": [], "updated_at": "2026-11-23T00:00:00Z"}
        }
        host = patch("ledger.work.socket.gethostname", return_value="alpha.local")
        host.start()
        self.addCleanup(host.stop)

    def _git(self, *args: str) -> str:
        proc = subprocess.run(
            ["git", *args], cwd=self.repo, capture_output=True, text=True, encoding="utf-8", check=True
        )
        return proc.stdout.strip()

    def _run(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["work", *args, "--repo", str(self.repo)], env=self.env)
        return code, out.getvalue(), err.getvalue()

    def _comments(self) -> list[str]:
        return [str(c["comment_html"]) for c in self.server.comments.get("i1", [])]

    def test_work_rejects_invalid_config_before_requests(self) -> None:
        path = self.repo / ".ledger" / "ledger.yml"
        path.parent.mkdir()
        for content in (
            b"tracker: linear\nmethod_version: 1\nplane:\n  workspace: forge\n",
            b"invalid yaml\n",
            b"\xff\xfe\x00",
        ):
            with self.subTest(content=content):
                path.write_bytes(content)
                code, _, err = self._run("note", "FL-1", "--did", "a", "--next", "b")
                self.assertEqual(code, 1, err)
                self.assertEqual(self.server.requests, [])
                self.assertNotIn("Traceback", err)
                if content.startswith(b"\xff"):
                    self.assertIn("ledger.yml", err)

    def test_valid_linear_work_and_next_rejected_before_client(self) -> None:
        path = self.repo / ".ledger" / "ledger.yml"
        path.parent.mkdir()
        path.write_text(
            "method_version: 1\ntracker: linear\nlinear:\n  workspace: future\n"
            "  team: APP\n  projects:\n    - key: id\n      title: App\n",
            encoding="utf-8",
        )
        before = path.read_bytes()
        for args in (["work", "note", "FL-1", "--did", "a", "--next", "b"], ["next"]):
            out, err = io.StringIO(), io.StringIO()
            with patch("ledger.cli.make_tracker") as client, redirect_stdout(out), redirect_stderr(err):
                code = main(args + ["--repo", str(self.repo)], env=state_env(self.repo.parent))
            self.assertEqual((code, out.getvalue(), self.server.requests, path.read_bytes()), (5, "", [], before))
            client.assert_not_called()

    @posix_only
    def test_work_rejects_unreadable_config(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root can read files without permission")
        path = self.repo / ".ledger" / "ledger.yml"
        path.parent.mkdir()
        path.write_text(
            "method_version: 1\nplane:\n  workspace: forge\n  projects:\n"
            "    - key: FL\n      title: sample\n      default: true\n",
            encoding="utf-8",
        )
        path.chmod(0)
        self.addCleanup(path.chmod, 0o600)
        code, _, err = self._run("note", "FL-1", "--did", "a", "--next", "b")
        self.assertEqual(code, 1, err)
        self.assertEqual(self.server.requests, [])
        self.assertNotIn("Traceback", err)

    def test_work_rejects_directory_and_dangling_config(self) -> None:
        path = self.repo / ".ledger" / "ledger.yml"
        path.parent.mkdir()
        for kind in ("directory", "link"):
            with self.subTest(kind=kind):
                if kind == "directory":
                    path.mkdir()
                else:
                    path.symlink_to(path.parent / "missing")
                try:
                    code, _, err = self._run("note", "FL-1", "--did", "a", "--next", "b")
                    self.assertEqual(code, 1, err)
                    self.assertEqual(self.server.requests, [])
                finally:
                    if path.is_symlink():
                        path.unlink()
                    else:
                        path.rmdir()

    def test_nested_invalid_config_is_not_skipped_for_parent(self) -> None:
        parent = self.repo / ".ledger" / "ledger.yml"
        parent.parent.mkdir()
        from ledger.config import LedgerConfig, PlaneProject, save_config

        save_config(LedgerConfig(1, "forge", [PlaneProject("FL", "프로젝트", True)]), parent)
        child = self.repo / "child"
        (child / ".ledger").mkdir(parents=True)
        (child / ".ledger" / "ledger.yml").symlink_to(child / "missing")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["work", "note", "FL-1", "--did", "a", "--next", "b", "--repo", str(child)], env=self.env)
        self.assertEqual(code, 1)
        self.assertEqual(self.server.requests, [])
        self.assertFalse((child / ".ledger" / "facts.md").exists())
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            fact_code = main(["fact", "add", "내용", "--repo", str(child)], env=self.env)
        self.assertEqual(fact_code, 0, err.getvalue())
        self.assertTrue((self.repo / ".ledger" / "facts.md").is_file())
        self.assertFalse((child / ".ledger" / "facts.md").exists())

    @posix_only
    def test_work_rejects_fifo_before_open(self) -> None:
        path = self.repo / ".ledger" / "ledger.yml"
        path.parent.mkdir()
        os.mkfifo(path)
        with patch("ledger.settings.load_settings_config_text", side_effect=AssertionError("FIFO parsed")) as load:
            code, _, err = self._run("note", "FL-1", "--did", "a", "--next", "b")
        self.assertEqual(code, 1, err)
        load.assert_not_called()
        self.assertEqual(self.server.requests, [])

    def test_work_accepts_symlink_to_regular_config(self) -> None:
        from ledger.config import LedgerConfig, PlaneProject, save_config

        path = self.repo / ".ledger" / "ledger.yml"
        path.parent.mkdir()
        target = path.parent / "actual.yml"
        save_config(LedgerConfig(1, "forge", [PlaneProject("FL", "프로젝트", True)]), target)
        path.symlink_to(target.name)
        code, _, err = self._run("note", "FL-1", "--did", "a", "--next", "b")
        self.assertEqual(code, 0, err)
        self.assertTrue(self.server.requests)

    def test_work_without_config_sends_requests(self) -> None:
        code, _, err = self._run("note", "FL-1", "--did", "a", "--next", "b")
        self.assertEqual(code, 0, err)
        self.assertTrue(self.server.requests)

    def test_next_prioritizes_missing_environment_over_invalid_config(self) -> None:
        path = self.repo / ".ledger" / "ledger.yml"
        path.parent.mkdir()
        path.write_text("invalid yaml\n", encoding="utf-8")
        err = io.StringIO()
        with redirect_stderr(err):
            code = main(["next", "--repo", str(self.repo)], env=state_env(self.repo.parent))
        self.assertEqual(code, 2)
        self.assertIn("설정 없음: FORGE_LEDGER_PLANE_URL", err.getvalue())
        self.assertEqual(self.server.requests, [])

    def test_cycle_through_cli(self) -> None:
        for args in (
            ("start", "FL-1"),
            ("note", "FL-1", "--did", "작성", "--next", "시험"),
            ("verify", "FL-1", "--cmd", "pytest -q", "--exit", "0"),
            ("end", "FL-1", "--done", "--result", "완료"),
        ):
            code, out, err = self._run(*args)
            self.assertEqual(code, 0, err)
            self.assertIn("FL-1", out)
        comments = self._comments()
        # 짧은 호스트 이름만 남긴다. `.local` 이름은 노출 검사에 걸린다.
        self.assertTrue(comments[0].startswith("<p>[착수] alpha "), comments[0])
        self.assertEqual(comments[2], f"<p>[검증] head={self.head[:7]} exit=0 cmd=pytest -q</p>")
        self.assertEqual(self.server.items["p1"]["i1"]["state"], "state-completed")

    def test_verify_run_records_the_real_exit_code(self) -> None:
        code, out, err = self._run("verify", "FL-1", "--cmd", "true && exit 3", "--run", "--limits", "일부")
        self.assertEqual(code, 1, err)
        self.assertIn("exit=3", out)
        self.assertEqual(
            self._comments(),
            [f"<p>[검증] head={self.head[:7]} exit=3 cmd=true &amp;&amp; exit 3</p><p>한계: 일부</p>"],
        )
        self.assertEqual(self._run("verify", "FL-1", "--cmd", "test -d .git", "--run")[0], 0)

    def test_verify_run_refuses_to_record_when_head_changes(self) -> None:
        identity = "-c user.name=tester -c user.email=tester@example.com"
        command = f"git {identity} commit --quiet --allow-empty -m next"
        code, out, err = self._run("verify", "FL-1", "--cmd", command, "--run")
        self.assertNotEqual(self._git("rev-parse", "HEAD"), self.head)
        self.assertEqual(code, 1, out)
        self.assertIn("검증 중 HEAD 변경", err)
        self.assertEqual(self._comments(), [])

    def test_verify_run_checks_exposure_before_running(self) -> None:
        marker = self.repo / "ran"
        code, _, err = self._run("verify", "FL-1", "--cmd", "touch ran # /home/someone", "--run")
        self.assertEqual(code, 4, err)
        self.assertFalse(marker.exists())
        self.assertEqual(self._comments(), [])

    def test_cli_errors(self) -> None:
        self.assertEqual(self._run("start", "FL-1")[0], 0)
        code, _, err = self._run("end", "FL-1", "--done", "--result", "완료")
        self.assertEqual(code, 1)
        self.assertIn("unverified", err)
        for args in (
            ("verify", "FL-1", "--cmd", "true"),
            ("verify", "FL-1", "--cmd", "true", "--run", "--exit", "0"),
            ("end", "FL-1"),
            ("end", "FL-1", "--done", "--pause"),
        ):
            self.assertEqual(self._run(*args)[0], 1, args)
        self.assertEqual(len(self._comments()), 1)

    def test_pause_works_outside_git_and_done_does_not(self) -> None:
        self.repo = self.repo.parent / "plain"
        self.repo.mkdir()
        self.assertEqual(self._run("start", "FL-1")[0], 0)
        self.assertEqual(self._run("end", "FL-1", "--pause")[0], 0)
        code, _, err = self._run("end", "FL-1", "--done", "--result", "완료")
        self.assertEqual(code, 1)
        self.assertIn("HEAD", err)

    def test_note_records_branch_head_and_flags_an_unpushed_head(self) -> None:
        self._git("checkout", "--quiet", "-b", "feat/plane-relations")
        code, out, err = self._run("note", "FL-1", "--did", "작성", "--next", "시험")
        self.assertEqual(code, 0, err)
        first, warning = out.splitlines()
        self.assertEqual(first, "인계 기록: FL-1")
        self.assertTrue(warning.startswith("경고: 미푸시 인계"), warning)
        self.assertEqual(
            self._comments()[0],
            f"<p>[인계] did: 작성 / next: 시험</p><p>branch=feat/plane-relations head={self.head[:7]} pushed=no</p>",
        )

    def test_note_is_pushed_when_a_remote_tracking_branch_contains_head(self) -> None:
        branch = self._git("rev-parse", "--abbrev-ref", "HEAD")
        self._git("update-ref", f"refs/remotes/origin/{branch}", self.head)
        code, out, err = self._run("note", "FL-1", "--did", "작성", "--next", "시험")
        self.assertEqual((code, out.strip()), (0, "인계 기록: FL-1"), err)
        self.assertIn(f"head={self.head[:7]} pushed=yes</p>", self._comments()[0])

    def test_new_branch_forked_from_a_pushed_branch_is_not_pushed(self) -> None:
        self._git("update-ref", "refs/remotes/origin/main", self.head)
        self._git("checkout", "--quiet", "-b", "feat/new")  # 올라간 커밋에서 갈라졌을 뿐 push하지 않았다
        code, out, err = self._run("note", "FL-1", "--did", "작성", "--next", "시험")
        self.assertEqual(code, 0, err)
        self.assertIn("경고: 미푸시 인계", out)
        self.assertIn("pushed=no</p>", self._comments()[0])

    def test_remote_that_is_not_the_upstream_does_not_count_as_pushed(self) -> None:
        self._git("checkout", "--quiet", "-b", "feat/up")
        self._git("update-ref", "refs/remotes/origin/feat/up", self.head)
        self._git("config", "branch.feat/up.remote", "origin")
        self._git("config", "branch.feat/up.merge", "refs/heads/feat/up")
        self._git(
            "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "--quiet", "--allow-empty", "-m", "n"
        )
        self._git("update-ref", "refs/remotes/backup/other", self._git("rev-parse", "HEAD"))  # 업스트림이 아닌 원격
        code, out, err = self._run("note", "FL-1", "--did", "작성", "--next", "시험")
        self.assertEqual(code, 0, err)
        self.assertIn("pushed=no</p>", self._comments()[0])
        self.assertIn("경고: 미푸시 인계", out)

    def test_upstream_decides_pushed(self) -> None:
        self._git("checkout", "--quiet", "-b", "feat/up")
        self._git("update-ref", "refs/remotes/origin/feat/up", self.head)
        self._git("config", "branch.feat/up.remote", "origin")
        self._git("config", "branch.feat/up.merge", "refs/heads/feat/up")
        code, out, err = self._run("note", "FL-1", "--did", "작성", "--next", "시험")
        self.assertEqual((code, out.strip()), (0, "인계 기록: FL-1"), err)
        self.assertIn("pushed=yes</p>", self._comments()[0])

    def _remote_with_main(self) -> None:
        """실제 원격(로컬 bare 저장소)을 두고 main을 올린 뒤, 그것을 업스트림으로 삼는 작업 브랜치를 만든다."""
        remote = self.repo.parent / "remote.git"
        subprocess.run(["git", "init", "--quiet", "--bare", str(remote)], check=True)
        self._git("remote", "set-url", "origin", str(remote))
        self._git("push", "--quiet", "origin", "HEAD:refs/heads/main")
        self._git("fetch", "--quiet", "origin")
        self._git("checkout", "--quiet", "-b", "feat/from-main", "--track", "origin/main")
        self.assertEqual(self._git("rev-parse", "--abbrev-ref", "@{u}"), "origin/main")

    def _commit(self) -> None:
        self._git(
            "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "--quiet", "--allow-empty", "-m", "n"
        )

    def test_branch_tracking_the_default_branch_is_not_pushed_right_after_forking(self) -> None:
        self._remote_with_main()  # HEAD가 origin/main과 같지만 이 브랜치는 올리지 않았다
        code, out, err = self._run("note", "FL-1", "--did", "작성", "--next", "시험")
        self.assertEqual(code, 0, err)
        self.assertIn("pushed=no</p>", self._comments()[0])
        self.assertIn("경고: 미푸시 인계", out)

    def test_push_by_the_same_name_without_dash_u_counts_even_when_upstream_is_the_default_branch(self) -> None:
        self._remote_with_main()
        self._commit()
        self._git("push", "--quiet", "origin", "feat/from-main")  # -u 없이: 업스트림은 계속 origin/main
        self.assertEqual(self._git("rev-parse", "--abbrev-ref", "@{u}"), "origin/main")
        code, out, err = self._run("note", "FL-1", "--did", "작성", "--next", "시험")
        self.assertEqual((code, out.strip()), (0, "인계 기록: FL-1"), err)
        self.assertIn("pushed=yes</p>", self._comments()[0])
        self._commit()  # 올린 뒤의 새 커밋은 다시 미푸시
        self.server.comments.clear()
        code, out, err = self._run("note", "FL-1", "--did", "작성", "--next", "시험")
        self.assertIn("pushed=no</p>", self._comments()[0])
        self.assertIn("경고: 미푸시 인계", out)

    def test_detached_head_counts_as_pushed_when_any_remote_tracking_branch_has_it(self) -> None:
        self._remote_with_main()
        self._git("checkout", "--quiet", "--detach")
        code, out, err = self._run("note", "FL-1", "--did", "작성", "--next", "시험")
        self.assertEqual((code, out.strip()), (0, "인계 기록: FL-1"), err)
        self.assertIn(f"branch=(detached) head={self.head[:7]} pushed=yes</p>", self._comments()[0])
        self._commit()
        self.server.comments.clear()
        _, out, _ = self._run("note", "FL-1", "--did", "작성", "--next", "시험")
        self.assertIn("pushed=no</p>", self._comments()[0])

    def test_unreadable_branch_name_is_unknown_not_detached(self) -> None:
        from ledger import cli

        real = cli._git_run

        def failing(path: Path, *args: str) -> Any:
            return None if args[:2] == ("rev-parse", "--abbrev-ref") else real(path, *args)

        with patch.object(cli, "_git_run", failing):
            code, out, err = self._run("note", "FL-1", "--did", "작성", "--next", "시험")
        self.assertEqual(code, 0, err)
        self.assertIn(f"branch=(unknown) head={self.head[:7]} pushed=unknown</p>", self._comments()[0])
        self.assertIn("경고: push 여부를 확인하지 못함", out)

    def test_unconfirmed_push_state_is_unknown_not_unpushed(self) -> None:
        from ledger import cli

        real = cli._git_run

        def failing(path: Path, *args: str) -> Any:
            return None if args and args[0] == "for-each-ref" else real(path, *args)

        with patch.object(cli, "_git_run", failing):
            code, out, err = self._run("note", "FL-1", "--did", "작성", "--next", "시험")
        self.assertEqual(code, 0, err)
        self.assertIn("pushed=unknown</p>", self._comments()[0])
        self.assertIn("경고: push 여부를 확인하지 못함", out)
        self.assertNotIn("미푸시", out)

    def test_note_in_a_repo_without_any_remote_keeps_the_single_line_and_does_not_warn(self) -> None:
        self._git("remote", "remove", "origin")
        code, out, err = self._run("note", "FL-1", "--did", "작성", "--next", "시험")
        self.assertEqual((code, out.strip()), (0, "인계 기록: FL-1"), err)
        self.assertEqual(self._comments()[0], "<p>[인계] did: 작성 / next: 시험</p>")

    def test_note_outside_git_keeps_the_single_line(self) -> None:
        self.repo = self.repo.parent / "plain"
        self.repo.mkdir()
        code, out, err = self._run("note", "FL-1", "--did", "작성", "--next", "시험")
        self.assertEqual((code, out.strip()), (0, "인계 기록: FL-1"), err)
        self.assertEqual(self._comments(), ["<p>[인계] did: 작성 / next: 시험</p>"])

    def test_comment_5xx_is_not_retried(self) -> None:
        # 항목 찾기(프로젝트 목록, 항목 목록)는 통과하고 그다음 댓글 생성만 실패한다.
        self.server.status_queue = [200, 200, 500]
        code, out, err = self._run("note", "FL-1", "--did", "a", "--next", "b")
        self.assertEqual(code, 2, err)
        self.assertEqual(out, "")
        self.assertIn("HTTP 500", err)
        self.assertEqual([r.method for r in self.server.requests], ["GET", "GET", "POST"])


URL_ID = "aB3kX9mP2q"
SHA_A = "a" * 64
SHA_B = "b" * 64


class _Docs:
    """고정 문서의 최신 판과 `[반영]` 기록을 돌려주는 시험용 DocWatch."""

    def __init__(self) -> None:
        self.versions: dict[str, tuple[int, str]] = {}
        self.stamps: set[tuple[str, str, str]] = set()
        self.fail = False
        self.calls: list[tuple[str, ...]] = []

    def latest(self, doc_id: str) -> tuple[int, str]:
        self.calls.append(("latest", doc_id))
        if self.fail:
            raise OutlineError("down")
        return self.versions[doc_id]

    def has_stamp(self, doc_id: str, commit: str, work_code: str) -> bool:
        self.calls.append(("has_stamp", doc_id, commit[:7], work_code))
        if self.fail:
            raise OutlineError("down")
        return (doc_id, commit[:7], work_code) in self.stamps


def _pin(revision: int, sha: str, url_id: str = URL_ID) -> str:
    return f"[문서] {url_id}@{revision} id=00000000-0000-0000-0000-000000000001 sha256={sha[:12]}"


class ProgressHeartbeatTest(unittest.TestCase):
    """`[진행]`은 점유를 늘리지만 `[인계]`를 가리지 않고, 옛 플러그인은 그 줄을 무시한다."""

    def setUp(self) -> None:
        self.t = _Tracker()
        self.w = PlaneTracker(self.t)

    def test_progress_record_extends_the_claim(self) -> None:
        self.t.assign(OTHER)
        self.t.add("[착수] beta 2026-11-26T11:00:00+00:00", NOW - timedelta(minutes=50))
        with self.assertRaisesRegex(work.WorkError, "점유 중.*50분 전.*--take"):
            work.start(self.w, "FL-1", "alpha", NOW)
        self.t.add(f"[진행] beta 문서 수정 {URL_ID}@5", NOW - timedelta(minutes=2))
        with self.assertRaisesRegex(work.WorkError, "점유 중: user-2 2분 전$"):
            work.start(self.w, "FL-1", "alpha", NOW, take=True)

    def test_progress_record_does_not_hide_the_handoff(self) -> None:
        work.start(self.w, "FL-1", "alpha", NOW)
        work.note(self.w, "FL-1", "작성", "시험", NOW)
        self.t.add(f"[진행] alpha 문서 수정 {URL_ID}@5", NOW + timedelta(minutes=3), actor=ME)
        with tempfile.TemporaryDirectory() as tmp:
            text = work.render_next(self.w, self.w.find_project("FL"), Repo.at(Path(tmp)), NOW)
        self.assertIn("did: 작성 / next: 시험", text)
        self.assertNotIn("문서 수정", text)

    def test_end_after_progress_record_still_ends_the_claim(self) -> None:
        work.start(self.w, "FL-1", "alpha", NOW)
        self.t.add(f"[진행] alpha 문서 수정 {URL_ID}@5", NOW + timedelta(minutes=1), actor=ME)
        self.t.now = NOW + timedelta(minutes=2)
        work.end(self.w, "FL-1", "pause", self.t.now, "", host="alpha")
        self.assertEqual(self.t.group(), "unstarted")
        self.assertEqual(work._active(work._records(self.w, self.w.find_item("FL-1"))), [])

    def _paused_by_other(self) -> None:
        """다른 사람이 착수했다가 `--pause`로 끝냈다. 담당자는 그대로 남는다."""
        self.t.assign(OTHER)
        start_id = self.t.add("[착수] beta 2026-11-26T11:00:00+00:00", NOW - timedelta(minutes=50), comment_id="s1")
        self.t.add(f"[종료] pause ref={start_id}", NOW - timedelta(minutes=40), comment_id="e1")

    def test_heartbeat_after_end_does_not_lock_a_new_start(self) -> None:
        for text in (
            f"[진행] beta 문서 수정 {URL_ID}@5",
            "[인계] did: a / next: b",
            "[검증] head=aaaaaaa exit=0 cmd=x",
        ):
            with self.subTest(text=text):
                self.setUp()
                self._paused_by_other()
                self.t.add(text, NOW - timedelta(minutes=2), actor=ME)
                self.assertEqual(work.start(self.w, "FL-1", "alpha", NOW), "착수: FL-1 (alpha)")
                self.assertEqual(self.t.item()["assignees"], [ME])

    def test_heartbeat_after_end_does_not_lock_take_either(self) -> None:
        self._paused_by_other()
        self.t.add(f"[진행] beta 문서 수정 {URL_ID}@5", NOW - timedelta(minutes=2), actor=ME)
        self.assertEqual(work.start(self.w, "FL-1", "alpha", NOW, take=True), "착수: FL-1 (alpha)")

    def test_heartbeat_without_any_start_needs_take_but_does_not_lock(self) -> None:
        self.t.assign(OTHER)
        self.t.add(f"[진행] beta 문서 수정 {URL_ID}@5", NOW - timedelta(minutes=2))
        with self.assertRaisesRegex(work.WorkError, "점유 중: user-2 작업 기록 없음.*--take"):
            work.start(self.w, "FL-1", "alpha", NOW)
        self.assertEqual(self.t.writes(), [])
        self.assertEqual(work.start(self.w, "FL-1", "alpha", NOW, take=True), "착수: FL-1 (alpha)")

    def test_heartbeat_with_an_active_start_still_extends_the_claim(self) -> None:
        self.t.assign(OTHER)
        self.t.add("[착수] beta 2026-11-26T11:00:00+00:00", NOW - timedelta(minutes=50))
        self.t.add(f"[진행] beta 문서 수정 {URL_ID}@5", NOW - timedelta(minutes=2))
        with self.assertRaisesRegex(work.WorkError, "점유 중: user-2 2분 전$"):
            work.start(self.w, "FL-1", "alpha", NOW, take=True)

    def test_old_plugin_pattern_ignores_the_progress_record(self) -> None:
        old = re.compile(r"\[(착수 취소|착수|인계|검증|종료)\] (.*)")
        self.assertIsNone(old.fullmatch(f"[진행] alpha 문서 수정 {URL_ID}@5"))
        self.assertIsNotNone(work._RECORD_RE.fullmatch(f"[진행] alpha 문서 수정 {URL_ID}@5"))


class HandoffGitStateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.t = _Tracker()
        self.w = PlaneTracker(self.t)

    def test_second_line_records_branch_head_and_push_state(self) -> None:
        out = work.note(self.w, "FL-1", "작성", "시험", NOW, work.GitState("feat/x", HEAD, True))
        self.assertEqual(out, "인계 기록: FL-1")
        self.assertEqual(self.t.lines(), ["[인계] did: 작성 / next: 시험"])  # lines()는 첫 문단만 읽는다
        html_ = self.t.list_comments(self.t.project_id, self.t.item_id)[0]["comment_html"]
        self.assertIn("<p>branch=feat/x head=aaaaaaa pushed=yes</p>", html_)

    def test_unpushed_head_warns(self) -> None:
        out = work.note(self.w, "FL-1", "작성", "시험", NOW, work.GitState("feat/x", HEAD, False))
        first, warning = out.splitlines()
        self.assertEqual(first, "인계 기록: FL-1")
        self.assertTrue(warning.startswith("경고: 미푸시 인계"), warning)
        self.assertIn("aaaaaaa", warning)
        html_ = self.t.list_comments(self.t.project_id, self.t.item_id)[0]["comment_html"]
        self.assertIn("pushed=no", html_)

    def test_without_git_state_the_note_is_the_old_single_line(self) -> None:
        self.assertEqual(work.note(self.w, "FL-1", "작성", "시험", NOW), "인계 기록: FL-1")
        html_ = self.t.list_comments(self.t.project_id, self.t.item_id)[0]["comment_html"]
        self.assertNotIn("branch=", html_)

    def test_branch_with_a_secret_like_value_is_refused(self) -> None:
        with self.assertRaises(SecretFound):
            work.note(
                self.w,
                "FL-1",
                "작성",
                "시험",
                NOW,
                work.GitState("feat/" + ".".join(["10", "0", "0", "5"]), HEAD, True),
            )
        self.assertEqual(self.t.writes(), [])


class PinnedDocWarningTest(unittest.TestCase):
    """D8: 고정한 문서 본문이 바뀌면 알리고(막지 않는다), 같은 본문이면 알리지 않는다."""

    def setUp(self) -> None:
        self.t = _Tracker()
        self.w = PlaneTracker(self.t)
        self.docs = _Docs()
        work.start(self.w, "FL-1", "alpha", NOW)
        self.t.add(_pin(5, SHA_A), NOW + timedelta(minutes=1), actor=ME)

    def _verify(self) -> str:
        return work.verify(self.w, "FL-1", "pytest", 0, HEAD, NOW + timedelta(minutes=2), docs=self.docs)

    def _next(self) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            return work.render_next(
                self.w, self.w.find_project("FL"), Repo.at(Path(tmp)), NOW + timedelta(minutes=2), docs=self.docs
            )

    def test_changed_body_warns_on_verify_next_and_end(self) -> None:
        self.docs.versions[URL_ID] = (6, SHA_B)
        self.docs.stamps.add((URL_ID, "aaaaaaa", "FL-1"))
        warning = f"경고: 고정 문서 변경됨: {URL_ID}@5 → 최신 @6"
        self.assertIn(warning, self._verify().splitlines())
        self.assertIn(f"문서: {URL_ID}@5(변경됨 → @6)", self._next())
        out = work.end(
            self.w, "FL-1", "done", NOW + timedelta(minutes=3), HEAD, host="alpha", result="완료", docs=self.docs
        )
        self.assertEqual(out.splitlines(), ["종료: FL-1 (done)", warning])
        self.assertEqual(self.t.group(), "completed")  # 경고는 종료를 막지 않는다

    def test_next_shows_hub_document_title_when_known(self) -> None:
        """허브 DB가 아는 문서는 제목을 곁들이고, 모르면 지금 표기 그대로다."""
        self.docs.versions[URL_ID] = (6, SHA_B)
        with tempfile.TemporaryDirectory() as tmp:
            text = work.render_next(
                self.w,
                self.w.find_project("FL"),
                Repo.at(Path(tmp)),
                NOW + timedelta(minutes=2),
                docs=self.docs,
                doc_titles={URL_ID: "설계 문서", "other00000x": "다른 문서"},
            )
        self.assertIn(f"문서: {URL_ID}@5 설계 문서(변경됨 → @6)", text)
        self.assertNotIn("다른 문서", text)
        self.assertIn(f"문서: {URL_ID}@5(변경됨 → @6)", self._next())  # 제목이 없으면 그대로

    def test_same_body_with_newer_revision_is_silent(self) -> None:
        self.docs.versions[URL_ID] = (6, SHA_A)  # 제목 변경 등으로 revision만 올랐다
        self.docs.stamps.add((URL_ID, "aaaaaaa", "FL-1"))
        self.assertEqual(self._verify(), "검증 기록: FL-1 head=aaaaaaa exit=0")
        self.assertIn(f"문서: {URL_ID}@5", self._next())
        self.assertNotIn("변경됨", self._next())
        out = work.end(
            self.w, "FL-1", "done", NOW + timedelta(minutes=3), HEAD, host="alpha", result="완료", docs=self.docs
        )
        self.assertEqual(out, "종료: FL-1 (done)")

    def test_warning_needs_both_a_newer_revision_and_a_different_body(self) -> None:
        cases = {
            (5, SHA_A): False,  # 같은 판
            (5, SHA_B): False,  # revision이 같으면 본문이 달라 보여도 최신 판이 아니다
            (4, SHA_B): False,  # 더 낮은 revision
            (6, SHA_A): False,  # 본문 같음
            (6, SHA_B): True,
        }
        for version, warns in cases.items():
            with self.subTest(version=version):
                self.docs.versions[URL_ID] = version
                self.assertEqual("경고: 고정 문서 변경됨" in self._verify(), warns)
                self.assertEqual("변경됨" in self._next(), warns)

    def test_next_marks_documents_that_could_not_be_checked(self) -> None:
        self.docs.fail = True
        text = self._next()
        self.assertIn(f"문서: {URL_ID}@5(확인 실패)", text)
        self.docs.fail = False
        self.docs.versions[URL_ID] = (5, SHA_A)
        self.assertIn(f"문서: {URL_ID}@5", self._next())
        self.assertNotIn("확인 실패", self._next())

    def test_latest_pin_of_a_document_wins(self) -> None:
        self.t.add(_pin(6, SHA_B), NOW + timedelta(minutes=2), actor=ME)
        self.docs.versions[URL_ID] = (6, SHA_B)
        self.assertNotIn("경고", self._verify())

    def test_unreachable_docs_only_warn(self) -> None:
        self.docs.fail = True
        out = self._verify()
        self.assertIn(f"경고: 고정 문서를 확인하지 못함: {URL_ID}", out)
        self.assertEqual(len(self.t.list_comments(self.t.project_id, self.t.item_id)), 3)  # 검증 기록은 남았다

    def test_without_docs_nothing_is_read_or_warned(self) -> None:
        self.t.calls.clear()
        out = work.verify(self.w, "FL-1", "pytest", 0, HEAD, NOW + timedelta(minutes=2))
        self.assertEqual(out, "검증 기록: FL-1 head=aaaaaaa exit=0")
        self.assertNotIn("list_comments", [c[0] for c in self.t.calls])
        self.assertEqual(self.docs.calls, [])

    def test_pin_comment_must_have_the_exact_form(self) -> None:
        for odd in (
            "[문서] short@5 id=x sha256=" + "a" * 12,
            f"[문서] {URL_ID}@0 id=x sha256={'a' * 12}",
            "[문서] 잡담",
        ):
            self.t.add(odd, NOW + timedelta(minutes=2), actor=ME)
        self.docs.versions[URL_ID] = (5, SHA_A)
        self.assertEqual(len(work._pins(self.w.list_comments(self.w.find_item("FL-1")))), 1)


class DocStampWarningTest(unittest.TestCase):
    def setUp(self) -> None:
        self.t = _Tracker()
        self.w = PlaneTracker(self.t)
        self.docs = _Docs()
        self.docs.versions[URL_ID] = (5, SHA_A)
        work.start(self.w, "FL-1", "alpha", NOW)
        self.t.add(_pin(5, SHA_A), NOW + timedelta(minutes=1), actor=ME)

    def _done(self) -> str:
        return work.end(
            self.w,
            "FL-1",
            "done",
            NOW + timedelta(minutes=3),
            HEAD,
            host="alpha",
            result="완료",
            unverified="사유",
            docs=self.docs,
        )

    def test_missing_stamp_warns_with_the_command_to_run(self) -> None:
        out = self._done()
        first, warning = out.splitlines()
        self.assertEqual(first, "종료: FL-1 (done)")
        self.assertEqual(
            warning, f"경고: 문서 반영 기록 없음: {URL_ID} — ledger doc stamp {URL_ID} --commit aaaaaaa --work FL-1"
        )
        self.assertEqual(self.t.group(), "completed")

    def test_stamped_document_is_silent(self) -> None:
        self.docs.stamps.add((URL_ID, "aaaaaaa", "FL-1"))
        self.assertEqual(self._done(), "종료: FL-1 (done)")

    def test_an_unreachable_document_is_reported_once_on_end(self) -> None:
        self.docs.fail = True
        out = self._done()
        self.assertEqual(
            out.splitlines(), ["종료: FL-1 (done)", f"경고: 고정 문서를 확인하지 못함: {URL_ID}"]
        )  # `[반영]` 확인 실패 경고가 겹치지 않는다
        self.assertEqual([c for c in self.docs.calls if c[0] == "has_stamp"], [])
        self.assertEqual(self.t.group(), "completed")

    def test_only_done_checks_the_stamp(self) -> None:
        out = work.end(self.w, "FL-1", "pause", NOW + timedelta(minutes=3), "", host="alpha", docs=self.docs)
        self.assertEqual(out, "종료: FL-1 (pause)")
        self.assertNotIn("has_stamp", [c[0] for c in self.docs.calls])

    def test_items_without_a_pinned_document_never_ask_the_docs(self) -> None:
        t = _Tracker()
        w = PlaneTracker(t)
        work.start(w, "FL-1", "alpha", NOW)
        out = work.end(
            w,
            "FL-1",
            "done",
            NOW + timedelta(minutes=1),
            HEAD,
            host="alpha",
            result="x",
            unverified="y",
            docs=self.docs,
        )
        self.assertEqual(out, "종료: FL-1 (done)")
        self.assertEqual(self.docs.calls, [])


class OutlineDocWatchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeOutline()
        self.client = OutlineClient(
            "https://outline.example.com", TOKEN, opener=FakeOpener(self.fake), sleep=lambda _: None
        )
        self.watch = OutlineDocWatch(self.client)
        self.doc = self.fake.add_doc("설계", "본문")

    def test_latest_is_the_current_revision_and_full_sha(self) -> None:
        from ledger.outline import text_sha256

        revision, sha = self.watch.latest(str(self.doc["urlId"]))
        self.assertEqual((revision, sha), (self.doc["revision"], text_sha256("본문")))

    def test_has_stamp_matches_what_doc_stamp_writes(self) -> None:
        url_id = str(self.doc["urlId"])
        merge = "c" * 40
        self.assertFalse(self.watch.has_stamp(url_id, merge, "FL-1"))
        OutlineDocuments(self.client, COLLECTION_NAME).stamp(url_id, merge, "FL-1")
        self.assertTrue(self.watch.has_stamp(url_id, merge, "FL-1"))
        self.assertTrue(self.watch.has_stamp(url_id, merge[:7].upper(), "FL-1"))
        self.assertFalse(self.watch.has_stamp(url_id, merge, "FL-2"))  # 다른 작업
        self.assertFalse(self.watch.has_stamp(url_id, "d" * 40, "FL-1"))  # 다른 커밋

    def test_one_document_is_read_once_for_latest_and_stamp(self) -> None:
        url_id = str(self.doc["urlId"])
        self.watch.latest(url_id)
        self.watch.has_stamp(url_id, "c" * 40, "FL-1")
        self.assertEqual(len(self.fake.calls("documents.info")), 1)
        self.assertEqual(len(self.fake.calls("comments.list")), 1)

    def test_unknown_document_raises_a_service_error(self) -> None:
        with self.assertRaises(OutlineError):
            self.watch.latest("zzzzzzzzzz")

    def test_plane_documents_have_no_watch(self) -> None:
        from types import SimpleNamespace

        self.assertIsNone(make_doc_watch(SimpleNamespace(docs="plane"), {}))  # type: ignore[arg-type]


class PrerequisiteAndPriorityTest(unittest.TestCase):
    """선행(본문 `차단:` + 관계 API `blocked_by`)과 `priority`로 작업을 고른다."""

    def setUp(self) -> None:
        self.t = _Tracker()
        self.t.update_item(self.t.project_id, self.t.item_id, {"state": self._state("completed")})
        self.w = PlaneTracker(self.t)

    def _state(self, group: str) -> str:
        return f"{self.t.project_id}-state-{group}"

    def _item(self, name: str, group: str = "unstarted", priority: str = "", body: str = "") -> str:
        item = self.t.create_item(self.t.project_id, name, body, [], state=self._state(group))
        if priority:
            self.t._stored_item(self.t.project_id, item["id"])["priority"] = priority
        return str(item["id"])

    def _next(self, limit: int = 1500) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            text = work.render_next(self.w, self.w.find_project("FL"), Repo.at(Path(tmp)), NOW, limit=limit)
        return [line for line in text.splitlines() if line.startswith("- ")]

    def test_priority_orders_and_labels_the_candidates(self) -> None:
        self._item("보통")
        self._item("낮음", priority="low")
        self._item("급함", priority="urgent")
        self._item("높음", priority="high")
        self.assertEqual(
            self._next(),
            [
                "- FL-4 급함 · 우선순위: urgent",
                "- FL-5 높음 · 우선순위: high",
                "- FL-3 낮음 · 우선순위: low",
                "- FL-2 보통",
            ],
        )

    def test_started_items_show_priority_too(self) -> None:
        self._item("점유", group="started", priority="high")
        self.assertEqual(self._next(), ["- FL-2 점유 · 우선순위: high · 담당: 없음 · 인계: 없음"])

    def test_relation_blocked_by_hides_an_unfinished_prerequisite_item(self) -> None:
        open_ = self._item("진행", group="started")
        blocked = self._item("막힘")
        self._item("자유")
        self.t.add_relation(self.t.project_id, blocked, "blocked_by", open_)
        self.assertEqual(self._next(), ["- FL-2 진행 · 담당: 없음 · 인계: 없음", "- FL-4 자유"])
        self.t.update_item(self.t.project_id, open_, {"state": self._state("completed")})
        self.assertEqual(self._next(), ["- FL-3 막힘", "- FL-4 자유"])

    def test_relation_failure_falls_back_to_body_blockers(self) -> None:
        open_ = self._item("진행", group="started")
        self._item("본문 막힘", body="<h2>선행</h2><p>차단: FL-2</p>")
        relation_only = self._item("관계만")
        self.t.add_relation(self.t.project_id, relation_only, "blocked_by", open_)
        self.t.fail_on["list_relations"] = PlaneUnavailable("HTTP 404")
        shown = self._next()
        self.assertIn("- FL-4 관계만", shown)  # 관계를 읽지 못하면 관계 선행은 판정에 쓰지 못한다
        self.assertFalse([line for line in shown if "본문 막힘" in line])  # 본문 `차단:`은 그대로 적용된다
        self.assertEqual(len([c for c in self.t.calls if c[0] == "list_relations"]), 1)

    def test_next_looks_up_relations_for_the_top_candidates_only(self) -> None:
        for n in range(work.RELATION_LOOKUPS + 4):
            self._item(f"후보{n}")
        self.t.calls.clear()
        self.assertEqual(len(self._next()), work.RELATION_LOOKUPS + 4)
        self.assertEqual(len([c for c in self.t.calls if c[0] == "list_relations"]), work.RELATION_LOOKUPS)

    def test_relation_lookups_with_blockers_reuse_states_and_listed_items(self) -> None:
        done = [self._item(f"선행{n}", group="completed") for n in range(2)]
        for n in range(work.RELATION_LOOKUPS + 2):
            item = self._item(f"후보{n}")
            for blocker in done:
                self.t.add_relation(self.t.project_id, item, "blocked_by", blocker)
        self.t.calls.clear()
        self.assertEqual(len(self._next()), work.RELATION_LOOKUPS + 2)
        names = [c[0] for c in self.t.calls]
        self.assertEqual(names.count("list_relations"), work.RELATION_LOOKUPS)
        self.assertEqual(names.count("list_states"), 1)  # 목록을 읽을 때 받은 상태를 다시 쓴다
        self.assertEqual(names.count("get_item"), 0)  # 목록으로 이미 읽은 선행은 다시 읽지 않는다
        self.assertEqual(names.count("list_items"), 1)

    def test_start_warns_about_unfinished_prerequisites_but_starts(self) -> None:
        open_ = self._item("진행", group="started")
        done = self._item("완료", group="completed")
        target = self._item("대상", body="<h2>선행</h2><p>차단: FL-3</p>")
        self.t.add_relation(self.t.project_id, target, "blocked_by", open_)
        self.t.add_relation(self.t.project_id, target, "blocked_by", done)
        out = work.start(self.w, "FL-4", "alpha", NOW)
        first, warning = out.splitlines()
        self.assertEqual(first, "착수: FL-4 (alpha)")
        self.assertEqual(warning, "경고: 선행 작업이 끝나지 않음: FL-2(started)")
        self.assertEqual(self.t._stored_item(self.t.project_id, target)["assignees"], [ME])

    def test_prerequisite_finished_through_this_tracker_is_not_reported_as_unfinished(self) -> None:
        self._item("선행")
        self._item("후행", body="<h2>선행</h2><p>차단: FL-2</p>")
        self._next()  # 같은 PlaneTracker가 항목 목록을 읽어 둔다
        work.start(self.w, "FL-2", "alpha", NOW)
        work.end(self.w, "FL-2", "done", NOW + timedelta(minutes=1), HEAD, host="alpha", result="x", unverified="y")
        out = work.start(self.w, "FL-3", "alpha", NOW + timedelta(minutes=2))
        self.assertEqual(out, "착수: FL-3 (alpha)")  # 낡은 캐시가 `FL-2(started)`를 경고하면 안 된다

    def test_start_without_prerequisites_is_unchanged(self) -> None:
        free = self._item("자유")
        self.assertEqual(work.start(self.w, "FL-2", "alpha", NOW), "착수: FL-2 (alpha)")
        self.assertEqual(self.t._stored_item(self.t.project_id, free)["assignees"], [ME])


class DocsCliTest(unittest.TestCase):
    """`docs: outline` 저장소에서 `work`가 고정 문서 경고를 실제 CLI 경로로 낸다."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "app"
        (self.repo / ".ledger").mkdir(parents=True)
        self.config = (
            "method_version: 1\n"
            "plane:\n  workspace: forge\n  projects:\n    - key: FL\n      title: 앱\n      default: true\n"
            f"docs: outline\noutline:\n  collection: {COLLECTION_NAME}\n"
        )
        (self.repo / ".ledger" / "ledger.yml").write_text(self.config, encoding="utf-8")
        subprocess.run(["git", "init", "--quiet"], cwd=self.repo, check=True)
        identity = ("-c", "user.name=tester", "-c", "user.email=tester@example.com")
        subprocess.run(
            ["git", *identity, "commit", "--quiet", "--allow-empty", "-m", "init"], cwd=self.repo, check=True
        )
        self.head = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=self.repo, capture_output=True, text=True, check=True
        ).stdout.strip()
        self.plane = FakePlaneServer()
        self.addCleanup(self.plane.close)
        self.plane.projects["p1"] = {"id": "p1", "identifier": "FL", "name": "app"}
        self.plane.states["p1"] = [
            {"id": f"state-{group}", "group": group}
            for group in ("backlog", "unstarted", "started", "completed", "cancelled")
        ]
        self.plane.items["p1"] = {
            "i1": {"id": "i1", "sequence_id": 1, "assignees": [], "labels": [], "updated_at": "2026-11-23T00:00:00Z"}
        }
        self.outline = FakeOutline()
        self.outline_server = FakeOutlineServer(self.outline)
        self.addCleanup(self.outline_server.close)
        self.doc = self.outline.add_doc("설계", "본문")
        self.env = {
            "FORGE_LEDGER_PLANE_URL": self.plane.base_url,
            "FORGE_LEDGER_PLANE_WORKSPACE": "forge",
            "FORGE_LEDGER_PLANE_TOKEN": "plane_api_" + "0" * 32,
            "FORGE_LEDGER_OUTLINE_URL": self.outline_server.base_url,
            "FORGE_LEDGER_OUTLINE_TOKEN": TOKEN,
            "FORGE_LEDGER_STATE_DIR": str(Path(tmp.name) / "state"),
        }
        pin = f"[문서] {self.doc['urlId']}@1 id={self.doc['id']} sha256={'0' * 12}"
        self.plane.comments["i1"] = [
            {"id": "c0", "comment_html": f"<p>{pin}</p>", "created_at": "2026-11-23T00:00:00Z", "actor": "u"}
        ]
        host = patch("ledger.work.socket.gethostname", return_value="alpha.local")
        host.start()
        self.addCleanup(host.stop)

    def _run(self, *args: str, env: Any = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main([*args, "--repo", str(self.repo)], env=self.env if env is None else env)
        return code, out.getvalue(), err.getvalue()

    def test_verify_warns_about_a_changed_pinned_document_through_the_cli(self) -> None:
        code, out, err = self._run("work", "verify", "FL-1", "--cmd", "pytest", "--exit", "0")
        self.assertEqual(code, 0, err)
        self.assertIn(f"경고: 고정 문서 변경됨: {self.doc['urlId']}@1 → 최신 @{self.doc['revision']}", out)

    def test_next_marks_a_changed_pinned_document(self) -> None:
        self.plane.items["p1"]["i1"]["state"] = "state-started"
        code, out, err = self._run("next")
        self.assertEqual(code, 0, err)
        self.assertIn(f"문서: {self.doc['urlId']}@1(변경됨 → @{self.doc['revision']})", out)

    def test_missing_outline_settings_only_warn_and_the_record_is_still_written(self) -> None:
        env = {k: v for k, v in self.env.items() if "OUTLINE" not in k}
        code, out, err = self._run("work", "verify", "FL-1", "--cmd", "pytest", "--exit", "0", env=env)
        self.assertEqual(code, 0, err)
        self.assertIn("경고: 문서 확인을 건너뜀", err)
        self.assertNotIn("경고: 고정 문서", out)
        self.assertEqual(len(self.plane.comments["i1"]), 2)  # 검증 기록은 남았다
        self.assertEqual(self.outline.requests, [])

    def test_plane_docs_repository_never_touches_outline(self) -> None:
        (self.repo / ".ledger" / "ledger.yml").write_text(self.config.split("docs: outline")[0], encoding="utf-8")
        code, out, err = self._run("work", "verify", "FL-1", "--cmd", "pytest", "--exit", "0")
        self.assertEqual(code, 0, err)
        self.assertNotIn("경고", out + err)
        self.assertEqual(self.outline.requests, [])


class NextTest(unittest.TestCase):
    def test_next_reserves_complete_search_line(self) -> None:
        from ledger.flows import Repo
        from ledger.profiles import Instructions
        from ledger.records import AgentMemoryStore, RepoLedgerStore

        t = _Tracker()
        tracker = PlaneTracker(t)
        project = tracker.find_project("FL")
        hint = "찾기 " + "가" * 400
        store = AgentMemoryStore("example-memory", Instructions(record=("save",), search=hint))
        for n in range(40):
            t.create_item(t.project_id, "작업" + str(n) + "가" * 80, "", [], state=t.project_id + "-state-unstarted")
        out = work.render_next(tracker, project, store, NOW)
        self.assertEqual(out.splitlines().count(hint), 1)
        self.assertNotIn("최근 사실", out)
        self.assertLessEqual(len(out), 1500)
        self.assertEqual(work.render_next(tracker, project, store, NOW, limit=1), hint)
        empty = PlaneTracker(_Tracker())
        self.assertEqual(work.render_next(empty, empty.find_project("FL"), store, NOW).splitlines().count(hint), 1)
        with tempfile.TemporaryDirectory() as tmp:
            legacy_repo = Repo.at(Path(tmp))
            legacy_text = work.render_next(tracker, project, RepoLedgerStore(legacy_repo.root), NOW)
            self.assertEqual(work.render_next(tracker, project, repo=legacy_repo, now=NOW), legacy_text)

    def test_no_default_project_does_not_query_tracker(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import Mock
        from ledger import flows
        from ledger.config import PlaneProject

        tracker = Mock()
        settings = SimpleNamespace(projects=(PlaneProject("FL", "프로젝트", False),))
        with self.assertRaises(flows.FlowError) as error:
            flows.project_from_settings(settings, tracker)
        self.assertEqual(str(error.exception), "기본 프로젝트가 설정되지 않음")
        tracker.find_project.assert_not_called()

    def test_next_matches_old_output_on_real_fixtures(self) -> None:
        from ledger.flows import Repo

        snapshot, expected = require_fixture(self, "work_comments")
        tracker = PlaneTracker(ReplayPlane(snapshot))
        project = tracker.find_project(snapshot["projects"][0]["identifier"])
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(
                work.render_next(tracker, project, Repo.at(Path(tmp)), NOW, limit=100000), expected["next_text"]
            )

    def test_synthetic_fixture_blocked_next(self) -> None:
        from ledger.flows import Repo

        snapshot, expected = require_synthetic_fixture("blocked_items")
        tracker = PlaneTracker(ReplayPlane(snapshot))
        project = tracker.find_project(snapshot["projects"][0]["identifier"])
        blocked = [a for a in tracker.list_active_items(project) if a.kind == "unstarted" and a.blockers is not None]
        self.assertGreaterEqual(len(blocked), 1)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(
                work.render_next(tracker, project, Repo.at(Path(tmp)), NOW, limit=100000), expected["next_text"]
            )

    def test_default_project_not_found_message(self) -> None:
        from ledger import flows
        from ledger.config import LedgerConfig, PlaneProject, save_config

        with tempfile.TemporaryDirectory() as tmp:
            repo = flows.Repo.at(Path(tmp))
            save_config(
                LedgerConfig(
                    method_version=1,
                    workspace="forge",
                    projects=[PlaneProject(key="FL", title="프로젝트", default=True)],
                ),
                repo.root / ".ledger/ledger.yml",
            )
            with self.assertRaisesRegex(flows.FlowError, "Plane 프로젝트 없음: FL"):
                flows.default_project(repo, PlaneTracker(FakePlane()))

    def test_next_code_can_be_used_to_start_the_item(self) -> None:
        from ledger.flows import Repo

        t = _Tracker()
        w = PlaneTracker(t)
        t.update_item(t.project_id, t.item_id, {"state": t.project_id + "-state-unstarted"})
        with tempfile.TemporaryDirectory() as tmp:
            text = work.render_next(w, w.find_project("FL"), Repo.at(Path(tmp)), NOW)
        code = next(line.split()[1] for line in text.splitlines() if line.startswith("- "))
        self.assertEqual(code, "FL-1")
        self.assertIn("FL-1", work.start(PlaneTracker(t), code, "alpha", NOW))

    def test_next_sections_and_limit(self) -> None:
        from ledger.flows import Repo
        from ledger.history import HistoryEntry, append_entry

        t = _Tracker()
        w = PlaneTracker(t)
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo.at(Path(tmp))
            for n in range(30):
                t.create_item(
                    t.project_id, "작업" + str(n) + "가" * 70, "", [], state=t.project_id + "-state-unstarted"
                )
            append_entry(
                repo.root / ".ledger/history.md", HistoryEntry("2026-11-25", "decision", "D1", "FL", "최근", "")
            )
            append_entry(
                repo.root / ".ledger/history.md", HistoryEntry("2020-01-01", "decision", "D2", "FL", "과거", "")
            )
            text = work.render_next(w, w.find_project("FL"), repo, NOW)
            self.assertLessEqual(len(text), 1500)
            self.assertIn("외 ", text)
            self.assertIn("작업0", text)
            self.assertLess(text.index("점유 중"), text.index("착수 가능"))
            self.assertLess(text.index("착수 가능"), text.index("최근 결정"))
            self.assertLess(text.index("최근 결정"), text.index("최근 사실"))
            self.assertLess(text.index("D1"), text.index("D2"))

    def test_same_day_recent_entries_use_reverse_file_order(self) -> None:
        from ledger.facts import Fact, upsert_fact
        from ledger.flows import Repo
        from ledger.history import HistoryEntry, append_entry

        t = _Tracker()
        w = PlaneTracker(t)
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo.at(Path(tmp))
            for n in range(1, 6):
                append_entry(
                    repo.root / ".ledger/history.md", HistoryEntry("2026-11-25", "decision", f"D{n}", "FL", "결정", "")
                )
                upsert_fact(repo.root / ".ledger/facts.md", Fact(f"F{n}", "Active", "2026-11-25", "사실", ""))
            text = work.render_next(w, w.find_project("FL"), repo, NOW)
        for prefix in ("D", "F"):
            self.assertLess(text.index(prefix + "5"), text.index(prefix + "4"))
            self.assertLess(text.index(prefix + "4"), text.index(prefix + "3"))
            self.assertNotIn(prefix + "1 ", text)
            self.assertNotIn(prefix + "2 ", text)

    def test_small_limits_keep_complete_sections(self) -> None:
        from ledger.facts import Fact, upsert_fact
        from ledger.flows import Repo
        from ledger.history import HistoryEntry, append_entry

        t = _Tracker()
        w = PlaneTracker(t)
        work.start(PlaneTracker(t), "FL-1", "alpha", NOW)
        work.note(PlaneTracker(t), "FL-1", "가" * 100, "나" * 100, NOW)
        t.create_item(t.project_id, "작업" * 40, "", [], state=t.project_id + "-state-unstarted")
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo.at(Path(tmp))
            append_entry(
                repo.root / ".ledger/history.md", HistoryEntry("2026-11-25", "decision", "D1", "FL", "제목" * 50, "")
            )
            upsert_fact(repo.root / ".ledger/facts.md", Fact("F1", "Active", "2026-11-25", "사실" * 50, ""))
            for limit in (60, 120, 200):
                text = work.render_next(w, w.find_project("FL"), repo, NOW, limit=limit)
                self.assertLessEqual(len(text), limit)
                self.assertTrue(text.endswith("건"), repr(text))
                self.assertIn("최근 사실\n… 외 1건", text)
            for limit in range(0, 60):
                text = work.render_next(w, w.find_project("FL"), repo, NOW, limit=limit)
                self.assertLessEqual(len(text), limit)
                self.assertTrue(not text or text.endswith("건"), repr(text))

    def test_claim_handoff_and_planned_filters(self) -> None:
        from ledger.flows import Repo

        t = _Tracker()
        w = PlaneTracker(t)
        work.start(PlaneTracker(t), "FL-1", "alpha", NOW)
        work.note(PlaneTracker(t), "FL-1", "완료", "다음", NOW)
        old = t.create_item(t.project_id, "부모", "", [], state=t.project_id + "-state-unstarted")
        t.create_item(t.project_id, "자식", "", [], parent=old["id"], state=t.project_id + "-state-unstarted")
        blocked = t.create_label(t.project_id, "blocked", "#000000")
        t.create_item(t.project_id, "차단항목", "", [blocked["id"]], state=t.project_id + "-state-unstarted")
        with tempfile.TemporaryDirectory() as tmp:
            text = work.render_next(w, w.find_project("FL"), Repo.at(Path(tmp)), NOW)
        self.assertIn("담당: user-1", text)
        self.assertIn("did: 완료 / next: 다음", text)
        self.assertIn("자식", text)
        self.assertNotIn("부모", text)
        self.assertNotIn("차단항목", text)

    def test_fact_cli_needs_no_plane_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            with redirect_stdout(out):
                code = main(["fact", "add", "사실", "--ref", "출처", "--repo", tmp], env=state_env(Path(tmp)))
            self.assertEqual(code, 0)
            self.assertEqual(out.getvalue(), "F1\n")

    def test_empty_fact_and_multiline_ref_compatibility(self) -> None:
        from ledger.facts import Fact, upsert_fact
        from ledger.flows import Repo

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = Repo.at(root / "actual")
            with self.assertRaisesRegex(work.WorkError, "^값이 필요함: 내용$"):
                work.fact_add(repo, "", "", NOW.date())
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = main(["fact", "add", "", "--ref", "", "--repo", str(repo.root)], env=state_env(root))
            self.assertEqual((rc, out.getvalue(), err.getvalue()), (1, "", "값이 필요함: 내용\n"))
            self.assertEqual(work.fact_add(repo, "첫째\n둘째", "근거1\n근거2", NOW.date()), "F1")
            legacy = root / "legacy" / ".ledger" / "facts.md"
            upsert_fact(legacy, Fact("F1", "Active", NOW.date().isoformat(), "첫째 둘째", "근거1\n근거2"))
            self.assertEqual((repo.root / ".ledger/facts.md").read_bytes(), legacy.read_bytes())

    def test_fact_add_next_id_and_exposure(self) -> None:
        from ledger.facts import Fact, parse_facts, upsert_fact
        from ledger.flows import Repo

        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo.at(Path(tmp))
            path = repo.root / ".ledger/facts.md"
            for n in range(1, 34):
                upsert_fact(path, Fact(f"F{n}", "Active", "2026-11-25", "사실", ""))
            self.assertEqual(work.fact_add(repo, "새 사실", "근거", NOW.date()), "F34")
            self.assertEqual(parse_facts(path.read_text(encoding="utf-8"))[-1].text, "새 사실")
            with self.assertRaises(SecretFound):
                work.fact_add(repo, "/home/" + "someone", "", NOW.date())


if __name__ == "__main__":
    unittest.main()
