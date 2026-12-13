from __future__ import annotations

import io
import json
import os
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

from ledger.adapters import CommitList, CycleInfo, IssueInfo, ProjectInfo, PullInfo, RepoInfo, RunInfo
from ledger.config import LedgerConfig, PlaneProject, save_config
from ledger.errors import ServiceError
from ledger.gitea import GiteaAuthError, GiteaError, GiteaUnavailable
from ledger.hubstore import HubStore, load_registry, save_registry
from ledger.hubsync import (
    _git_remote_url,
    RepoRef,
    MissingForgeUrl,
    remote_identity,
    hub_settings,
    registration_ref,
    RepoResolveError,
    SyncOutcome,
    json_logger,
    parse_remote,
    resolve_repo,
    register_repo,
    sync_lock,
    sync_paths,
    sync_repo,
    _remote_name_candidate,
    _repo_tracker_workspace,
)
from ledger.hubview import health, render_session, repo_summary
from ledger.plane import PlaneAuthError, PlaneUnavailable
from tests.platform_support import home_env, nt_rules, posix_only, state_env

FORGE_URL = "http://forge.invalid"
PM_URL = "http://pm.invalid"
LOG_KEYS = {
    "ts",
    "level",
    "component",
    "source",
    "action",
    "result",
    "duration_ms",
    "correlation_id",
    "api_calls",
}


def _now() -> datetime:
    return datetime(2026, 11, 25, 1, 2, 3, tzinfo=timezone.utc)


class _Fake:
    """`errors`에 이름이 있는 메서드는 그 예외를 던진다. 호출마다 `calls`가 1 늘어난다."""

    def __init__(self) -> None:
        self.calls = 0
        self.errors: dict[str, Exception] = {}

    def _call(self, name: str) -> None:
        self.calls += 1
        if name in self.errors:
            raise self.errors[name]


class FakeForge(_Fake):
    def __init__(self) -> None:
        super().__init__()
        self.issues = [IssueInfo(n, f"이슈 {n}", ("bug",), "2026-11-20T00:00:00Z") for n in (1, 2)]
        self.pulls = [PullInfo(3, "PR 3", False, "2026-11-21T00:00:00Z")]
        self.runs = [
            RunInfo(n, n, "push", "completed", "success", "ci.yml", "refs/heads/main", "a" * 40, (), "")
            for n in (11, 12, 13)
        ]

    def whoami(self) -> str:
        return "tester"

    def get_repo(self, owner: str, name: str) -> RepoInfo:
        self._call("get_repo")
        return RepoInfo(f"{owner}/{name}", "main", f"{FORGE_URL}/{owner}/{name}")

    def list_open_issues(self, owner: str, name: str) -> list[IssueInfo]:
        self._call("list_open_issues")
        return list(self.issues)

    def list_open_pulls(self, owner: str, name: str) -> list[PullInfo]:
        self._call("list_open_pulls")
        return list(self.pulls)

    def list_runs(self, owner: str, name: str, limit: int = 50) -> list[RunInfo]:
        self._call("list_runs")
        return list(self.runs)

    def list_default_branch_commits(
        self, owner: str, name: str, since_sha: str = "", max_pages: int = 40
    ) -> CommitList:
        self._call("list_default_branch_commits")
        return CommitList()


class FakePm(_Fake):
    """`HUB`에는 현재 cycle이 있고 `OPS`에는 없다."""

    def __init__(self) -> None:
        super().__init__()
        self.projects = [ProjectInfo("p1", "HUB", "허브"), ProjectInfo("p2", "OPS", "운영")]
        self.cycles = {"p1": CycleInfo("c1", "1주차", "2026-11-23T00:00:00Z", "2026-11-30T00:00:00Z", 5, 2)}

    def whoami(self) -> str:
        return "tester"

    def list_project_infos(self) -> list[ProjectInfo]:
        self._call("list_project_infos")
        return list(self.projects)

    def current_cycle(self, project_id: str) -> Optional[CycleInfo]:
        self._call("current_cycle")
        return self.cycles.get(project_id)

    def list_items(self, project_id: str) -> list[dict[str, Any]]:
        self._call("list_items")
        return []

    def list_states(self, project_id: str) -> list[dict[str, Any]]:
        self._call("list_states")
        return []

    def list_labels(self, project_id: str) -> list[dict[str, Any]]:
        self._call("list_labels")
        return []

    def list_relations(self, project_id: str, item_id: str) -> dict[str, Any]:
        self._call("list_relations")
        return {}

    def list_comments(self, project_id: str, item_id: str) -> list[dict[str, Any]]:
        self._call("list_comments")
        return []


def _write_ledger(root: Path, keys: tuple[str, ...]) -> None:
    projects = [PlaneProject(key, f"{key} 제목", index == 0) for index, key in enumerate(keys)]
    save_config(LedgerConfig(method_version=1, workspace="ws", projects=projects), root / ".ledger" / "ledger.yml")


def _git_repo(root: Path, remote: str) -> Path:
    root.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "remote", "add", "origin", remote], cwd=root, check=True, capture_output=True)
    return root


class _SyncCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # Windows 임시 폴더는 8.3 짧은 이름일 수 있다. 저장소 경로는 git이 돌려준 긴 이름으로 기록된다
        self.tmp = Path(tmp.name).resolve()
        self.state_dir = self.tmp / "state"
        self.store = HubStore(self.state_dir)
        self.forge = FakeForge()
        self.pm = FakePm()
        self.events: list[dict[str, Any]] = []

    def _ref(self, keys: tuple[str, ...] = ("HUB", "OPS")) -> RepoRef:
        root = self.tmp / "work"
        if keys:
            _write_ledger(root, keys)
        projects = tuple(PlaneProject(key, f"{key} 제목", index == 0) for index, key in enumerate(keys))
        return RepoRef(str(root), "o", "n", "ws" if keys else "", keys, projects=projects)

    def _sync(
        self,
        ref: RepoRef,
        forge_url: str = FORGE_URL,
        pm_url: str = PM_URL,
    ) -> dict[str, SyncOutcome]:
        outcomes = sync_repo(self.store, ref, self.forge, forge_url, self.pm, pm_url, _now, self.events.append, {})
        return {outcome.source: outcome for outcome in outcomes}

    def _repo_id(self) -> int:
        [repo] = self.store.repos()
        return repo.id

    def _keys(self, kind: str) -> list[str]:
        return [entity.ext_key for entity in self.store.entities(self._repo_id(), kind)]

    def _run_count(self) -> int:
        conn = sqlite3.connect(self.store.path)
        try:
            return int(conn.execute("SELECT COUNT(*) FROM sync_run").fetchone()[0])
        finally:
            conn.close()


class ParseRemoteTest(unittest.TestCase):
    def test_gitlab_remote_and_settings_first(self) -> None:
        remote = "https://forge.invalid/lab/Group/Sub/Deep/Repo.git"
        self.assertEqual(
            parse_remote(remote, forge="gitlab", base_url="https://forge.invalid/lab"), ("Group/Sub/Deep", "Repo")
        )
        with self.assertRaises(RepoResolveError):
            parse_remote(remote)

    def test_gitlab_identity_and_invalid_paths(self) -> None:
        conn = {"forge": "gitlab", "base_url": "https://forge.invalid/lab"}
        https = "https://FORGE.invalid/lab/Group/Sub/Repo.git"
        endpoint = "git@" + "forge.invalid"
        ssh = f"ssh://{endpoint}:2222/Group/Sub/Repo.git"
        scp = f"{endpoint}:Group/Sub/Repo.git"
        self.assertEqual(remote_identity(https, **conn), remote_identity(ssh, **conn))
        self.assertEqual(remote_identity(scp, **conn), remote_identity(ssh, **conn))
        self.assertEqual(
            parse_remote("https://forge.invalid/lab-other/Group/Repo", **conn), ("lab-other/Group", "Repo")
        )
        for url in ("https://forge.invalid/lab/Repo", f"ssh://{endpoint}/a//b", f"ssh://{endpoint}/a/../b"):
            with self.assertRaises(RepoResolveError):
                parse_remote(url, **conn)
        with self.assertRaises(MissingForgeUrl):
            parse_remote(https, forge="gitlab")
        with self.assertRaises(RepoResolveError) as caught:
            parse_remote("https://user:secret@[invalid/a/b", **conn)
        self.assertNotIn("secret", str(caught.exception))

    def test_gitlab_ipv6_zone_host_comparison(self) -> None:
        base = "https://[2001:db8::a%ZoneA]/install"
        for label, host, expected in (
            ("same", "2001:db8::a%ZoneA", ("org", "repo")),
            ("hex-case", "2001:DB8::A%ZoneA", ("org", "repo")),
            ("zone-case", "2001:db8::a%zonea", ("install/org", "repo")),
        ):
            with self.subTest(label):
                remote = f"https://[{host}]/install/org/repo.git"
                self.assertEqual(parse_remote(remote, forge="gitlab", base_url=base), expected)

    def test_legacy_gitea_and_gitlab_validation(self) -> None:
        for url, expected in (
            ("https://forge.invalid/../n", ("..", "n")),
            ("https://forge.invalid:abc/o/n", ("o", "n")),
            ("https://:abc/o/n", ("o", "n")),
        ):
            self.assertEqual(parse_remote(url), expected)
            with self.assertRaises(RepoResolveError):
                parse_remote(url, forge="gitlab", base_url="https://forge.invalid")
        for base in ("forge.invalid/lab", "https:///lab", "https://[invalid", "https://forge.invalid:abc/lab"):
            with self.assertRaisesRegex(ServiceError, "^설정 오류: FORGE_LEDGER_GITLAB_URL$"):
                parse_remote("https://forge.invalid/lab/group/repo", forge="gitlab", base_url=base)

    def test_parse_remote_forms(self) -> None:
        for url in (
            "https://host/o/n",
            "https://host/o/n.git",
            "https://host/o/n.git/",
            "http://user:pw@host:3000/o/n.git",
            "ssh://git@host:2222/o/n.git",
            "git@host:o/n.git",
        ):
            self.assertEqual(parse_remote(url), ("o", "n"), url)
        with self.assertRaises(RepoResolveError):
            parse_remote("https://host/only")

    def test_rejects_other_forms_without_echoing_them(self) -> None:
        secret = "s3" + "cret"
        for url in (
            "",
            "/srv/git/o/n.git",
            "file:///srv/n.git",
            "https://host/g/o/n.git",
            f"http://user:{secret}@host/only",
            f"http://user:{secret}/x@host/o/n.git",
            f"user:{secret}@host:o/n.git",
            f"http://user:{secret}@[host/o/n.git",
        ):
            with self.assertRaises(RepoResolveError, msg=url) as caught:
                parse_remote(url)
            self.assertNotIn(secret, str(caught.exception))
            self.assertIsNone(caught.exception.__cause__)


class ResolveRepoTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        profile_dir = tempfile.TemporaryDirectory()
        self.addCleanup(profile_dir.cleanup)
        self.env = {
            **home_env(Path(profile_dir.name)),
            "FORGE_LEDGER_PROFILES_FILE": str(Path(profile_dir.name) / "profiles.yml"),
        }
        hostile = Path(profile_dir.name) / "hostile.yml"
        hostile.write_text("profiles: [invalid\n", encoding="utf-8")
        patcher = patch.dict(os.environ, {"FORGE_LEDGER_PROFILES_FILE": str(hostile)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_gitlab_settings_first(self) -> None:
        config = LedgerConfig(
            method_version=1, workspace="ws", forge="gitlab", projects=[PlaneProject("APP", "Project", True)]
        )
        save_config(config, self.root / ".ledger" / "ledger.yml")
        env = {**self.env, "FORGE_LEDGER_GITLAB_URL": "https://forge.invalid/lab"}
        ref = resolve_repo(self.root, lambda _: "https://forge.invalid/lab/Group/Sub/Deep/Repo.git", env=env)
        self.assertEqual(
            (ref.owner, ref.name, ref.forge, ref.tracker_keys), ("Group/Sub/Deep", "Repo", "gitlab", ("APP",))
        )

    def test_without_ledger_yml(self) -> None:
        ref = resolve_repo(self.root, lambda _: "git@host:o/n.git", env=self.env)
        self.assertEqual(ref, RepoRef(str(self.root), "o", "n", "", ()))

    def test_reads_workspace_and_keys(self) -> None:
        _write_ledger(self.root, ("HUB", "OPS"))
        ref = resolve_repo(self.root, lambda _: "git@host:o/n.git", env=self.env)
        self.assertEqual((ref.tracker_workspace, ref.tracker_keys), ("ws", ("HUB", "OPS")))

    def test_broken_ledger_yml(self) -> None:
        (self.root / ".ledger").mkdir()
        (self.root / ".ledger" / "ledger.yml").write_text("method_version: x\n", encoding="utf-8")
        with self.assertRaises(RepoResolveError):
            resolve_repo(self.root, lambda _: "git@host:o/n.git", env=self.env)

    def test_default_git_remote(self) -> None:
        repo = _git_repo(self.root / "clone", "ssh://git@host:2222/o/n.git")
        ref = resolve_repo(repo, env=self.env)
        self.assertEqual((ref.owner, ref.name), ("o", "n"))
        subprocess.run(["git", "remote", "remove", "origin"], cwd=repo, check=True, capture_output=True)
        with self.assertRaises(RepoResolveError):
            resolve_repo(repo, env=self.env)

    def test_remote_failure_messages(self) -> None:
        repo = _git_repo(self.root / "clone", "git@host:o/n.git")
        with patch("ledger.settings.subprocess.run", side_effect=OSError("private")):
            with self.assertRaisesRegex(RepoResolveError, "^git 원격 조회 실패$"):
                _git_remote_url(repo)
        with patch("ledger.settings._git", side_effect=[(1, "", ""), (0, "origin", ""), (128, "", "")]):
            with self.assertRaisesRegex(RepoResolveError, "^git 원격 주소를 읽지 못했다$"):
                _git_remote_url(repo)
        with patch("ledger.settings._git", side_effect=[(1, "", ""), (0, "origin", ""), (0, "", "")]):
            with self.assertRaisesRegex(RepoResolveError, "^원격 주소에서 owner/name을 읽지 못했다$"):
                resolve_repo(repo, env=self.env)
        subprocess.run(["git", "remote", "remove", "origin"], cwd=repo, check=True, capture_output=True)
        with self.assertRaisesRegex(RepoResolveError, "^git 원격 주소를 읽지 못했다$"):
            _git_remote_url(repo)
        (repo / ".git" / "config").write_text("[broken\n", encoding="utf-8")
        with self.assertRaisesRegex(RepoResolveError, "^git 원격 주소를 읽지 못했다$"):
            _git_remote_url(repo)

    def test_resolve_repo_uses_configured_remote(self) -> None:
        repo = _git_repo(self.root / "clone", "git@host:mirror/other.git")

        def git(*args: str) -> None:
            subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

        git("remote", "add", "gitea", "ssh://git@host:2222/o/n.git")
        git("config", "forge-ledger.remote", "gitea")
        ref = resolve_repo(repo, env=self.env)
        self.assertEqual((ref.owner, ref.name), ("o", "n"))
        # 설정한 원격이 없으면 origin으로 넘어가지 않는다(다른 서버의 저장소를 대조하지 않게).
        git("config", "forge-ledger.remote", "nowhere")
        with self.assertRaises(RepoResolveError):
            resolve_repo(repo, env=self.env)
        git("config", "--unset", "forge-ledger.remote")
        ref = resolve_repo(repo, env=self.env)
        self.assertEqual((ref.owner, ref.name), ("mirror", "other"))


class SyncRepoTest(_SyncCase):
    def test_sync_writes_entities_and_runs(self) -> None:
        outcomes = self._sync(self._ref())
        self.assertEqual(
            outcomes,
            {
                "gitea": SyncOutcome("o/n", "gitea", "ok", 5, ""),  # 저장소·이슈·PR·실행·커밋
                "plane": SyncOutcome("o/n", "plane", "ok", 5, ""),  # 프로젝트·cycle 2·작업 목록 2
            },
        )
        self.assertEqual(self._keys("repo"), ["o/n"])
        self.assertEqual(self._keys("issue"), ["1", "2"])
        self.assertEqual(self._keys("pull"), ["3"])
        self.assertEqual(self._keys("ci_run"), ["11", "12", "13"])
        self.assertEqual(self._keys("tracker_project"), ["HUB", "OPS"])
        self.assertEqual(self._run_count(), 2)
        repo_id = self._repo_id()
        [repo] = self.store.repos()
        self.assertEqual((repo.default_branch, repo.html_url), ("main", f"{FORGE_URL}/o/n"))
        self.assertEqual(repo.local_paths, (str(self.tmp / "work"),))
        issue = self.store.entities(repo_id, "issue")[0]
        self.assertEqual(
            issue.attrs, {"number": 1, "title": "이슈 1", "labels": ["bug"], "created_at": "2026-11-20T00:00:00Z"}
        )
        self.assertEqual(
            [e.attrs for e in self.store.entities(repo_id, "tracker_project")],
            [
                {"key": "HUB", "title": "HUB 제목", "default": True, "id": "p1", "found": True},
                {"key": "OPS", "title": "OPS 제목", "default": False, "id": "p2", "found": True},
            ],
        )
        [cycle] = self.store.entities(repo_id, "cycle")
        self.assertEqual((cycle.ext_key, cycle.parent_ext_key, cycle.attrs["completed_issues"]), ("c1", "HUB", 2))
        run = self.store.last_run(repo_id, "forge")
        assert run is not None
        self.assertEqual((run.started_at, run.finished_at), ("2026-11-25T01:02:03Z", "2026-11-25T01:02:03Z"))

    def test_last_successful_run_window_by_forge(self) -> None:
        from dataclasses import replace

        failure = replace(self.forge.runs[0], conclusion="failure")
        for forge in ("gitea", "gitlab"):
            with self.subTest(forge=forge):
                self.store = HubStore(self.tmp / forge)
                ref = replace(self._ref(), forge=forge)
                self.forge.runs = [failure]

                def snapshot():
                    [repo] = self.store.repos()
                    return self._keys("ci_run"), repo_summary(self.store, repo, _now())["ci_failures"]

                self.assertEqual(self._sync(ref)[forge].result, "ok")
                self.assertEqual(snapshot(), (["11"], 1))
                self.forge.runs = []
                self.forge.errors["list_runs"] = RuntimeError()
                self.assertEqual(self._sync(ref)[forge].result, "partial")
                self.assertEqual(snapshot(), (["11"], 1))
                del self.forge.errors["list_runs"]
                self.assertEqual(self._sync(ref)[forge].result, "ok")
                self.assertEqual(snapshot(), ([], 0) if forge == "gitlab" else (["11"], 1))

    def test_second_sync_closes_gone_rows_but_keeps_old_ci_runs(self) -> None:
        ref = self._ref()
        self._sync(ref)
        self.forge.issues = self.forge.issues[:1]
        self.forge.pulls = []
        self.forge.runs = self.forge.runs[2:]
        self.pm.cycles = {}
        outcomes = self._sync(ref)
        # 어댑터를 다시 써도 호출 수는 이번 실행분만 센다.
        self.assertEqual((outcomes["gitea"].api_calls, outcomes["plane"].api_calls), (5, 5))
        self.assertEqual(self._keys("issue"), ["1"])
        self.assertEqual(self._keys("pull"), [])
        self.assertEqual(self._keys("ci_run"), ["11", "12", "13"])
        self.assertEqual(self._keys("cycle"), [])

    def test_partial_when_runs_fail(self) -> None:
        ref = self._ref()
        self._sync(ref)
        self.forge.issues = self.forge.issues[:1]
        self.forge.runs = []
        self.forge.errors["list_runs"] = GiteaUnavailable("연결 실패")
        outcome = self._sync(ref)["gitea"]
        self.assertEqual((outcome.result, outcome.error_kind), ("partial", "unavailable"))
        self.assertEqual(self._keys("issue"), ["1"])
        self.assertEqual(self._keys("pull"), ["3"])
        self.assertEqual(self._keys("ci_run"), ["11", "12", "13"])

    def test_early_failure_does_not_block_later_kinds(self) -> None:
        self.forge.errors["get_repo"] = GiteaError("형식 오류")
        outcome = self._sync(self._ref())["gitea"]
        self.assertEqual((outcome.result, outcome.error_kind, outcome.api_calls), ("partial", "error", 5))
        self.assertEqual(self._keys("repo"), [])
        self.assertEqual(self._keys("issue"), ["1", "2"])
        self.assertEqual(self._keys("ci_run"), ["11", "12", "13"])

    def test_all_gitea_kinds_failing_is_failed(self) -> None:
        for name in ("get_repo", "list_open_issues", "list_open_pulls", "list_runs", "list_default_branch_commits"):
            self.forge.errors[name] = GiteaAuthError("토큰 확인")
        outcomes = self._sync(self._ref())
        self.assertEqual((outcomes["gitea"].result, outcomes["gitea"].error_kind), ("failed", "auth"))
        self.assertEqual(outcomes["plane"].result, "ok")
        self.assertIsNone(self.store.last_good_run(self._repo_id(), "forge"))

    def test_plane_project_list_failure_keeps_previous_rows(self) -> None:
        ref = self._ref()
        self._sync(ref)
        for error, error_kind in (
            (PlaneAuthError("토큰 확인"), "auth"),
            (PlaneUnavailable("연결 실패"), "unavailable"),
            (RuntimeError("뜻밖의 오류"), "error"),
        ):
            self.pm.errors["list_project_infos"] = error
            outcome = self._sync(ref)["plane"]
            self.assertEqual((outcome.result, outcome.error_kind), ("failed", error_kind))
            self.assertEqual(self._keys("tracker_project"), ["HUB", "OPS"])
            self.assertEqual(self._keys("cycle"), ["c1"])

    def test_cycle_failure_is_partial_and_keeps_previous_cycle(self) -> None:
        ref = self._ref()
        self._sync(ref)
        self.pm.errors["current_cycle"] = PlaneUnavailable("연결 실패")
        outcome = self._sync(ref)["plane"]
        self.assertEqual((outcome.result, outcome.error_kind), ("partial", "unavailable"))
        self.assertEqual(self._keys("cycle"), ["c1"])

    def test_missing_plane_project_is_partial(self) -> None:
        outcome = self._sync(self._ref(("GONE", "HUB")))["plane"]
        self.assertEqual((outcome.result, outcome.error_kind), ("partial", "not_found"))
        projects = {e.ext_key: e.attrs for e in self.store.entities(self._repo_id(), "tracker_project")}
        self.assertEqual(
            projects["GONE"], {"key": "GONE", "title": "GONE 제목", "default": True, "id": "", "found": False}
        )
        self.assertEqual((projects["HUB"]["id"], projects["HUB"]["found"]), ("p1", True))
        self.assertEqual([e.parent_ext_key for e in self.store.entities(self._repo_id(), "cycle")], ["HUB"])

    def test_removed_ledger_closes_plane_rows_without_calls(self) -> None:
        self._sync(self._ref())
        runs_before, calls_before = self._run_count(), self.pm.calls
        outcomes = self._sync(self._ref(()), pm_url="")
        self.assertEqual(list(outcomes), ["gitea"])
        self.assertEqual((self._run_count() - runs_before, self.pm.calls - calls_before), (1, 0))
        self.assertEqual(self._keys("tracker_project"), [])
        self.assertEqual(self._keys("cycle"), [])

    def test_repo_without_ledger_hides_plane(self) -> None:
        outcomes = self._sync(self._ref(()))
        self.assertEqual(list(outcomes), ["gitea"])
        self.assertEqual((self._run_count(), self.pm.calls, len(self.events)), (1, 0, 1))
        [repo] = self.store.repos()
        self.assertIsNone(self.store.last_run(repo.id, "tracker"))
        repo_sum = repo_summary(self.store, repo, _now())
        self.assertEqual(list(repo_sum["sources"]), ["gitea"])
        self.assertNotIn("Plane", render_session(repo_sum, _now()))
        self.assertEqual([item["source"] for item in health(self.store, _now())["sources"]], ["gitea"])

    def test_removed_ledger_hides_earlier_plane_runs(self) -> None:
        self._sync(self._ref())
        shutil.rmtree(self.tmp / "work" / ".ledger")
        self._sync(self._ref(()))
        [repo] = self.store.repos()
        self.assertNotIn("Plane", render_session(repo_summary(self.store, repo, _now()), _now()))

    def test_no_token_is_skipped(self) -> None:
        outcomes = sync_repo(self.store, self._ref(), None, "", self.pm, PM_URL, _now, self.events.append, {})
        self.assertEqual(
            outcomes,
            [SyncOutcome("o/n", "gitea", "skipped", 0, "no_token"), SyncOutcome("o/n", "plane", "ok", 5, "")],
        )
        self.assertEqual(self._keys("issue"), [])
        self.assertEqual(self._keys("tracker_project"), ["HUB", "OPS"])
        self.assertEqual(self._run_count(), 2)

    def test_no_pm_is_skipped(self) -> None:
        outcomes = sync_repo(self.store, self._ref(), self.forge, FORGE_URL, None, "", _now, self.events.append, {})
        self.assertEqual(outcomes[1], SyncOutcome("o/n", "plane", "skipped", 0, "no_token"))
        self.assertEqual(self._keys("issue"), ["1", "2"])

    def test_source_url_change_closes_old_rows(self) -> None:
        ref = self._ref()
        self._sync(ref)
        self.forge.errors["list_runs"] = GiteaUnavailable("연결 실패")
        self.forge.issues = self.forge.issues[:1]
        self._sync(ref, forge_url="http://moved.invalid", pm_url="http://moved-pm.invalid")
        # 새 주소에서 반영에 성공한 종류만 옛 주소의 열린 행을 닫는다.
        for kind, expected in (
            ("repo", ["o/n"]),
            ("issue", ["1"]),
            ("pull", ["3"]),
            ("ci_run", ["11", "12", "13"]),
            ("tracker_project", ["HUB", "OPS"]),
            ("cycle", ["c1"]),
        ):
            self.assertEqual(self._keys(kind), expected, kind)
        closed = self.store.entities(self._repo_id(), "ci_run", states=("closed",))
        self.assertEqual(closed, [])
        del self.forge.errors["list_runs"]
        self._sync(ref, forge_url="http://moved.invalid", pm_url="http://moved-pm.invalid")
        self.assertEqual(self._keys("ci_run"), ["11", "12", "13"])
        self.assertEqual(len(self.store.entities(self._repo_id(), "ci_run", states=("closed",))), 3)

    def test_source_url_change_leaves_other_repo_and_skipped_source(self) -> None:
        ref = self._ref()
        self._sync(ref)
        other = RepoRef(str(self.tmp / "other"), "o", "other", "", ())
        sync_repo(self.store, other, self.forge, FORGE_URL, self.pm, PM_URL, _now, self.events.append, {})
        sync_repo(self.store, ref, None, "", None, "", _now, self.events.append, {})
        ids = {repo.name: repo.id for repo in self.store.repos()}
        self.assertEqual(len(self.store.entities(ids["n"], "issue")), 2)
        self._sync(ref, forge_url="http://moved.invalid")
        self.assertEqual(len(self.store.entities(ids["other"], "issue")), 2)
        self.assertEqual(len(self.store.entities(ids["n"], "issue")), 2)


class SyncPathsTest(_SyncCase):
    def test_broken_registered_clone_does_not_block_good_clone(self) -> None:
        good = _git_repo(self.tmp / "clone-good", "host:o/same.git")
        broken = _git_repo(self.tmp / "clone-broken", "host:o/same.git")
        repo_id = self.store.upsert_repo("o", "same", str(good), "")
        self.store.upsert_repo("o", "same", str(broken), "")
        (broken / ".ledger").mkdir()
        (broken / ".ledger" / "ledger.yml").write_text("invalid: [\n", encoding="utf-8")
        save_registry(self.state_dir, [str(good), str(broken)])
        [before_row] = self.store.repos()
        before_registry = load_registry(self.state_dir)
        env = {**home_env(self.tmp), "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "missing.yml")}
        outcomes = sync_paths(
            self.store,
            [str(good), str(broken)],
            lambda: (self.forge, FORGE_URL),
            lambda ws: (None, ""),
            _now,
            self.events.append,
            env=env,
        )
        self.assertEqual([(x.repo, x.result) for x in outcomes], [("o/same", "ok"), (str(broken), "failed")])
        [after_row] = self.store.repos()
        self.assertEqual((after_row.id, after_row.local_paths), (before_row.id, before_row.local_paths))
        self.assertEqual(load_registry(self.state_dir), before_registry)
        self.assertIsNotNone(self.store.last_run(repo_id, "forge"))

    def test_empty_db_gitlab_ssh_and_missing_https_sync_independently(self) -> None:
        ssh = _git_repo(self.tmp / "gitlab-ssh", "host:Group/Repo.git")
        https = _git_repo(self.tmp / "gitlab-https", "https://forge.invalid/lab/Group/Repo.git")
        for path in (ssh, https):
            save_config(
                LedgerConfig(method_version=1, workspace="", forge="gitlab", projects=[]),
                path / ".ledger" / "ledger.yml",
            )
        save_registry(self.state_dir, [str(ssh), str(https)])
        registry = load_registry(self.state_dir)
        env = {**home_env(self.tmp), "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "missing.yml")}
        outcomes = sync_paths(
            self.store,
            [str(ssh), str(https)],
            lambda: (self.forge, FORGE_URL),
            lambda ws: (None, ""),
            _now,
            self.events.append,
            env=env,
        )
        self.assertEqual(
            [(x.repo, x.source, x.result, x.error_kind) for x in outcomes],
            [("Group/Repo", "gitlab", "ok", ""), (str(https), "gitlab", "skipped", "no_token")],
        )
        [row] = self.store.repos()
        self.assertEqual((row.forge, row.local_paths), ("gitlab", (str(ssh),)))
        self.assertEqual(load_registry(self.state_dir), registry)

    def test_empty_db_different_host_same_name_processes_first(self) -> None:
        first = _git_repo(self.tmp / "first-host", "first.invalid:o/same.git")
        second = _git_repo(self.tmp / "second-host", "second.invalid:o/same.git")
        save_registry(self.state_dir, [str(first), str(second)])
        registry = load_registry(self.state_dir)
        env = {**home_env(self.tmp), "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "missing.yml")}
        outcomes = sync_paths(
            self.store,
            [str(first), str(second)],
            lambda: (self.forge, FORGE_URL),
            lambda ws: (None, ""),
            _now,
            self.events.append,
            env=env,
        )
        self.assertEqual([(x.repo, x.result) for x in outcomes], [("o/same", "ok"), (str(second), "failed")])
        [row] = self.store.repos()
        self.assertEqual(row.local_paths, (str(first),))
        self.assertEqual(load_registry(self.state_dir), registry)

    def test_switch_does_not_confuse_known_subgroup_suffix(self) -> None:
        root = _git_repo(self.tmp / "switch-root", "host:G/R.git")
        other = _git_repo(self.tmp / "known-subgroup", "host:Parent/G/R.git")
        save_config(
            LedgerConfig(method_version=1, workspace="", forge="gitlab", projects=[]), root / ".ledger" / "ledger.yml"
        )
        old_id = self.store.upsert_repo("G", "R", str(root), "")
        other_id = self.store.upsert_repo("Parent/G", "R", str(other), "", forge="gitlab")
        before_other = next(row for row in self.store.repos() if row.id == other_id)
        save_registry(self.state_dir, [str(root), str(other)])
        registry = load_registry(self.state_dir)
        env = {**home_env(self.tmp), "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "missing.yml")}
        outcomes = sync_paths(
            self.store,
            [str(root)],
            lambda: (self.forge, FORGE_URL),
            lambda ws: (None, ""),
            _now,
            self.events.append,
            env=env,
        )
        self.assertEqual([(x.repo, x.result) for x in outcomes], [("G/R", "ok")])
        rows = self.store.repos()
        self.assertEqual(next(row for row in rows if row.id == old_id).forge, "gitlab")
        self.assertEqual(next(row for row in rows if row.id == other_id), before_other)
        self.assertEqual(load_registry(self.state_dir), registry)

    def test_unrelated_unsupported_profile_does_not_block_target(self) -> None:
        target = _git_repo(self.tmp / "target-regression", "host:o/target.git")
        other = _git_repo(self.tmp / "unrelated-regression", "host:o/unrelated.git")
        profile = self.tmp / "unsupported.yml"
        profile.write_text(
            "profiles:\n  future:\n    storage: agent-memory\n    worklog: off\n"
            "    tracker:\n      kind: plane\n    forge:\n      kind: gitlab\n"
            "    instructions:\n      record: [save]\n      search: find\n"
            f"rules:\n  - path: {other}\n    profile: future\n",
            encoding="utf-8",
        )
        env = {**home_env(self.tmp), "FORGE_LEDGER_PROFILES_FILE": str(profile)}
        save_registry(self.state_dir, [str(other)])
        settings = hub_settings(target, env)
        ref = resolve_repo(target, env=env)
        self.assertEqual(registration_ref(self.store, ref, env, settings=settings, registry=[str(other)]), ref)
        outcomes = sync_paths(
            self.store,
            [str(target)],
            lambda: (self.forge, FORGE_URL),
            lambda ws: (None, ""),
            _now,
            self.events.append,
            env=env,
        )
        self.assertEqual([(item.source, item.result) for item in outcomes], [("gitea", "ok")])

    def test_unreadable_same_name_registered_candidate_rejected(self) -> None:
        target = _git_repo(self.tmp / "same-target", "host:o/same.git")
        other = _git_repo(self.tmp / "same-other", "other.invalid:o/same.git")
        (other / ".ledger").mkdir()
        (other / ".ledger" / "ledger.yml").write_text("bad: [\n", encoding="utf-8")
        env = {**home_env(self.tmp), "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "none.yml")}
        with self.assertRaisesRegex(RepoResolveError, "기존 연결을 확인할 수 없습니다"):
            registration_ref(
                self.store,
                resolve_repo(target, env=env),
                env,
                settings=hub_settings(target, env),
                registry=[str(other)],
            )

    def test_forge_switch_rejects_same_name_in_registry(self) -> None:
        target = _git_repo(self.tmp / "switch-target", "host:G/R.git")
        other = _git_repo(self.tmp / "switch-other", "other.invalid:G/R.git")
        save_config(
            LedgerConfig(method_version=1, workspace="", forge="gitlab", projects=[]), target / ".ledger" / "ledger.yml"
        )
        self.store.upsert_repo("G", "R", str(target), "")
        save_registry(self.state_dir, [str(target), str(other)])
        env = {**home_env(self.tmp), "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "none.yml")}
        before = (self.store.repos(), load_registry(self.state_dir))
        with self.assertRaisesRegex(RepoResolveError, "docs/gitlab.md"):
            register_repo(self.store, resolve_repo(target, env=env), env, settings=hub_settings(target, env))
        self.assertEqual((self.store.repos(), load_registry(self.state_dir)), before)

    def test_unrelated_config_read_failure_does_not_change_registration(self) -> None:
        target = _git_repo(self.tmp / "read-target", "host:o/target.git")
        other = _git_repo(self.tmp / "read-other", "other.invalid:o/unrelated.git")
        (other / ".ledger").mkdir()
        (other / ".ledger" / "ledger.yml").write_text("bad: [\n", encoding="utf-8")
        self.store.upsert_repo("o", "target", str(target), "")
        save_registry(self.state_dir, [str(target), str(other)])
        before = (self.store.repos(), load_registry(self.state_dir), self._run_count())
        env = {**home_env(self.tmp), "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "none.yml")}
        ref = resolve_repo(target, env=env)
        self.assertEqual(
            registration_ref(
                self.store, ref, env, settings=hub_settings(target, env), registry=load_registry(self.state_dir)
            ),
            ref,
        )
        self.assertEqual((self.store.repos(), load_registry(self.state_dir), self._run_count()), before)

    def test_same_host_different_api_connections_are_rejected(self) -> None:
        first = _git_repo(self.tmp / "api-first", "forge.invalid:Group/Repo.git")
        second = _git_repo(self.tmp / "api-second", "forge.invalid:Group/Repo.git")
        profile = self.tmp / "connections.yml"
        profile.write_text(
            "profiles:\n  first:\n    storage: repo-ledger\n    worklog: off\n"
            "    tracker:\n      kind: plane\n    forge:\n      kind: gitlab\n"
            "      url: https://forge.invalid/a\n      token_env: FIRST_TOKEN\n"
            "  second:\n    storage: repo-ledger\n    worklog: off\n"
            "    tracker:\n      kind: plane\n    forge:\n      kind: gitlab\n"
            "      url: https://forge.invalid/b\n      token_env: SECOND_TOKEN\n"
            f"rules:\n  - path: {first}\n    profile: first\n  - path: {second}\n    profile: second\n",
            encoding="utf-8",
        )
        env = {**home_env(self.tmp), "FORGE_LEDGER_PROFILES_FILE": str(profile)}
        register_repo(self.store, resolve_repo(first, env=env), env, settings=hub_settings(first, env))
        before = self.store.repos()
        with self.assertRaisesRegex(RepoResolveError, "충돌"):
            register_repo(self.store, resolve_repo(second, env=env), env, settings=hub_settings(second, env))
        self.assertEqual(self.store.repos(), before)

    def test_tracker_only_conflict_has_tracker_guidance(self) -> None:
        target = _git_repo(self.tmp / "tracker-target", "host:o/same.git")
        self.store.upsert_repo("o", "same", str(self.tmp / "tracker-other"), "", tracker="linear")
        env = {**home_env(self.tmp), "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "none.yml")}
        with self.assertRaisesRegex(RepoResolveError, "tracker 설정"):
            registration_ref(self.store, resolve_repo(target, env=env), env, settings=hub_settings(target, env))

    def test_gitlab_subgroup_relocation_preserves_source(self) -> None:
        old = _git_repo(self.tmp / "old-move", "forge.invalid:Group/Sub/Repo.git")
        new = _git_repo(self.tmp / "new-move", "forge.invalid:Group/Sub/Repo.git")
        for path in (old, new):
            save_config(
                LedgerConfig(method_version=1, workspace="", forge="gitlab", projects=[]),
                path / ".ledger" / "ledger.yml",
            )
        env = {
            **home_env(self.tmp),
            "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "profiles.yml"),
            "FORGE_LEDGER_GITLAB_URL": "https://forge.invalid/lab",
        }
        repo_id = self.store.upsert_repo("Group/Sub", "Repo", str(old), "", forge="gitlab")
        source = self.store.source_id("forge", env["FORGE_LEDGER_GITLAB_URL"])
        self.store.start_run(source, repo_id, "2026-11-25T00:00:00Z")
        shutil.rmtree(old)
        settings = hub_settings(new, env)
        ref = resolve_repo(new, env=env)
        bad_env = {**env, "FORGE_LEDGER_GITLAB_URL": "https://forge.invalid/other"}
        before = self.store.repos()
        with self.assertRaisesRegex(RepoResolveError, "충돌"):
            register_repo(self.store, ref, bad_env, settings=hub_settings(new, bad_env))
        self.assertEqual(self.store.repos(), before)
        moved_id, _ = register_repo(self.store, ref, env, settings=settings)
        self.assertEqual(moved_id, repo_id)
        self.assertEqual(self.store.last_source_id(moved_id, "forge"), source)

    def test_gitlab_move_with_no_history_or_current_url(self) -> None:
        for mode in ("no_history", "no_url"):
            with self.subTest(mode=mode):
                root = _git_repo(self.tmp / mode, f"forge.invalid:Group/{mode}.git")
                save_config(
                    LedgerConfig(method_version=1, workspace="", forge="gitlab", projects=[]),
                    root / ".ledger" / "ledger.yml",
                )
                env = {**home_env(self.tmp), "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "profiles.yml")}
                old = self.store.upsert_repo("Group", mode, str(self.tmp / (mode + "-gone")), "", forge="gitlab")
                if mode == "no_url":
                    source = self.store.source_id("forge", "https://forge.invalid/lab")
                    self.store.start_run(source, old, "2026-11-25T00:00:00Z")
                moved, _ = register_repo(self.store, resolve_repo(root, env=env), env, settings=hub_settings(root, env))
                self.assertEqual(moved, old)

    def test_forge_switch_rejects_multiple_paths_and_occupied_target(self) -> None:
        for mode in ("multiple", "occupied"):
            with self.subTest(mode=mode):
                root = _git_repo(self.tmp / (mode + "-switch"), f"forge.invalid:Group/{mode}.git")
                save_config(
                    LedgerConfig(method_version=1, workspace="", forge="gitlab", projects=[]),
                    root / ".ledger" / "ledger.yml",
                )
                env = {**home_env(self.tmp), "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "profiles.yml")}
                self.store.upsert_repo("Group", mode, str(root), "")
                if mode == "multiple":
                    self.store.upsert_repo("Group", mode, str(self.tmp / "another"), "")
                else:
                    self.store.upsert_repo("Group", mode, str(self.tmp / "occupied"), "", forge="gitlab")
                before = self.store.repos()
                with self.assertRaisesRegex(RepoResolveError, "docs/gitlab.md"):
                    register_repo(self.store, resolve_repo(root, env=env), env, settings=hub_settings(root, env))
                self.assertEqual(self.store.repos(), before)

    def test_forge_switch_conflict_leaves_registry_and_makes_no_requests(self) -> None:
        from tests.gitlab_fake import FakeGitLab

        fake = FakeGitLab()
        self.addCleanup(fake.close)
        root = _git_repo(self.tmp / "collision-switch", "forge.invalid:Group/Repo.git")
        save_config(
            LedgerConfig(method_version=1, workspace="", forge="gitlab", projects=[]),
            root / ".ledger" / "ledger.yml",
        )
        self.store.upsert_repo("Group", "Repo", str(root), "")
        self.store.upsert_repo("Group", "Repo", str(self.tmp / "other-clone"), "")
        save_registry(self.state_dir, [str(root)])
        before = (self.store.repos(), load_registry(self.state_dir), self._run_count())
        env = {
            **home_env(self.tmp),
            "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "profiles.yml"),
            "FORGE_LEDGER_STATE_DIR": str(self.state_dir),
            "FORGE_LEDGER_GITLAB_URL": fake.base_url,
            "FORGE_LEDGER_GITLAB_TOKEN": fake.token,
        }
        rc, _, err = self._gitlab_cli(env, "sync", "--repo", str(root))
        self.assertEqual(rc, 1)
        self.assertIn("docs/gitlab.md", err)
        self.assertEqual((self.store.repos(), load_registry(self.state_dir), self._run_count()), before)
        self.assertEqual(fake.paths, [])

    def test_missing_gitlab_path_uses_standard_source(self) -> None:
        gone = str(self.tmp / "missing-gitlab")
        self.store.upsert_repo("Group/Sub", "Repo", gone, "", forge="gitlab")
        env = {
            **home_env(self.tmp),
            "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "profiles.yml"),
            "FORGE_LEDGER_GITLAB_URL": "https://forge.invalid/lab",
        }
        outcomes = sync_paths(
            self.store, [gone], lambda: (None, ""), lambda workspace: (None, ""), _now, self.events.append, env=env
        )
        [missing] = outcomes
        self.assertEqual((missing.source, missing.error_kind), ("gitlab", "path_missing"))

    def _gitlab_cli(self, env: dict[str, str], *args: str) -> tuple[int, str, str]:
        from ledger.cli import main

        out, err = io.StringIO(), io.StringIO()
        previous = Path.cwd()
        os.chdir(self.tmp)
        try:
            with (
                redirect_stdout(out),
                redirect_stderr(err),
            ):
                code = main(list(args), env=env)
        finally:
            os.chdir(previous)
        return code, out.getvalue(), err.getvalue()

    def test_first_ssh_sync_skips_when_registered_https_clone_has_no_url(self) -> None:
        from tests.gitlab_fake import FakeGitLab

        fake = FakeGitLab()
        self.addCleanup(fake.close)
        old = _git_repo(self.tmp / "old", "https://forge.invalid/lab/Group/Repo.git")
        new = _git_repo(self.tmp / "new", "forge.invalid:Group/Repo.git")
        for root in (old, new):
            save_config(
                LedgerConfig(method_version=1, workspace="", forge="gitlab", projects=[]),
                root / ".ledger" / "ledger.yml",
            )
        repo_id = self.store.upsert_repo("Group", "Repo", str(old), "", forge="gitlab")
        source = self.store.source_id("forge", fake.base_url)
        self.store.start_run(source, repo_id, "2026-11-25T00:00:00Z")
        save_registry(self.state_dir, [str(old)])
        before_runs = self._run_count()
        before = load_registry(self.state_dir)
        with closing(sqlite3.connect(self.store.path)) as conn:
            before_database = list(conn.iterdump())
        env = {
            **home_env(self.tmp),
            "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "profiles.yml"),
            "FORGE_LEDGER_STATE_DIR": str(self.state_dir),
        }
        rc, out, err = self._gitlab_cli(env, "sync", "--repo", str(new))
        self.assertEqual(rc, 0, err)
        self.assertIn("gitlab: skipped (no_token)", out)
        events = [json.loads(line) for line in err.splitlines()]
        self.assertEqual([(e["source"], e["result"], e["api_calls"]) for e in events], [("gitlab", "skipped", 0)])
        self.assertEqual((self._run_count(), load_registry(self.state_dir)), (before_runs, before))
        self.assertEqual(fake.paths, [])
        with closing(sqlite3.connect(self.store.path)) as conn:
            self.assertEqual(list(conn.iterdump()), before_database)

        previous = Path.cwd()
        os.chdir(new)
        try:
            from ledger.cli import main

            output, errors = io.StringIO(), io.StringIO()
            with redirect_stdout(output), redirect_stderr(errors):
                full_rc = main(["sync"], env=env)
        finally:
            os.chdir(previous)
        self.assertEqual(full_rc, 0, errors.getvalue())
        for path in (old, new):
            self.assertIn(f"{path} gitlab: skipped (no_token)", output.getvalue())
        full_events = [json.loads(line) for line in errors.getvalue().splitlines()]
        self.assertEqual(
            [(event["source"], event["result"], event["api_calls"]) for event in full_events],
            [("gitlab", "skipped", 0), ("gitlab", "skipped", 0)],
        )
        self.assertEqual((self._run_count(), load_registry(self.state_dir)), (before_runs, before))
        self.assertEqual(fake.paths, [])

        with closing(sqlite3.connect(self.store.path)) as conn:
            self.assertEqual(list(conn.iterdump()), before_database)

    def test_full_sync_skips_unrelated_https_path_without_url_and_syncs_ssh_repo(self) -> None:
        from tests.gitlab_fake import FakeGitLab

        fake = FakeGitLab()
        self.addCleanup(fake.close)
        bad = _git_repo(self.tmp / "bad-https", "https://forge.invalid/lab/Other/Repo.git")
        good = _git_repo(self.tmp / "good-ssh", "forge.invalid:Group/Repo.git")
        save_config(
            LedgerConfig(method_version=1, workspace="", forge="gitlab", projects=[]), bad / ".ledger" / "ledger.yml"
        )
        profile = self.tmp / "profiles.yml"
        profile.write_text(
            f"profiles:\n  named:\n    storage: repo-ledger\n    worklog: off\n"
            f"    tracker:\n      kind: plane\n    forge:\n      kind: gitlab\n"
            f"      url: {fake.base_url}\n      token_env: TEST_GITLAB_TOKEN\n"
            f"rules:\n  - path: {good}\n    profile: named\n",
            encoding="utf-8",
        )
        env = {
            **home_env(self.tmp),
            "FORGE_LEDGER_PROFILES_FILE": str(profile),
            "FORGE_LEDGER_STATE_DIR": str(self.state_dir),
            "TEST_GITLAB_TOKEN": fake.token,
        }
        save_registry(self.state_dir, [str(bad)])
        base = "/api/v4/projects/Group%2FRepo"
        for _ in range(2):
            fake.respond(base, 200, {"path_with_namespace": "Group/Repo"})
            fake.respond(base + "/issues?state=opened&scope=all&page=1&per_page=50", 200, [])
            fake.respond(base + "/merge_requests?state=opened&scope=all&page=1&per_page=50", 200, [])
            fake.respond(base + "/pipelines?order_by=id&sort=desc&page=1&per_page=50", 200, [])
        rc, out, err = self._gitlab_cli(env, "sync", "--repo", str(good))
        self.assertEqual(rc, 0, err)
        self.assertIn("Group/Repo gitlab: ok", out)
        rc, out, err = self._gitlab_cli(env, "sync")
        self.assertEqual(rc, 0, err)
        self.assertIn("Group/Repo gitlab: ok", out)
        events = [json.loads(line) for line in err.splitlines()]
        skipped = [e for e in events if e["source"] == "gitlab" and e["result"] == "skipped"]
        self.assertEqual(len(skipped), 1)
        self.assertIn(f"{bad} gitlab: skipped (no_token)", out)

    def test_gitlab_clones_share_identity_and_reject_other_connection(self) -> None:
        env = {
            **home_env(self.tmp),
            "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "profiles.yml"),
            "FORGE_LEDGER_GITLAB_URL": "https://forge.invalid/lab",
        }
        ssh = _git_repo(self.tmp / "ssh", "ssh://FORGE.invalid:2222/Group/Sub/Repo.git")
        https = _git_repo(self.tmp / "https", "https://forge.invalid:8443/lab/Group/Sub/Repo.git")
        for path in (ssh, https):
            save_config(
                LedgerConfig(method_version=1, workspace="ws", forge="gitlab", projects=[]),
                path / ".ledger" / "ledger.yml",
            )
        ssh_id, _ = register_repo(self.store, resolve_repo(ssh, env=env), env, settings=hub_settings(ssh, env))
        https_id, _ = register_repo(self.store, resolve_repo(https, env=env), env, settings=hub_settings(https, env))
        [row] = self.store.repos()
        self.assertEqual((ssh_id, https_id, len(row.local_paths)), (ssh_id, ssh_id, 2))
        other = _git_repo(self.tmp / "other", "other.invalid:Group/Sub/Repo.git")
        save_config(
            LedgerConfig(method_version=1, workspace="ws", forge="gitlab", projects=[]),
            other / ".ledger" / "ledger.yml",
        )
        before = self.store.repos()
        with self.assertRaisesRegex(RepoResolveError, "충돌"):
            register_repo(self.store, resolve_repo(other, env=env), env, settings=hub_settings(other, env))
        self.assertEqual(self.store.repos(), before)

    def test_explicit_forge_switch_keeps_single_row(self) -> None:
        root = _git_repo(self.tmp / "switch", "forge.invalid:Group/Repo.git")
        env = {**home_env(self.tmp), "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "profiles.yml")}
        old_id = self.store.upsert_repo("Group", "Repo", str(root), "ws")
        save_config(
            LedgerConfig(method_version=1, workspace="ws", forge="gitlab", projects=[]),
            root / ".ledger" / "ledger.yml",
        )
        settings = hub_settings(root, env)
        ref = resolve_repo(root, env=env)
        moved_id, _ = register_repo(self.store, ref, env, settings=settings)
        self.assertEqual(moved_id, old_id)
        [single_after] = self.store.repos()
        self.assertEqual(
            (single_after.id, single_after.forge, single_after.local_paths), (old_id, "gitlab", (str(root),))
        )
        repeated_id, _ = register_repo(self.store, ref, env, settings=settings)
        self.assertEqual((repeated_id, self.store.repos()), (old_id, [single_after]))

    def test_missing_url_continues_other_paths(self) -> None:
        bad = _git_repo(self.tmp / "missing", "https://forge.invalid/lab/group/repo.git")
        good = _git_repo(self.tmp / "good", "git@host:o/good.git")
        save_config(
            LedgerConfig(
                method_version=1, workspace="ws", forge="gitlab", projects=[PlaneProject("APP", "Project", True)]
            ),
            bad / ".ledger" / "ledger.yml",
        )
        outcomes = self._sync_paths([str(bad), str(good)])
        self.assertEqual(outcomes[0], SyncOutcome(str(bad), "gitlab", "skipped", 0, "no_token"))
        self.assertTrue(
            any(item.repo == "o/good" and item.source == "gitea" and item.result == "ok" for item in outcomes)
        )
        self.assertEqual([row.name for row in self.store.repos()], ["good"])

    def test_missing_url_only_affects_comparable_registered_paths(self) -> None:
        env = {**home_env(self.tmp), "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "profiles.yml")}
        endpoint = "git@" + "forge.invalid"
        root = _git_repo(self.tmp / "target", f"{endpoint}:Group/Repo.git")
        other = _git_repo(self.tmp / "other", "https://forge.invalid/lab/Else/Other.git")
        config = LedgerConfig(
            method_version=1, workspace="ws", forge="gitlab", projects=[PlaneProject("APP", "Project", True)]
        )
        save_config(config, root / ".ledger" / "ledger.yml")
        settings = hub_settings(root, env)
        ref = RepoRef(str(root), "Group", "Repo", "ws", ("APP",), forge="gitlab")
        self.assertEqual(registration_ref(self.store, ref, env, settings=settings, registry=[str(other)]), ref)
        subprocess.run(
            ["git", "remote", "set-url", "origin", "https://forge.invalid/lab/Group/Repo.git"],
            cwd=other,
            check=True,
            capture_output=True,
        )
        save_config(config, other / ".ledger" / "ledger.yml")
        with self.assertRaises(MissingForgeUrl):
            registration_ref(self.store, ref, env, settings=settings, registry=[str(other)])

    def test_missing_gitlab_url_skips_new_and_registered(self) -> None:
        env = {**home_env(self.tmp), "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "profiles.yml")}
        for registered in (False, True):
            root = _git_repo(self.tmp / str(registered), "https://forge.invalid/lab/Group/Repo.git")
            config = LedgerConfig(
                method_version=1, workspace="ws", forge="gitlab", projects=[PlaneProject("APP", "Project", True)]
            )
            save_config(config, root / ".ledger" / "ledger.yml")
            if registered:
                self.store.upsert_repo("Group", "Repo", str(root), "ws", forge="gitlab")
            before = self.store.repos()
            events: list[dict[str, Any]] = []
            with patch.object(self.store, "upsert_repo") as write:
                outcomes = sync_paths(
                    self.store,
                    [str(root)],
                    lambda: self.fail("forge requested"),
                    lambda _: self.fail("tracker requested"),
                    _now,
                    events.append,
                    env=env,
                )
            self.assertEqual(outcomes, [SyncOutcome(str(root), "gitlab", "skipped", 0, "no_token")])
            self.assertEqual(self.store.repos(), before)
            write.assert_not_called()
            self.assertEqual(
                (events[0]["source"], events[0]["correlation_id"], events[0]["api_calls"]), ("gitlab", "", 0)
            )
            self.assertEqual(self._run_count(), 0)

    def _sync_paths(self, paths: list[str]) -> list[SyncOutcome]:
        self.forge_made = 0
        self.workspaces: list[str] = []

        def make_forge() -> tuple[FakeForge, str]:
            self.forge_made += 1
            return self.forge, FORGE_URL

        def make_pm(workspace: str) -> tuple[FakePm, str]:
            self.workspaces.append(workspace)
            return self.pm, PM_URL

        return sync_paths(
            self.store,
            paths,
            make_forge,
            make_pm,
            _now,
            self.events.append,
            env={**state_env(self.tmp), "FORGE_LEDGER_GITEA_URL": FORGE_URL, "FORGE_LEDGER_PLANE_URL": PM_URL},
        )

    def _synced_then_removed(self, name: str, keys: tuple[str, ...]) -> str:
        """한 번 대조한 저장소의 폴더를 지우고 그 경로를 돌려준다."""
        root = _git_repo(self.tmp / name, f"git@host:o/{name}.git")
        if keys:
            _write_ledger(root, keys)
        self._sync_paths([str(root)])
        shutil.rmtree(root)
        self.events.clear()
        return str(root)

    def _ids(self) -> dict[str, int]:
        return {repo.name: repo.id for repo in self.store.repos()}

    def test_reregister_preserves_roles_and_rejects_collisions(self) -> None:
        root = _git_repo(self.tmp / "preserved", "git@host:o/n.git")
        original_roles = ("gitlab", "linear")
        self.store.upsert_repo("o", "n", str(root), "ws", forge=original_roles[0], tracker=original_roles[1])
        existing_id = self.store.repos()[0].id
        repo_id, _ = register_repo(self.store, RepoRef(str(root), "o", "n", "", ()), {})
        self.assertEqual(repo_id, existing_id)
        self.assertEqual([(r.forge, r.tracker) for r in self.store.repos()], [original_roles])
        collision_writes: list[str] = []
        missing_path_requests: list[str] = []
        with patch.object(self.store, "upsert_repo", side_effect=lambda *a, **k: collision_writes.append("write")):
            outcomes = sync_paths(
                self.store,
                [str(root)],
                lambda: (missing_path_requests.append("forge"), ""),
                lambda ws: (missing_path_requests.append("tracker"), ""),
                _now,
                self.events.append,
                env=state_env(self.tmp),
            )
        self.assertEqual(outcomes, [SyncOutcome(str(root), "", "failed", 0, "error")])
        registered = _git_repo(self.tmp / "registered", "git@host:o/other.git")
        self.store.upsert_repo("o", "other", str(registered), "")
        collision = _git_repo(self.tmp / "collision", "git@other-host:o/other.git")
        before_collision = self.store.repos()
        with self.assertRaisesRegex(RepoResolveError, "충돌"):
            register_repo(self.store, RepoRef(str(collision), "o", "other", "", ()), {})
        collision_outcomes = self._sync_paths([str(collision)])
        self.assertEqual(self.store.repos(), before_collision)
        self.assertEqual(collision_outcomes, [SyncOutcome(str(collision), "", "failed", 0, "error")])
        self.assertEqual((self.forge.calls, self.pm.calls), (0, 0))
        shutil.rmtree(root)
        sync_paths(
            self.store,
            [str(root)],
            lambda: (missing_path_requests.append("forge"), ""),
            lambda ws: (missing_path_requests.append("tracker"), ""),
            _now,
            self.events.append,
            env=state_env(self.tmp),
        )
        same_path_rows = [r for r in self.store.repos() if str(root) in r.local_paths]
        self.assertEqual((collision_writes, missing_path_requests), ([], []))
        self.assertEqual([(r.forge, r.tracker) for r in same_path_rows], [original_roles])

    def test_path_missing_skipped(self) -> None:
        gone = self._synced_then_removed("gone", ("HUB",))
        good = _git_repo(self.tmp / "good", "git@host:o/n.git")
        outcomes = self._sync_paths([gone, str(good)])
        self.assertEqual(
            outcomes[:2], [SyncOutcome("o/gone", s, "skipped", 0, "path_missing") for s in ("gitea", "plane")]
        )
        self.assertEqual([(o.repo, o.source, o.result) for o in outcomes[2:]], [("o/n", "gitea", "ok")])
        repo_id = self._ids()["gone"]
        for source, line in zip(("gitea", "plane"), self.events):
            run = self.store.last_run(repo_id, {"gitea": "forge", "plane": "tracker"}[source])
            assert run is not None
            self.assertEqual(
                (run.result, run.error_kind, run.api_calls, run.finished_at),
                ("skipped", "path_missing", 0, "2026-11-25T01:02:03Z"),
            )
            good_run = self.store.last_good_run(repo_id, {"gitea": "forge", "plane": "tracker"}[source])
            assert good_run is not None
            self.assertEqual(good_run.result, "ok")
            self.assertEqual(set(line), LOG_KEYS | {"repo", "error_kind"})
            self.assertEqual(
                (line["source"], line["repo"], line["result"], line["error_kind"], line["level"]),
                (source, "o/gone", "skipped", "path_missing", "warning"),
            )
        # 첫 대조가 run-1·2를 썼으므로 건너뛴 실행은 run-3·4다.
        self.assertEqual([line["correlation_id"] for line in self.events[:2]], ["run-3", "run-4"])
        self.assertNotIn(gone, json.dumps(self.events))
        # 건너뛴 저장소의 이전 행은 닫지 않는다.
        self.assertEqual(len(self.store.entities(repo_id, "issue")), 2)
        self.assertEqual([e.ext_key for e in self.store.entities(repo_id, "tracker_project")], ["HUB"])

    def test_path_missing_uses_current_source_and_stored_form_of_path(self) -> None:
        gone = self._synced_then_removed("gone", ("HUB",))
        outcomes = self._sync_paths([gone + "/"])
        self.assertEqual([o.error_kind for o in outcomes], ["path_missing", "path_missing"])
        self.assertEqual((self.forge_made, self.workspaces), (0, []))
        conn = sqlite3.connect(self.store.path)
        try:
            [(sources,)] = conn.execute("SELECT COUNT(*) FROM source").fetchall()
        finally:
            conn.close()
        self.assertEqual(sources, 2)  # 첫 대조와 같은 주소의 source를 쓴다

    def test_missing_default_prefers_previous_sources(self) -> None:
        from ledger.hubstore import url_digest

        for mode in ("absent", "empty_selectors"):
            with self.subTest(mode=mode):
                gone = self._synced_then_removed(mode, ("HUB",))
                profile = self.tmp / f"{mode}.yml"
                if mode == "empty_selectors":
                    profile.write_text(
                        "profiles:\n  named:\n    storage: repo-ledger\n    worklog: off\n    tracker:\n      kind: plane\n    forge:\n      kind: gitea\n",
                        encoding="utf-8",
                    )
                env = {
                    **state_env(self.tmp),
                    "FORGE_LEDGER_PROFILES_FILE": str(profile),
                    "FORGE_LEDGER_GITEA_URL": "http://new-forge.invalid",
                    "FORGE_LEDGER_PLANE_URL": "http://new-pm.invalid",
                }
                requests: list[str] = []
                outcomes = sync_paths(
                    self.store,
                    [gone],
                    lambda: (requests.append("forge"), ""),
                    lambda ws: (requests.append("tracker"), ""),
                    _now,
                    self.events.append,
                    env=env,
                )
                repo_id = self._ids()[mode]
                with closing(sqlite3.connect(self.store.path)) as conn:
                    rows = conn.execute(
                        "SELECT s.kind, s.base_url_digest FROM sync_run r JOIN source s ON s.id = r.source_id "
                        "WHERE r.repo_id = ? AND r.result = 'skipped' ORDER BY r.id",
                        (repo_id,),
                    ).fetchall()
                self.assertEqual(
                    rows,
                    [
                        ("forge", url_digest(FORGE_URL)),
                        ("tracker", url_digest(PM_URL)),
                    ],
                )
                self.assertEqual(requests, [])
                self.assertEqual([outcome.result for outcome in outcomes], ["skipped", "skipped"])

    def test_missing_uses_standard_address_only_for_role_without_history(self) -> None:
        gone = str(self.tmp / "missing")
        repo_id = self.store.upsert_repo("o", "missing", gone, "ws")
        old = self.store.source_id("forge", FORGE_URL + "/previous")
        self.store.start_run(old, repo_id, "2026-11-24T00:00:00Z")
        self._sync_paths([gone])
        self.assertEqual(self.store.last_source_id(repo_id, "forge"), old)
        self.assertEqual(self.store.last_source_id(repo_id, "tracker"), self.store.source_id("tracker", PM_URL))

    def test_missing_with_rules_uses_history_without_new_source(self) -> None:
        gone = self._synced_then_removed("rules", ("HUB",))
        repo_id = self._ids()["rules"]
        previous = [self.store.last_source_id(repo_id, role) for role in ("forge", "tracker")]
        profile = self.tmp / "rules.yml"
        profile.write_text(
            f"profiles:\n  named:\n    storage: repo-ledger\n    worklog: off\n    tracker:\n      kind: plane\n    forge:\n      kind: gitea\n"
            f"rules:\n  - path: {gone}\n    profile: named\n",
            encoding="utf-8",
        )
        env = {
            **state_env(self.tmp),
            "FORGE_LEDGER_PROFILES_FILE": str(profile),
            "FORGE_LEDGER_GITEA_URL": "http://new-forge.invalid",
            "FORGE_LEDGER_PLANE_URL": "http://new-pm.invalid",
        }
        with closing(sqlite3.connect(self.store.path)) as conn:
            before = conn.execute("SELECT COUNT(*) FROM source").fetchone()[0]
        requests: list[str] = []
        sync_paths(
            self.store,
            [gone],
            lambda: (requests.append("forge"), ""),
            lambda ws: (requests.append("tracker"), ""),
            _now,
            self.events.append,
            env=env,
        )
        with closing(sqlite3.connect(self.store.path)) as conn:
            ids = [
                r[0]
                for r in conn.execute(
                    "SELECT source_id FROM sync_run WHERE repo_id = ? AND result = 'skipped' ORDER BY id", (repo_id,)
                )
            ]
            after = conn.execute("SELECT COUNT(*) FROM source").fetchone()[0]
        self.assertEqual((ids, before, requests), (previous, after, []))

    def test_unreadable_profile_uses_history_without_creating_sources(self) -> None:
        gone = self._synced_then_removed("unreadable", ("HUB",))
        repo_id = self._ids()["unreadable"]
        previous = [self.store.last_source_id(repo_id, role) for role in ("forge", "tracker")]
        with closing(sqlite3.connect(self.store.path)) as conn:
            before = conn.execute("SELECT COUNT(*) FROM source").fetchone()[0]
        requests: list[str] = []
        with patch("ledger.hubsync.load_profiles", side_effect=OSError("unreadable")):
            outcomes = sync_paths(
                self.store,
                [gone],
                lambda: (requests.append("forge"), ""),
                lambda ws: (requests.append("tracker"), ""),
                _now,
                self.events.append,
                env={**state_env(self.tmp), "FORGE_LEDGER_GITEA_URL": "http://other.invalid"},
            )
        with closing(sqlite3.connect(self.store.path)) as conn:
            after = conn.execute("SELECT COUNT(*) FROM source").fetchone()[0]
        self.assertEqual([self.store.last_source_id(repo_id, role) for role in ("forge", "tracker")], previous)
        self.assertEqual((after, requests), (before, []))
        self.assertEqual([outcome.result for outcome in outcomes], ["skipped", "skipped"])

    def test_missing_path_uses_role_history_without_making_connections(self) -> None:
        gone = self._synced_then_removed("gone", ("HUB",))
        repo_id = self._ids()["gone"]
        existing_ids = [self.store.last_source_id(repo_id, role) for role in ("forge", "tracker")]
        empty_id = self.store.upsert_repo("o", "empty", str(self.tmp / "empty"), "ws")
        self.assertIsNone(self.store.last_source_id(empty_id, "tracker"))
        with closing(sqlite3.connect(self.store.path)) as conn:
            source_count_before = conn.execute("SELECT COUNT(*) FROM source").fetchone()[0]
        profile = self.tmp / "history-profile.yml"
        profile.write_text(
            f"profiles:\n  named:\n    storage: repo-ledger\n    worklog: off\n    tracker:\n      kind: plane\n    forge:\n      kind: gitea\n"
            f"rules:\n  - path: {gone}\n    profile: named\n",
            encoding="utf-8",
        )
        missing_requests: list[str] = []
        runs_before = self._run_count()
        outcomes = sync_paths(
            self.store,
            [gone, str(self.tmp / "empty")],
            lambda: (missing_requests.append("forge"), ""),
            lambda ws: (missing_requests.append("tracker"), ""),
            _now,
            self.events.append,
            env={**state_env(self.tmp), "FORGE_LEDGER_PROFILES_FILE": str(profile)},
            adapters_for=lambda settings: (None, "", None, ""),
        )
        with closing(sqlite3.connect(self.store.path)) as conn:
            skipped_source_ids = [
                row[0]
                for row in conn.execute(
                    "SELECT source_id FROM sync_run WHERE repo_id = ? AND result = 'skipped' ORDER BY id", (repo_id,)
                )
            ]
            source_count_after = conn.execute("SELECT COUNT(*) FROM source").fetchone()[0]
        self.assertEqual(
            (skipped_source_ids, source_count_after, missing_requests), (existing_ids, source_count_before, [])
        )
        self.assertEqual(outcomes[-1].source, "")
        self.assertIsNone(self.store.last_run(empty_id, "forge"))
        self.assertIsNone(self.store.last_run(empty_id, "tracker"))
        line = self.events[-1]
        self.assertEqual(
            (line["repo"], line["source"], line["correlation_id"], line["error_kind"]),
            ("o/empty", "", "", "path_missing"),
        )
        self.assertEqual(self._run_count(), runs_before + 2)

    def test_path_missing_without_plane_workspace_records_gitea_only(self) -> None:
        gone = self._synced_then_removed("gone", ())
        outcomes = self._sync_paths([gone])
        self.assertEqual(outcomes, [SyncOutcome("o/gone", "gitea", "skipped", 0, "path_missing")])
        self.assertEqual(self.workspaces, [])
        self.assertIsNone(self.store.last_run(self._ids()["gone"], "tracker"))

    def test_gone_clone_does_not_hide_live_clone_result(self) -> None:
        clones = [_git_repo(self.tmp / name, "git@host:o/n.git") for name in ("a", "b")]
        for clone in clones:
            _write_ledger(clone, ("HUB",))
        live, gone = (str(clone) for clone in clones)
        self._sync_paths([live, gone])
        shutil.rmtree(gone)
        for name in ("get_repo", "list_open_issues", "list_open_pulls", "list_runs", "list_default_branch_commits"):
            self.forge.errors[name] = GiteaError("형식 오류")
        # 살아 있는 경로를 함께 넘기지 않아도(일부 경로만 대조) 저장소의 다른 경로를 확인한다.
        for paths in ([live, gone], [gone]):
            self._sync_paths([live])
            runs_before = self._run_count()
            self.events.clear()
            outcomes = self._sync_paths(paths)
            self.assertEqual(outcomes[-1], SyncOutcome("o/n", "", "skipped", 0, "path_missing"), paths)
            self.assertEqual(self._run_count() - runs_before, 2 * (len(paths) - 1), paths)
            gitea = self.store.last_run(self._repo_id(), "forge")
            plane = self.store.last_run(self._repo_id(), "tracker")
            assert gitea is not None and plane is not None
            self.assertEqual((gitea.result, gitea.error_kind, plane.result), ("failed", "error", "ok"), paths)
            line = self.events[-1]
            self.assertEqual(
                (line["repo"], line["source"], line["correlation_id"], line["error_kind"]),
                ("o/n", "", "", "path_missing"),
            )
        shutil.rmtree(live)
        outcomes = self._sync_paths([gone])
        self.assertEqual(outcomes, [SyncOutcome("o/n", s, "skipped", 0, "path_missing") for s in ("gitea", "plane")])
        for source in ("gitea", "plane"):
            run = self.store.last_run(self._repo_id(), {"gitea": "forge", "plane": "tracker"}[source])
            assert run is not None
            self.assertEqual((run.result, run.error_kind), ("skipped", "path_missing"), source)

    def test_never_synced_missing_path_has_no_run(self) -> None:
        gone = str(self.tmp / "never")
        outcomes = self._sync_paths([gone])
        self.assertEqual(outcomes, [SyncOutcome(gone, "", "skipped", 0, "path_missing")])
        self.assertEqual(self._run_count(), 0)
        [line] = self.events
        self.assertEqual(set(line), LOG_KEYS | {"error_kind"})
        self.assertNotIn(gone, json.dumps(line))

    def test_unresolvable_path_does_not_stop_others(self) -> None:
        plain = self.tmp / "plain"
        _git_repo(plain, "https://host/only")
        good = _git_repo(self.tmp / "good", "git@host:o/n.git")
        outcomes = self._sync_paths([str(plain), str(good)])
        self.assertEqual(outcomes[0], SyncOutcome(str(plain), "", "failed", 0, "error"))
        self.assertEqual(set(self.events[0]), LOG_KEYS)
        self.assertEqual([o.result for o in outcomes[1:]], ["ok"])

    def test_broken_git_config_does_not_stop_next_path(self) -> None:
        broken = _git_repo(self.tmp / "broken", "git@host:o/broken.git")
        (broken / ".git" / "config").write_text("[broken\n", encoding="utf-8")
        good = _git_repo(self.tmp / "good", "git@host:o/n.git")
        outcomes = self._sync_paths([str(broken), str(good)])
        self.assertEqual(outcomes[0].result, "failed")
        self.assertEqual([outcome.result for outcome in outcomes[1:]], ["ok"])

    def test_adapters_are_made_once_per_workspace(self) -> None:
        paths = [str(_git_repo(self.tmp / name, f"git@host:o/{name}.git")) for name in ("a", "b", "c")]
        for path in paths[:2]:
            _write_ledger(Path(path), ("HUB",))
        self._sync_paths(paths)
        self.assertEqual(self.forge_made, 1)
        self.assertEqual(self.workspaces, ["ws", ""])

    def test_remote_credentials_never_stored(self) -> None:
        secret = "s3" + "cret"
        repo = _git_repo(self.tmp / "clone", f"http://user:{secret}@host/o/n.git")
        broken = _git_repo(self.tmp / "broken", f"http://user:{secret}@host/only")
        paths = [str(repo), str(broken)]
        save_registry(self.state_dir, paths)
        self.forge.errors["list_runs"] = GiteaError(f"http://user:{secret}@host 실패")
        stream = io.StringIO()
        outcomes = sync_paths(
            self.store,
            paths,
            lambda: (self.forge, FORGE_URL),
            lambda _: (self.pm, PM_URL),
            _now,
            json_logger(stream),
            env=state_env(self.tmp),
        )
        self.assertEqual(len(outcomes), 2)
        self.assertTrue(stream.getvalue())
        stored = {path.name: path.read_bytes() for path in self.state_dir.iterdir()}
        stored["log"] = stream.getvalue().encode("utf-8")
        stored["outcomes"] = repr(outcomes).encode("utf-8")
        for name, content in stored.items():
            self.assertNotIn(secret.encode(), content, name)
            self.assertNotIn(b"user:", content, name)


class MonorepoPathsTest(_SyncCase):
    """같은 `owner/name`의 두 경로. `.ledger`는 하위 폴더에만 있다."""

    def setUp(self) -> None:
        super().setUp()
        self.upper = _git_repo(self.tmp / "mono", "git@host:o/n.git")
        self.lower = self.upper / "tool"
        _write_ledger(self.lower, ("HUB",))

    def _sync_paths(self, *roots: Path) -> list[SyncOutcome]:
        self.events.clear()
        return sync_paths(
            self.store,
            [str(root) for root in roots],
            lambda: (self.forge, FORGE_URL),
            lambda _: (self.pm, PM_URL),
            _now,
            self.events.append,
            env=state_env(self.tmp),
        )

    def _assert_plane_kept(self, label: object, result: str = "ok") -> None:
        [repo] = self.store.repos()
        self.assertEqual(repo.tracker_workspace, "ws", label)
        self.assertEqual((self._keys("tracker_project"), self._keys("cycle")), (["HUB"], ["c1"]), label)
        run = self.store.last_run(repo.id, "tracker")
        assert run is not None
        self.assertEqual(run.result, result, label)
        self.assertNotIn("no_ledger", [line.get("error_kind") for line in self.events], label)

    def test_path_without_ledger_keeps_plane_rows_in_any_order(self) -> None:
        self._sync_paths(self.lower)
        for roots in ((self.lower, self.upper), (self.upper, self.lower), (self.upper,)):
            outcomes = self._sync_paths(*roots)
            self.assertEqual([o.source for o in outcomes].count("plane"), len(roots) - 1, roots)
            self._assert_plane_kept(roots)

    def test_plane_outage_keeps_previous_rows(self) -> None:
        self._sync_paths(self.upper, self.lower)
        self.pm.errors["list_project_infos"] = PlaneUnavailable("연결 실패")
        for roots in ((self.lower, self.upper), (self.upper, self.lower)):
            self._sync_paths(*roots)
            self._assert_plane_kept(roots, "failed")

    def test_unreadable_ledger_in_other_path_keeps_plane_rows(self) -> None:
        self._sync_paths(self.upper, self.lower)
        (self.lower / ".ledger" / "ledger.yml").write_text("method_version: x\n", encoding="utf-8")
        self._sync_paths(self.upper)
        self._assert_plane_kept("broken")

    def test_plane_rows_close_with_log_when_no_path_has_ledger(self) -> None:
        for name, remove in (("ledger", self.lower / ".ledger"), ("folder", self.lower)):
            _write_ledger(self.lower, ("HUB",))
            self._sync_paths(self.upper, self.lower)
            shutil.rmtree(remove)
            runs_before, calls_before = self._run_count(), self.pm.calls
            self._sync_paths(self.upper)
            [repo] = self.store.repos()
            self.assertEqual(repo.tracker_workspace, "", name)
            self.assertEqual((self._keys("tracker_project"), self._keys("cycle")), ([], []), name)
            # gitea 실행 하나만 늘고 Plane은 부르지 않는다.
            self.assertEqual((self._run_count() - runs_before, self.pm.calls - calls_before), (1, 0), name)
            [line] = [event for event in self.events if event["source"] == "plane"]
            self.assertEqual(set(line), LOG_KEYS | {"repo", "error_kind"}, name)
            self.assertEqual(
                (line["component"], line["result"], line["error_kind"], line["level"], line["repo"]),
                ("sync", "skipped", "no_ledger", "warning", "o/n"),
                name,
            )
            self.assertEqual((line["correlation_id"], line["api_calls"]), ("", 0), name)
            # 닫을 행이 없으면 다시 기록하지 않는다.
            self._sync_paths(self.upper)
            self.assertEqual([event["source"] for event in self.events], ["gitea"], name)


class LockTest(unittest.TestCase):
    def test_lock_busy_returns_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            with sync_lock(state_dir) as first:
                with sync_lock(state_dir) as second:
                    self.assertEqual((first, second), (True, False))
                # 얻지 못한 쪽이 빠져나가도 먼저 잡은 잠금은 남는다.
                with sync_lock(state_dir) as third:
                    self.assertFalse(third)
            with sync_lock(state_dir) as again:
                self.assertTrue(again)

    @posix_only
    def test_lock_files_are_private(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            with sync_lock(state_dir) as acquired:
                self.assertTrue(acquired)
            self.assertEqual(state_dir.stat().st_mode & 0o777, 0o700)
            self.assertEqual((state_dir / "hub-sync.lock").stat().st_mode & 0o777, 0o600)

    def test_error_in_body_releases_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(BlockingIOError):
                with sync_lock(Path(tmp)):
                    raise BlockingIOError
            with sync_lock(Path(tmp)) as again:
                self.assertTrue(again)


class LogTest(_SyncCase):
    def test_log_lines_are_json_without_secrets(self) -> None:
        token = "tok" + "e" * 30
        forge_url = f"http://user:{token}@forge.invalid"
        self.forge.errors["list_runs"] = GiteaUnavailable(f"{token} {forge_url}")
        self.pm.errors["list_project_infos"] = PlaneAuthError(token)
        stream = io.StringIO()
        sync_repo(self.store, self._ref(), self.forge, forge_url, self.pm, PM_URL, _now, json_logger(stream), {})
        text = stream.getvalue()
        self.assertTrue(text.endswith("\n"))
        lines = [json.loads(line) for line in text.splitlines()]
        self.assertEqual(len(lines), 2)
        for line in lines:
            self.assertEqual(set(line), LOG_KEYS)
            self.assertIsInstance(line["duration_ms"], int)
            self.assertEqual((line["ts"], line["component"], line["action"]), ("2026-11-25T01:02:03Z", "sync", "sync"))
        self.assertEqual(
            [(ln["source"], ln["level"], ln["result"], ln["correlation_id"], ln["api_calls"]) for ln in lines],
            [("gitea", "warning", "partial", "run-1", 5), ("plane", "error", "failed", "run-2", 1)],
        )
        for forbidden in (token, "forge.invalid", "pm.invalid"):
            self.assertNotIn(forbidden, text)
        for path in self.state_dir.iterdir():
            self.assertNotIn(token.encode(), path.read_bytes(), path.name)


class WindowsPathComparisonTest(_SyncCase):
    """`nt` 규칙에서 저장 경로와 대소문자만 다른 경로를 같은 저장소로 본다."""

    def _stored(self) -> tuple[Path, str]:
        root = self.tmp / "Work"
        root.mkdir()
        self.store.upsert_repo("o", "n", str(root), "kept")
        return root, str(root).swapcase()

    def test_find_repo_by_path(self) -> None:
        _, other = self._stored()
        with nt_rules():
            found = self.store.find_repo_by_path(other)
        self.assertEqual(found.name if found else None, "n")

    @posix_only
    def test_find_repo_by_path_is_exact_on_posix(self) -> None:
        _, other = self._stored()
        self.assertIsNone(self.store.find_repo_by_path(other))

    def test_workspace_lookup_skips_current_path(self) -> None:
        _, other = self._stored()
        with nt_rules(), patch("ledger.hubsync.resolve_settings", side_effect=AssertionError("current path")):
            self.assertEqual(_repo_tracker_workspace(self.store, RepoRef(other, "o", "n", "", ()), {}), "")

    def test_registration_sees_membership_of_path(self) -> None:
        _, other = self._stored()
        with nt_rules(), self.assertRaisesRegex(RepoResolveError, "경로의 소속"):
            registration_ref(self.store, RepoRef(other, "o", "renamed", "", ()), {})

    def _case_pair(self, name: str = "Work") -> tuple[str, str]:
        """`nt` 규칙에서만 같은 두 폴더. Linux에서는 둘 다 있어야 `isdir` 뒤 코드까지 간다."""
        pair = self.tmp / name, self.tmp / name.swapcase()
        for root in pair:
            root.mkdir(exist_ok=True)
        return str(pair[0]), str(pair[1])

    def _no_remote_lookup(self) -> Any:
        return patch("ledger.hubsync._git_remote_url", side_effect=AssertionError("same folder"))

    def _switch(self, path: str, registry: tuple[str, ...] = ()) -> RepoRef:
        """gitea로 저장한 경로를 forge를 명시한 gitlab 설정으로 다시 확인한다."""
        settings: Any = SimpleNamespace(forge_explicit=True, reason="default")
        ref = RepoRef(path, "o", "n", "ws", (), forge="gitlab")
        return registration_ref(self.store, ref, {}, settings=settings, registry=registry)

    def test_forge_switch_accepts_other_case(self) -> None:
        stored, other = self._case_pair()
        self.store.upsert_repo("o", "n", stored, "")
        with nt_rules():
            self.assertEqual(self._switch(other).forge, "gitlab")

    def test_forge_switch_skips_current_path_in_registry(self) -> None:
        stored, other = self._case_pair()
        self.store.upsert_repo("o", "n", stored, "")
        with nt_rules(), self._no_remote_lookup():
            self._switch(stored, (other,))

    def test_forge_switch_finds_known_row_of_registry_path(self) -> None:
        stored, _ = self._case_pair()
        known, variant = self._case_pair("Else")
        self.store.upsert_repo("o", "n", stored, "")
        self.store.upsert_repo("x", "y", known, "")
        with nt_rules(), self._no_remote_lookup():
            self._switch(stored, (variant,))

    def test_registration_does_not_compare_stored_current_path(self) -> None:
        stored, other = self._case_pair()
        self.store.upsert_repo("o", "n", stored, "")
        with nt_rules(), self._no_remote_lookup():
            registration_ref(self.store, RepoRef(other, "o", "n", "", ()), {})

    def test_registration_does_not_compare_current_path_in_registry(self) -> None:
        current, other = self._case_pair()
        with nt_rules(), self._no_remote_lookup():
            registration_ref(self.store, RepoRef(current, "o", "n", "", ()), {}, registry=(other,))

    def test_registration_treats_registry_variant_as_known(self) -> None:
        current, _ = self._case_pair()
        known, variant = self._case_pair("Else")
        self.store.upsert_repo("x", "y", known, "")
        with nt_rules(), self._no_remote_lookup():
            registration_ref(self.store, RepoRef(current, "o", "n", "", ()), {}, registry=(variant,))

    def test_register_repo_switches_forge_for_other_case(self) -> None:
        stored, other = self._case_pair()
        self.store.upsert_repo("o", "n", stored, "")
        settings: Any = SimpleNamespace(forge_explicit=True, reason="default")
        with nt_rules():
            register_repo(self.store, RepoRef(other, "o", "n", "ws", (), forge="gitlab"), {}, settings=settings)
        [repo] = self.store.repos()
        self.assertEqual((repo.forge, repo.local_paths), ("gitlab", (stored,)))

    def test_drive_letter_remote_is_not_a_forge_remote_on_nt(self) -> None:
        ref = RepoRef("p", "repos", "x", "", ())
        with nt_rules():
            for url in ("C:/repos/x.git", r"C:\repos\x"):
                with self.subTest(url=url), self.assertRaisesRegex(RepoResolveError, "owner/name"):
                    parse_remote(url)
                self.assertFalse(_remote_name_candidate(url, ref))
            self.assertTrue(_remote_name_candidate("git@h:repos/x.git", ref))

    @posix_only
    def test_drive_letter_remote_unchanged_on_posix(self) -> None:
        self.assertEqual(parse_remote("C:/repos/x.git"), ("repos", "x"))
        self.assertTrue(_remote_name_candidate("C:/repos/x.git", RepoRef("p", "repos", "x", "", ())))


if __name__ == "__main__":
    unittest.main()


class WorklogSyncTest(_SyncCase):
    def test_worklog_recent_and_deleted_and_missing_project(self) -> None:
        from ledger.hubsync import sync_worklog
        from ledger.hubstore import WORKSPACE_REPO_ID
        from ledger.plane import PlaneError
        from ledger.worklog import Entry, RemoteEntry

        class Logs:
            calls = 0

            def __init__(self) -> None:
                self.items = [
                    RemoteEntry(
                        Entry(str(n), f"2026-{month}-01T12:00:00+00:00", "host", "manual", "본문", "ws"),
                        "작성자",
                        str(n),
                    )
                    for n, month in enumerate(("09", "10", "11"))
                ]
                self.error = False

            def list_entries(self, from_, to, user=None):
                if self.error:
                    raise PlaneError("작업 일지 프로젝트 없음: WLOG")
                return [item for item in self.items if from_ <= item.entry.local_date() <= to]

        pm = Logs()
        self.assertEqual(sync_worklog(self.store, pm, PM_URL, _now, self.events.append, True).result, "ok")
        pm.items = pm.items[-1:]
        self.assertEqual(sync_worklog(self.store, pm, PM_URL, _now, self.events.append, False).result, "ok")
        states = {e.ext_key: e.state for e in self.store.entities(WORKSPACE_REPO_ID, "worklog", states=None)}
        self.assertEqual(states, {"0": "open", "1": "deleted", "2": "open"})
        pm.error = True
        self.assertEqual(sync_worklog(self.store, pm, PM_URL, _now, self.events.append, True).result, "failed")
        self.assertEqual(
            states, {e.ext_key: e.state for e in self.store.entities(WORKSPACE_REPO_ID, "worklog", states=None)}
        )
        self.assertNotIn("본문", str(self.events))

    def test_worklog_full_due(self) -> None:
        from datetime import timedelta
        from ledger.hubsync import mark_worklog_full, worklog_full_due
        from ledger.hubstore import url_digest

        self.assertTrue(worklog_full_due(self.state_dir, _now(), PM_URL))
        (self.state_dir / "hub-worklog.json").write_text(
            json.dumps({"at": _now().isoformat(), "source_digest": url_digest(PM_URL)}), encoding="utf-8"
        )
        self.assertTrue(worklog_full_due(self.state_dir, _now(), PM_URL))
        mark_worklog_full(self.state_dir, _now(), PM_URL)
        self.assertFalse(worklog_full_due(self.state_dir, _now(), PM_URL))
        self.assertTrue(worklog_full_due(self.state_dir, _now() + timedelta(hours=25), PM_URL))

    def test_worklog_mark_from_another_schema_forces_full(self) -> None:
        from ledger.hubstore import SCHEMA_VERSION
        from ledger.hubsync import mark_worklog_full, worklog_full_due

        for schema in (None, SCHEMA_VERSION - 1):
            with self.subTest(schema=schema):
                mark_worklog_full(self.state_dir, _now(), PM_URL)
                self.assertFalse(worklog_full_due(self.state_dir, _now(), PM_URL))
                path = self.state_dir / "hub-worklog.json"
                data = json.loads(path.read_text(encoding="utf-8"))
                if schema is None:
                    del data["schema"]
                else:
                    data["schema"] = schema
                path.write_text(json.dumps(data), encoding="utf-8")
                self.assertTrue(worklog_full_due(self.state_dir, _now(), PM_URL))

    def test_worklog_run_records_adapter_calls(self) -> None:
        from ledger.hubsync import sync_worklog

        class Counting:
            calls = 0

            def list_entries(self, from_, to, user=None):
                self.calls += 3
                return []

        self.assertEqual(sync_worklog(self.store, Counting(), PM_URL, _now, self.events.append, True).api_calls, 3)

    def test_worklog_skipped_without_token(self) -> None:
        from ledger.hubsync import sync_worklog
        from ledger.hubstore import WORKSPACE_REPO_ID

        outcomes = self._sync(self._ref())
        self.assertEqual(sync_worklog(self.store, None, "", _now, self.events.append, True).result, "skipped")
        self.assertEqual(outcomes["gitea"].result, "ok")
        self.assertEqual(self.store.entities(WORKSPACE_REPO_ID, "worklog"), [])

    def test_worklog_recent_only(self) -> None:
        from ledger.hubsync import sync_worklog
        from ledger.hubstore import WORKSPACE_REPO_ID
        from ledger.worklog import Entry, RemoteEntry

        class Logs:
            calls = 0

            def list_entries(self, from_, to, user=None):
                entries = [
                    RemoteEntry(
                        Entry(str(n), f"2026-{month}-01T12:00:00+00:00", "host", "manual", "본문", "ws"),
                        "작성자",
                        str(n),
                    )
                    for n, month in enumerate(("09", "10", "11"))
                ]
                return [row for row in entries if from_ <= row.entry.local_date() <= to]

        self.assertEqual(sync_worklog(self.store, Logs(), PM_URL, _now, self.events.append, False).result, "ok")
        self.assertEqual({e.ext_key for e in self.store.entities(WORKSPACE_REPO_ID, "worklog")}, {"1", "2"})

    def test_midnight_boundary(self) -> None:
        from datetime import date
        from ledger.hubsync import sync_worklog
        from ledger.hubstore import WORKSPACE_REPO_ID
        from ledger.worklog import Entry, RemoteEntry

        class Logs:
            calls = 0

            def list_entries(self, from_, to, user=None):
                self.bounds = (from_, to)
                row = RemoteEntry(
                    Entry("id", "2026-12-01T07:00:00+09:00", "host", "manual", "본문", "ws"), "작성자", "comment"
                )
                return [row] if from_ <= row.entry.local_date() <= to else []

        pm = Logs()

        def now() -> datetime:
            return datetime(2026, 11, 30, 23, tzinfo=timezone.utc)

        october = RemoteEntry(
            Entry("old", "2026-10-01T12:00:00+00:00", "host", "manual", "본문", "ws"), "작성자", "old"
        )

        class InitialLogs:
            calls = 0

            def list_entries(self, from_, to, user=None):
                return [october]

        self.assertEqual(sync_worklog(self.store, InitialLogs(), PM_URL, now, self.events.append, True).result, "ok")
        self.assertEqual(sync_worklog(self.store, pm, PM_URL, now, self.events.append, False).result, "ok")
        self.assertEqual(pm.bounds, (date(2026, 10, 1), date(2026, 12, 1)))
        states = {row.ext_key: row.state for row in self.store.entities(WORKSPACE_REPO_ID, "worklog", states=None)}
        self.assertEqual(states, {"old": "deleted", "id": "open"})

    def test_changed_source_requires_full_and_retires_old_only_after_success(self) -> None:
        from datetime import date
        from ledger.hubsync import mark_worklog_full, sync_worklog, worklog_full_due
        from ledger.hubstore import WORKSPACE_REPO_ID
        from ledger.hubview import worklog_view
        from ledger.worklog import Entry, RemoteEntry

        class Logs:
            calls = 0

            def list_entries(self, from_, to, user=None):
                return [
                    RemoteEntry(
                        Entry("id", "2026-11-01T12:00:00+00:00", "host", "manual", "본문", "ws"), "작성자", "comment"
                    )
                ]

        pm = Logs()
        new_url = "http://new-pm.invalid"
        sync_worklog(self.store, pm, PM_URL, _now, self.events.append, True)
        mark_worklog_full(self.state_dir, _now(), PM_URL)
        self.assertFalse(worklog_full_due(self.state_dir, _now(), PM_URL))
        self.assertTrue(worklog_full_due(self.state_dir, _now(), new_url))
        sync_worklog(self.store, pm, new_url, _now, self.events.append, False)
        self.assertEqual(len(self.store.entities(WORKSPACE_REPO_ID, "worklog")), 2)
        sync_worklog(self.store, pm, new_url, _now, self.events.append, True)
        result = worklog_view(self.store, date(2026, 11, 1), date(2026, 11, 30), None)
        self.assertEqual(len(result["entries"]), 1)
        self.assertEqual(
            sorted(row.state for row in self.store.entities(WORKSPACE_REPO_ID, "worklog", None)), ["deleted", "open"]
        )
