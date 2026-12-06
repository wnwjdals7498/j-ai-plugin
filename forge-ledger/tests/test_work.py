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
from ledger.flows import SecretFound
from ledger.plane import PlaneUnavailable
from ledger.plane_tracker import PlaneTracker
from tests.fakes import FakePlane, FakePlaneServer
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
        for text in ("[인계] did: a / next: b", "[검증] head=aaaaaaa exit=0 cmd=x"):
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

    def test_comment_5xx_is_not_retried(self) -> None:
        # 항목 찾기(프로젝트 목록, 항목 목록)는 통과하고 그다음 댓글 생성만 실패한다.
        self.server.status_queue = [200, 200, 500]
        code, out, err = self._run("note", "FL-1", "--did", "a", "--next", "b")
        self.assertEqual(code, 2, err)
        self.assertEqual(out, "")
        self.assertIn("HTTP 500", err)
        self.assertEqual([r.method for r in self.server.requests], ["GET", "GET", "POST"])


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
