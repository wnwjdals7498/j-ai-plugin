import io
import tempfile
from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path
from typing import Optional, Protocol, Sequence

from ledger import work
from ledger.cli import main
from ledger.adapters import ItemChange, ProjectInfo, StateKind, WorkTracker
from ledger.errors import AuthError, UnavailableError
from ledger.flows import Repo
from tests.platform_support import state_env

NOW = datetime(2026, 11, 26, 12, tzinfo=timezone.utc)


class TrackerEnv(Protocol):
    tracker: WorkTracker
    project: ProjectInfo
    me: str

    def seed_item(
        self,
        title: str,
        kind: StateKind,
        *,
        labels: Sequence[str] = (),
        assignees: Sequence[str] = (),
        parent: Optional[str] = None,
        blocked_by: Optional[Sequence[str]] = None,
    ) -> str: ...
    def seed_comment(self, code: str, author: str, lines: Sequence[str], at: datetime) -> None: ...
    def inject_rival_start(self, item: str, actor: str) -> None:
        """다음 착수 댓글 직후 서버 시계 기준으로 더 이른 경쟁 댓글을 주입한다."""
        ...

    def remove_state(self, kind: StateKind) -> None: ...
    def item_state(self, code: str) -> Optional[StateKind]: ...
    def item_labels(self, code: str) -> set[str]: ...
    def item_assignees(self, code: str) -> tuple[str, ...]: ...
    def comment_count(self, code: str) -> int: ...
    def fail_requests(self, status: int) -> None: ...


class TrackerContract:
    def test_comment_lines_round_trip(self):
        code = self.env.seed_item("댓글", "unstarted")
        ref = self.env.tracker.find_item(code)
        lines = ("[착수] host 2026-11-26T12:00:00+00:00", "ref=abc", "<>&\"' `한글`")
        self.env.tracker.add_comment(ref, lines)
        self.assertEqual(self.env.tracker.list_comments(ref)[-1].lines[: len(lines)], lines)

    def test_rival_start_is_cancelled(self):
        code = self.env.seed_item("경쟁", "unstarted")
        state = self.env.item_state(code)
        assignees = self.env.item_assignees(code)
        self.env.inject_rival_start(code, "rival")
        with self.assertRaises(work.WorkError):
            work.start(self.env.tracker, code, "host", NOW)
        self.assertEqual(self.env.comment_count(code), 3)
        comments = self.env.tracker.list_comments(self.env.tracker.find_item(code))
        self.assertTrue(comments[-1].lines[0].startswith("[착수 취소] "))
        self.assertIn("ref=" + comments[0].id, comments[-1].lines[0])
        self.assertEqual(self.env.item_state(code), state)
        self.assertEqual(self.env.item_assignees(code), assignees)

    def test_claim_rejects_and_take_over(self):
        code = self.env.seed_item("점유", "unstarted", assignees=("rival",))
        self.env.seed_comment(code, "rival", ["[착수] rival 2026-11-26T11:20:00+00:00"], NOW - timedelta(minutes=40))
        with self.assertRaises(work.WorkError):
            work.start(self.env.tracker, code, "host", NOW)
        work.start(self.env.tracker, code, "host", NOW, take=True)
        self.assertEqual(self.env.item_assignees(code), (self.env.me,))

    def test_status_translation(self):
        code = self.env.seed_item("종료", "unstarted")
        work.start(self.env.tracker, code, "host", NOW)
        work.end(self.env.tracker, code, "fail", NOW, "", cause="원인", fix="수정", host="host")
        self.assertEqual(self.env.item_state(code), "canceled")

    def test_missing_state_fails_before_any_comment(self):
        code = self.env.seed_item("상태", "unstarted")
        self.env.remove_state("started")
        with self.assertRaises(ValueError):
            work.start(self.env.tracker, code, "host", NOW)
        self.assertEqual(self.env.comment_count(code), 0)

    def test_status_labels_keep_other_labels(self):
        code = self.env.seed_item("라벨", "unstarted", labels=("keep", "paused"))
        work.start(self.env.tracker, code, "host", NOW)
        work.end(self.env.tracker, code, "fail", NOW, "", cause="원인", fix="수정", host="host")
        self.assertIn("keep", self.env.item_labels(code))
        self.assertIn("failed", self.env.item_labels(code))
        self.assertNotIn("paused", self.env.item_labels(code))

    def test_blocked_items_are_released_when_blockers_finish(self):
        blocker = self.env.seed_item("선행", "unstarted")
        code = self.env.seed_item("후행", "unstarted", blocked_by=(blocker,))
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo(Path(tmp), "test")
            self.assertNotIn(code, work.render_next(self.env.tracker, self.env.project, repo, NOW))
            ref = self.env.tracker.find_item(blocker)
            self.env.tracker.apply_change(ref, ItemChange(self.env.tracker.resolve_state(ref.project_id, "completed")))
            self.assertIn(code, work.render_next(self.env.tracker, self.env.project, repo, NOW))

    def test_parent_is_not_ready(self):
        parent = self.env.seed_item("상위", "unstarted")
        child = self.env.seed_item("하위", "unstarted", parent=parent)
        with tempfile.TemporaryDirectory() as tmp:
            output = work.render_next(self.env.tracker, self.env.project, Repo(Path(tmp), "test"), NOW)
        self.assertNotIn(parent, output)
        self.assertIn(child, output)

    def test_error_kinds_map_to_exit_codes(self):
        code = self.env.seed_item("오류", "unstarted")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for status, error in ((401, AuthError), (500, UnavailableError)):
            with self.subTest(status=status):
                self.env.fail_requests(status)
                with self.assertRaises(error):
                    self.env.tracker.find_project(self.env.project.identifier)
                self.env.fail_requests(status)
                with patch("ledger.cli.make_tracker", return_value=SimpleNamespace(tracker=self.env.tracker)):
                    with redirect_stderr(io.StringIO()):
                        result = main(["work", "start", code, "--repo", tmp.name], env=state_env(Path(tmp.name)))
                self.assertEqual(result, 2)
