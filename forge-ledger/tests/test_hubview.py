from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from ledger.adapters import CycleInfo, IssueInfo, PullInfo, RunInfo
from ledger.hubstore import WORKSPACE_REPO_ID, EntityRow, HubStore, RunRow
from ledger.hubview import (
    _pull_ci,
    CI_WINDOW,
    PENDING_1ST,
    STATE_LABELS,
    board_view,
    count_ci_failures,
    health,
    render_session,
    render_text,
    repo_summary,
    repos_overview,
    trace,
    trace_view,
    source_state,
    summary,
    worklog_view,
)

from tests.board_seed import DOC_A, seed_board

NOW = datetime(2026, 11, 26, 12, 0, 0, tzinfo=timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _ago(**delta: float) -> str:
    return _iso(NOW - timedelta(**delta))


def _run(
    number: int,
    conclusion: str,
    workflow: str = "pr-check.yml",
    pulls: tuple[int, ...] = (),
    status: str = "completed",
    event: str = "pull_request",
    ref: str = "",
) -> dict[str, Any]:
    info = RunInfo(1000 + number, number, event, status, conclusion, workflow, ref, "abc", pulls, _ago(hours=1))
    return asdict(info)


def _push(number: int, conclusion: str, branch: str = "main") -> dict[str, Any]:
    return _run(number, conclusion, event="push", ref=f"refs/heads/{branch}")


class _ViewCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = HubStore(Path(tmp.name) / "state")
        self.gitea = self.store.source_id("forge", "http://forge.invalid")
        self.plane = self.store.source_id("tracker", "http://pm.invalid")

    def _repo(self, name: str = "n") -> int:
        repo_id = self.store.upsert_repo("o", name, f"/work/{name}", "ws")
        self.store.set_repo_meta(repo_id, "main", f"http://forge.invalid/o/{name}")
        return repo_id

    def _put(self, source_id: int, repo_id: int, kind: str, rows: list[EntityRow]) -> None:
        self.store.apply_kind(source_id, repo_id, kind, rows, _iso(NOW))

    def _record(self, source_id: int, repo_id: int, result: str, finished: str, error_kind: str = "") -> None:
        run_id = self.store.start_run(source_id, repo_id, finished)
        self.store.finish_run(run_id, result, 4, error_kind, finished)

    def _project(self, repo_id: int, key: str, found: bool = True, default: bool = False, title: str = "") -> None:
        attrs = {"key": key, "title": title or f"{key} 제목", "default": default, "id": "", "found": found}
        self.store.apply_kind(
            self.plane, repo_id, "tracker_project", [EntityRow("tracker_project", key, "open", attrs)], _iso(NOW), False
        )

    def _cycle(self, repo_id: int, key: str, end_date: str = "2026-11-29T00:00:00Z", name: str = "Cycle 1") -> None:
        info = CycleInfo(f"cycle-{key}", name, "2026-11-15T00:00:00Z", end_date, 8, 3)
        row = EntityRow("cycle", info.id, "open", asdict(info), parent=("tracker_project", key))
        self.store.apply_kind(self.plane, repo_id, "cycle", [row], _iso(NOW), False)

    def _summary_of(self, name: str = "n") -> dict[str, Any]:
        repo = next(repo for repo in self.store.repos() if repo.name == name)
        return repo_summary(self.store, repo, NOW)


class CiFailureTest(_ViewCase):
    def test_ci_failures_per_target_and_workflow(self) -> None:
        runs = [
            _run(1, "failure", pulls=(5,)),
            _run(2, "success", pulls=(5,)),
        ]
        self.assertEqual(count_ci_failures(runs, {5}, "main"), 0)
        runs.append(_run(4, "failure", workflow="lint.yml", pulls=(5,)))
        self.assertEqual(count_ci_failures(runs, {5}, "main"), 1)
        # 진행 중인 실행은 무시하고 직전 완료 결과를 쓴다.
        runs.append(_run(3, "", pulls=(5,), status="running"))
        runs.append(_run(5, "", workflow="lint.yml", pulls=(5,), status="running"))
        self.assertEqual(count_ci_failures(runs, {5}, "main"), 1)
        runs.append(_run(6, "failure", pulls=(4,)))  # 닫힌 PR
        self.assertEqual(count_ci_failures(runs, {5}, "main"), 1)
        runs.extend([_push(7, "success"), _push(8, "failure")])
        self.assertEqual(count_ci_failures(runs, {5}, "main"), 2)

    def test_ci_failures_ignores_other_branch_and_event(self) -> None:
        runs = [
            _push(1, "failure", branch="dev"),
            _run(2, "failure", event="schedule", ref="refs/heads/main"),
        ]
        self.assertEqual(count_ci_failures(runs, set(), "main"), 0)

    def test_ci_failures_only_latest_50(self) -> None:
        old_failure = _run(1, "failure", workflow="lint.yml", pulls=(5,))
        newer = [_run(number, "success", pulls=(5,)) for number in range(2, 2 + CI_WINDOW - 1)]
        self.assertEqual(count_ci_failures([old_failure, *newer], {5}, "main"), 1)  # 50번째까지는 센다
        newer.append(_run(2 + CI_WINDOW, "success", pulls=(5,)))
        self.assertEqual(count_ci_failures([old_failure, *newer], {5}, "main"), 0)


class RepoSummaryTest(_ViewCase):
    def test_review_prs_excludes_draft(self) -> None:
        repo_id = self._repo()
        pulls = [
            PullInfo(1, "draft", True, _ago(days=30)),
            PullInfo(2, "오래됨", False, _ago(days=5, hours=23)),
            PullInfo(3, "최근", False, _ago(days=2)),
        ]
        self._put(self.gitea, repo_id, "pull", [EntityRow("pull", str(p.number), "open", asdict(p)) for p in pulls])
        self.assertEqual(self._summary_of()["review_prs"], {"count": 2, "oldest_days": 5})

    def test_cycle_progress_and_gate_days(self) -> None:
        repo_id = self._repo()
        self._project(repo_id, "ABC", default=True, title="제품")
        self._cycle(repo_id, "ABC")
        expected = {
            "key": "ABC",
            "title": "제품",
            "default": True,
            "found": True,
            "cycle": {
                "name": "Cycle 1",
                "start_date": "2026-11-15T00:00:00Z",
                "end_date": "2026-11-29T00:00:00Z",
                "completed": 3,
                "total": 8,
                "gate_days": 3,
            },
        }
        self.assertEqual(self._summary_of()["projects"], [expected])

    def test_cycle_without_end_date_has_no_gate_days(self) -> None:
        repo_id = self._repo()
        self._project(repo_id, "ABC")
        self._cycle(repo_id, "ABC", end_date="")
        self.assertIsNone(self._summary_of()["projects"][0]["cycle"]["gate_days"])
        self.assertIn("게이트 1 예정: -", render_text(summary(self.store, NOW)))

    def test_shape_counts_and_open_rows_only(self) -> None:
        repo_id = self._repo()
        issues = [IssueInfo(n, "이슈", (), _ago(days=1)) for n in (1, 2)]
        self._put(self.gitea, repo_id, "issue", [EntityRow("issue", str(i.number), "open", asdict(i)) for i in issues])
        self._put(self.gitea, repo_id, "issue", [EntityRow("issue", "2", "open", asdict(issues[1]))])
        pull = PullInfo(5, "PR", False, _ago(days=1))
        self._put(self.gitea, repo_id, "pull", [EntityRow("pull", "5", "open", asdict(pull))])
        runs = [_run(1, "failure", pulls=(5,)), _push(2, "failure")]
        self._put(self.gitea, repo_id, "ci_run", [EntityRow("ci_run", str(r["run_id"]), "open", r) for r in runs])
        self._record(self.gitea, repo_id, "ok", _ago(minutes=3))
        self._record(self.plane, repo_id, "partial", _ago(minutes=9))
        result = self._summary_of()
        self.assertEqual(
            result,
            {
                "repo": "o/n",
                "html_url": "http://forge.invalid/o/n",
                "projects": [],
                "open_issues": 1,
                "review_prs": {"count": 1, "oldest_days": 1},
                "ci_failures": 2,
                "ci_window": 50,
                "sources": {
                    "gitea": {"state": "ok", "label": "정상", "last_ok_at": _ago(minutes=3)},
                    "plane": {"state": "partial", "label": "일부 실패", "last_ok_at": _ago(minutes=9)},
                },
                "last_sync_at": _ago(minutes=3),
                "parallel": [],
                "warnings": [],
                "pending": list(PENDING_1ST),
            },
        )
        json.dumps(result)

    def test_empty_repo(self) -> None:
        self._repo()
        result = self._summary_of()
        self.assertEqual(result["review_prs"], {"count": 0, "oldest_days": None})
        self.assertIsNone(result["last_sync_at"])
        self.assertEqual(result["sources"]["gitea"], {"state": "never", "label": "수집 전", "last_ok_at": None})

    def test_summary_and_health(self) -> None:
        repo_id = self._repo()
        self._record(self.gitea, repo_id, "ok", _ago(minutes=30))
        self._record(self.gitea, repo_id, "failed", _ago(minutes=1), "auth")
        top = summary(self.store, NOW, 900)
        self.assertEqual((top["generated_at"], top["interval_s"]), (_iso(NOW), 900))
        self.assertEqual(top["repos"], [repo_summary(self.store, self.store.repos()[0], NOW, 900)])
        report = health(self.store, NOW)
        self.assertEqual(report["generated_at"], _iso(NOW))
        self.assertEqual(
            report["sources"],
            [
                {
                    "repo": "o/n",
                    "source": "gitea",
                    "state": "failed",
                    "label": "연결 실패",
                    "last_ok_at": _ago(minutes=30),
                    "last_result": "failed",
                    "api_calls": 4,
                },
                {
                    "repo": "o/n",
                    "source": "plane",
                    "state": "never",
                    "label": "수집 전",
                    "last_ok_at": None,
                    "last_result": None,
                    "api_calls": 0,
                },
            ],
        )

    def test_gitlab_summary_health_and_labels(self) -> None:
        gitlab_id = self.store.upsert_repo("group/sub", "project", "/work/gitlab", "ws", forge="gitlab")
        gitea_id = self._repo("gitea")
        gitlab_repo, gitea_repo = "group/sub/project", "o/gitea"
        pulls = [PullInfo(1, "ready", False, _ago(days=2)), PullInfo(2, "draft", True, _ago(days=1))]
        self._put(self.gitea, gitlab_id, "pull", [EntityRow("pull", str(p.number), "open", asdict(p)) for p in pulls])
        issues = [IssueInfo(n, "issue", (), _ago(days=1)) for n in (1, 2, 3)]
        self._put(
            self.gitea, gitlab_id, "issue", [EntityRow("issue", str(i.number), "open", asdict(i)) for i in issues]
        )
        for repo_id in (gitlab_id, gitea_id):
            self._record(self.gitea, repo_id, "ok", _ago(minutes=1))
            self._record(self.plane, repo_id, "ok", _ago(minutes=1))
        report = summary(self.store, NOW)
        summary_row = next(row for row in report["repos"] if row["repo"] == gitlab_repo)
        self.assertEqual(set(summary_row["sources"]), {"gitlab", "plane"})
        self.assertEqual((summary_row["open_issues"], summary_row["review_prs"]["count"]), (3, 1))
        self.assertEqual(len(self.store.entities(gitlab_id, "pull")), 2)
        text = render_text(report)
        session = render_session(summary_row, NOW)
        self.assertIn("열린 결함 (GitLab): 3", text)
        self.assertIn("리뷰 대기 MR: 1", text)
        self.assertIn("GitLab: 정상", session)
        gitea_row = next(row for row in report["repos"] if row["repo"] == gitea_repo)
        gitea_text = render_text({"repos": [gitea_row]})
        self.assertIn("열린 결함 (Gitea): 0", gitea_text)
        self.assertIn("리뷰 대기 PR: 0", gitea_text)
        health_rows = health(self.store, NOW)["sources"]
        for repo_name, forge_kind in ((gitlab_repo, "gitlab"), (gitea_repo, "gitea")):
            self.assertEqual({r["source"] for r in health_rows if r["repo"] == repo_name}, {forge_kind, "plane"})

    def test_skipped_label_follows_error_kind(self) -> None:
        repo_id = self._repo()
        self._record(self.gitea, repo_id, "skipped", _ago(minutes=1), "no_token")
        self._record(self.plane, repo_id, "skipped", _ago(minutes=1), "path_missing")
        sources = self._summary_of()["sources"]
        self.assertEqual((sources["gitea"]["state"], sources["gitea"]["label"]), ("skipped", "토큰 없음"))
        self.assertEqual((sources["plane"]["state"], sources["plane"]["label"]), ("skipped", "경로 없음"))
        labels = [(row["state"], row["label"]) for row in health(self.store, NOW)["sources"]]
        self.assertEqual(labels, [("skipped", "토큰 없음"), ("skipped", "경로 없음")])


class SourceStateTest(unittest.TestCase):
    @staticmethod
    def _row(result: str, age_s: int = 0, finished: bool = True) -> RunRow:
        at = _ago(seconds=age_s)
        return RunRow("gitea", 1, at, at if finished else None, result, 0, "")

    def _state(self, last: Optional[RunRow], good: Optional[RunRow]) -> str:
        return source_state(last, good, NOW, 600)

    def test_source_state_rules(self) -> None:
        old_good = self._row("ok", 901)
        self.assertEqual(self._state(None, None), "never")
        self.assertEqual(self._state(self._row("failed"), old_good), "failed")
        self.assertEqual(self._state(self._row("skipped"), old_good), "skipped")
        stale_partial = self._row("partial", 901)
        self.assertEqual(self._state(stale_partial, stale_partial), "stale")
        partial = self._row("partial", 10)
        self.assertEqual(self._state(partial, partial), "partial")
        edge = self._row("ok", 900)  # interval_s + 300초까지는 지연이 아니다
        self.assertEqual(self._state(edge, edge), "ok")
        self.assertEqual(self._state(old_good, old_good), "stale")
        self.assertEqual(set(STATE_LABELS), {"never", "failed", "skipped", "stale", "partial", "ok", "running"})

    def test_recent_unfinished_run_is_running_whatever_the_last_good_was(self) -> None:
        # 도는 중인 실행은 직전 성공이 오래돼도 "수집 지연"이 아니라 "수집 중"이다
        running = self._row("", finished=False)
        for good in (None, self._row("ok", 10), self._row("partial", 10), self._row("ok", 901), self._row("ok", 5000)):
            self.assertEqual(self._state(running, good), "running")
        self.assertEqual(STATE_LABELS["running"], "수집 중")
        edge = self._row("", 900, finished=False)  # interval_s + 300초까지는 도는 중으로 본다
        self.assertEqual(self._state(edge, self._row("ok", 5000)), "running")

    def test_old_unfinished_run_is_judged_by_last_good(self) -> None:
        # 비정상 종료로 결과 없이 남은 오래된 행이 영원히 "수집 중"이 되지 않는다
        stuck = self._row("", 901, finished=False)
        self.assertEqual(self._state(stuck, None), "never")
        self.assertEqual(self._state(stuck, self._row("ok", 10)), "ok")
        self.assertEqual(self._state(stuck, self._row("partial", 10)), "partial")
        self.assertEqual(self._state(stuck, self._row("ok", 5000)), "stale")


class RenderTest(_ViewCase):
    def test_render_text_empty(self) -> None:
        self.assertEqual(render_text(summary(self.store, NOW)), "등록된 저장소 없음 — ledger sync로 등록하세요")

    def test_render_text_values(self) -> None:
        repo_id = self._repo()
        self._project(repo_id, "ABC", title="제품")
        self._cycle(repo_id, "ABC")
        self._project(repo_id, "DEF")
        self._record(self.gitea, repo_id, "ok", _ago(minutes=3))
        text = render_text(summary(self.store, NOW))
        for expected in (
            "o/n",
            "ABC 제품: Cycle 1 3/8, 게이트 1 예정: 3일",
            "DEF DEF 제목: cycle 없음, 게이트 1 예정: -",
            "열린 결함 (Gitea): 0",
            "리뷰 대기 PR: 0",
            "CI 실패: 0 (최근 실행 50건 기준)",
            f"Gitea: 정상 (마지막 성공 {_ago(minutes=3)})",
            "Plane: 수집 전",
            "1차에서 제공: 빠진 문서, Penpot 변경, 열린 알림, 미분류",
        ):
            self.assertIn(expected, text)

    def test_render_project_not_found(self) -> None:
        repo_id = self._repo()
        self._project(repo_id, "ZZZ", found=False)
        lines = render_text(summary(self.store, NOW)).splitlines()
        self.assertEqual([line for line in lines if "ZZZ" in line], ["  ZZZ ZZZ 제목: 프로젝트 없음"])

    def test_render_session_first_line(self) -> None:
        repo_id = self._repo()
        self._record(self.gitea, repo_id, "ok", _ago(minutes=7, seconds=59))
        text = render_session(self._summary_of(), NOW)
        self.assertEqual(text.splitlines()[0], "forge-ledger 허브: o/n (마지막 수집 7분 전)")
        self.assertNotIn("…", text)

    def test_render_session_never_synced(self) -> None:
        self._repo()
        text = render_session(self._summary_of(), NOW)
        self.assertEqual(text.splitlines()[0], "forge-ledger 허브: o/n (수집 전)")

    def test_render_session_limit(self) -> None:
        for index in range(5):
            repo_id = self._repo(f"n{index}")
            for number in range(40):
                self._project(repo_id, f"P{number}", title="긴 제목" * 10)
        for repo_sum in summary(self.store, NOW)["repos"]:
            text = render_session(repo_sum, NOW)
            self.assertEqual(len(text), 1500)
            self.assertTrue(text.endswith("…"))
            # 잘려도 고정 길이 수치는 남는다.
            self.assertIn("CI 실패: 0", text)
            self.assertIn("Plane: 수집 전", text)
        self.assertEqual(len(render_session(self._summary_of("n0"), NOW, limit=100)), 100)


class WorklogViewTest(_ViewCase):
    def test_range_state_sort_and_user(self) -> None:
        def attrs(at: str, author: str) -> dict[str, Any]:
            return {
                "at": at,
                "date": at[:10],
                "month": at[:7],
                "author": author,
                "host": "host",
                "source": "manual",
                "repo": "",
                "item": "",
                "text": author,
                "private": "숨김",
            }

        rows = [
            EntityRow("worklog", "late", "open", attrs("2026-11-25T09:00:00+00:00", "첫째")),
            EntityRow("worklog", "early", "open", attrs("2026-11-25T10:00:00+09:00", "둘째")),
            EntityRow("worklog", "deleted", "deleted", attrs("2026-11-25T08:00:00+00:00", "삭제")),
            EntityRow("worklog", "outside", "open", attrs("2026-11-24T08:00:00+00:00", "범위 밖")),
        ]
        self.store.apply_kind(self.plane, WORKSPACE_REPO_ID, "worklog", rows, _iso(NOW), False)
        result = worklog_view(self.store, date(2026, 11, 25), date(2026, 11, 25), None)
        self.assertEqual([e["author"] for e in result["entries"]], ["둘째", "첫째"])
        self.assertTrue(all("private" not in row for row in result["entries"]))
        self.assertEqual(len(worklog_view(self.store, date(2026, 11, 25), date(2026, 11, 25), "첫째")["entries"]), 1)


class RunningSourceTest(_ViewCase):
    def test_running_source_is_shown_as_running_not_stale(self) -> None:
        repo_id = self._repo()
        worklog = self.store.source_id("worklog", "http://pm.invalid")
        self._record(worklog, WORKSPACE_REPO_ID, "ok", _ago(hours=2))  # 직전 성공은 15분보다 오래됐다
        self.store.start_run(worklog, WORKSPACE_REPO_ID, _ago(seconds=20))  # 지금 도는 대조(결과 없음)
        repo = next(row for row in self.store.repos() if row.id == repo_id)
        rows = {row["source"]: row for row in board_view(self.store, repo, NOW)["sources"]}
        self.assertEqual((rows["worklog"]["state"], rows["worklog"]["label"]), ("running", "수집 중"))
        self.assertEqual(rows["worklog"]["last_ok_at"], _ago(hours=2))  # 마지막 성공 시각은 그대로 보인다

    def test_health_and_text_follow_the_same_state(self) -> None:
        repo_id = self._repo()
        self._record(self.plane, repo_id, "ok", _ago(hours=2))
        self.store.start_run(self.plane, repo_id, _ago(seconds=5))
        states = {row["source"]: row["state"] for row in health(self.store, NOW)["sources"]}
        self.assertEqual(states["plane"], "running")
        self.assertIn("Plane: 수집 중", render_text(summary(self.store, NOW)))

    def test_stuck_run_does_not_stay_running(self) -> None:
        repo_id = self._repo()
        self._record(self.plane, repo_id, "ok", _ago(hours=2))
        self.store.start_run(self.plane, repo_id, _ago(hours=1))  # 비정상 종료로 결과 없이 남은 행
        states = {row["source"]: row["state"] for row in health(self.store, NOW)["sources"]}
        self.assertEqual(states["plane"], "stale")


class BoardViewTest(_ViewCase):
    def _board(self) -> dict[str, Any]:
        repo_id = self._repo()
        seed_board(self.store, repo_id, NOW)
        repo = next(row for row in self.store.repos() if row.id == repo_id)
        return board_view(self.store, repo, NOW)

    def test_lanes_are_sorted_by_priority(self) -> None:
        board = self._board()
        lanes = {name: [card["code"] for card in cards] for name, cards in board["lanes"].items()}
        self.assertEqual(
            lanes,
            {"started": ["FL-2", "FL-1"], "ready": ["FL-3", "FL-4"], "blocked": ["FL-5", "FL-7", "FL-8"]},
        )
        # FL-9 관계 미수집, FL-10·FL-12 보류, FL-11 상위 작업, FL-14 보류(선행에 막혀 있어도 세 칸 밖이다)
        self.assertEqual(board["unlisted"], 5)
        json.dumps(board)

    def test_blockers_are_deduplicated_and_unknown_is_marked(self) -> None:
        cards = {card["code"]: card for cards in self._board()["lanes"].values() for card in cards}
        self.assertEqual([row["code"] for row in cards["FL-5"]["blockers"]], ["FL-1"])  # 본문·관계가 같은 선행
        self.assertEqual(
            cards["FL-5"]["blockers"],
            [{"code": "FL-1", "title": "작업 FL-1", "state": "started", "known": True, "open": True}],
        )
        self.assertEqual(
            cards["FL-7"]["blockers"],
            [{"code": "FL-99", "title": "", "state": "", "known": False, "open": True}],
        )
        done = cards["FL-4"]["blockers"]
        self.assertEqual([(row["code"], row["open"]) for row in done], [("FL-6", False)])
        self.assertTrue(cards["FL-8"]["label_blocked"])
        self.assertFalse(cards["FL-5"]["label_blocked"])

    def test_doc_changes_idle_and_pulls(self) -> None:
        board = self._board()
        cards = {card["code"]: card for cards in board["lanes"].values() for card in cards}
        self.assertEqual(
            cards["FL-1"]["docs"],
            [
                {
                    "ref": f"{DOC_A}@2",
                    "url_id": DOC_A,
                    "title": "대시보드 설계",
                    "pinned": 2,
                    "latest": 4,
                    "changed": True,
                }
            ],
        )
        # 판은 올랐지만(@2→@3) 본문이 같으면 바뀐 것이 아니다
        self.assertEqual((cards["FL-3"]["docs"][0]["latest"], cards["FL-3"]["docs"][0]["changed"]), (3, False))
        self.assertEqual((cards["FL-1"]["idle"], cards["FL-2"]["idle"], cards["FL-3"]["idle"]), (True, False, False))
        self.assertEqual(
            cards["FL-3"]["pulls"], [{"number": 11, "title": "feat(FL-3): 작업판", "draft": False, "ci": "failure"}]
        )
        self.assertEqual(cards["FL-4"]["pulls"], [])  # 제목에 코드가 없으면 잇지 않는다
        stats = board["stats"]
        self.assertEqual((stats["started"], stats["doc_changes"], stats["ci_failures"]), (2, 2, 1))
        self.assertEqual(stats["review_prs"]["count"], 3)

    def test_pull_matching_respects_code_boundaries(self) -> None:
        # PR #12 `FL-3A`와 #13 `FL-30`은 FL-3의 PR이 아니다
        cards = {card["code"]: card for cards in self._board()["lanes"].values() for card in cards}
        self.assertEqual([pull["number"] for pull in cards["FL-3"]["pulls"]], [11])

    def test_pull_ci_looks_at_every_workflow(self) -> None:
        # test.yml(#9)은 통과지만 pr-check.yml(#7)의 최신 완료 실행이 실패이므로 KPI와 같이 실패다
        self.assertEqual(
            self._pull_ci([("pr-check.yml", 7, "completed", "failure"), ("test.yml", 9, "completed", "success")]),
            "failure",
        )
        self.assertEqual(
            self._pull_ci([("pr-check.yml", 7, "completed", "failure"), ("pr-check.yml", 8, "completed", "success")]),
            "success",
        )
        self.assertEqual(
            self._pull_ci([("a.yml", 1, "completed", "success"), ("b.yml", 2, "in_progress", "")]), "pending"
        )
        self.assertEqual(
            self._pull_ci([("a.yml", 1, "completed", "success"), ("b.yml", 2, "completed", "cancelled")]), "other"
        )
        self.assertEqual(self._pull_ci([]), "")

    @staticmethod
    def _pull_ci(rows: list[tuple[str, int, str, str]]) -> str:
        runs = [
            {
                "workflow": workflow,
                "run_number": number,
                "status": status,
                "conclusion": conclusion,
                "pull_numbers": (5,),
            }
            for workflow, number, status, conclusion in rows
        ]
        return _pull_ci(runs, 5)

    def test_doc_changes_outside_the_lanes_are_listed_in_warnings(self) -> None:
        board = self._board()
        # 카드 배지로 볼 수 없는 FL-10(보류)의 D8 변경만 머리 아래 안내에 오른다. FL-1은 카드 배지로 보인다.
        self.assertEqual(board["warnings"], [f"고정 문서 변경됨: FL-10 {DOC_A}@2 → 최신 @4 (대시보드 설계)"])

    def test_trace_view_adds_latest_changed_and_pulls_for_any_work(self) -> None:
        repo_id = self._repo()
        seed_board(self.store, repo_id, NOW)
        repo = next(row for row in self.store.repos() if row.id == repo_id)

        def docs_of(code: str) -> list[tuple[str, Any, bool]]:
            (result,) = trace_view(self.store, repo, code)
            return [(row["source"], row["latest"], row["changed"]) for row in result["docs"]]

        self.assertEqual(docs_of("FL-10"), [("pinned", 4, True)])  # 세 칸 밖(보류)
        self.assertEqual(docs_of("FL-6"), [("pinned", 4, False)])  # 끝난 작업은 D8 대상이 아니다
        self.assertEqual(docs_of("FL-3"), [("pinned", 3, False)])  # 본문이 같다
        self.assertEqual(docs_of("FL-1"), [("pinned", 4, True), ("commit", 4, False)])
        (work,) = trace_view(self.store, repo, "FL-3")
        self.assertEqual([pull["number"] for pull in work["pulls"]], [11])
        # 기존 trace(ledger trace의 원본)는 바뀌지 않는다
        (plain,) = trace(self.store, repo, "FL-1")
        self.assertEqual(set(plain["docs"][0]), {"ref", "title", "source"})
        self.assertNotIn("pulls", plain)
        # 문서·커밋 결과는 그대로다
        self.assertEqual(trace_view(self.store, repo, DOC_A), trace(self.store, repo, DOC_A))

    def test_sources_include_docs_and_worklog_runs(self) -> None:
        repo_id = self._repo()
        docs = self.store.source_id("docs", "http://docs.invalid")
        worklog = self.store.source_id("worklog", "http://pm.invalid")
        self._record(self.plane, repo_id, "ok", _ago(minutes=3))
        self._record(docs, repo_id, "partial", _ago(minutes=4))
        self._record(worklog, WORKSPACE_REPO_ID, "ok", _ago(minutes=5))
        repo = next(row for row in self.store.repos() if row.id == repo_id)
        names = {row["source"]: (row["name"], row["state"]) for row in board_view(self.store, repo, NOW)["sources"]}
        self.assertEqual(
            names,
            {
                "gitea": ("Gitea", "never"),
                "plane": ("Plane", "ok"),
                "outline": ("Outline", "partial"),
                "worklog": ("작업 일지", "ok"),
            },
        )

    def test_graph_has_open_items_and_their_known_blockers(self) -> None:
        graph = self._board()["graph"]
        nodes = {node["code"]: node["lane"] for node in graph["nodes"]}
        self.assertEqual(nodes["FL-6"], "done")  # 끝났지만 FL-4의 선행이라 남는다
        self.assertEqual(nodes["FL-14"], "")  # 세 칸 밖 미착수
        self.assertNotIn("FL-13", nodes)  # 백로그는 그리지 않는다
        self.assertNotIn("FL-99", nodes)  # 허브에 없는 선행은 노드가 아니라 카드 배지(?)로만 보인다
        self.assertEqual(
            sorted((edge["from"], edge["to"], edge["done"]) for edge in graph["edges"]),
            [("FL-1", "FL-14", False), ("FL-1", "FL-5", False), ("FL-6", "FL-4", True)],
        )

    def test_empty_repo_and_overview(self) -> None:
        repo_id = self._repo()
        repo = next(row for row in self.store.repos() if row.id == repo_id)
        board = board_view(self.store, repo, NOW)
        self.assertEqual(board["lanes"], {"started": [], "ready": [], "blocked": []})
        self.assertEqual(board["graph"], {"nodes": [], "edges": []})
        self.assertEqual(
            repos_overview(self.store), {"repos": [{"repo": "o/n", "owner": "o", "name": "n", "open_work": 0}]}
        )
        seed_board(self.store, repo_id, NOW)
        self.assertEqual(repos_overview(self.store)["repos"][0]["open_work"], 12)  # 진행 중 2 + 미착수 10


if __name__ == "__main__":
    unittest.main()
