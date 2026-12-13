from __future__ import annotations

import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from hooks import pre_tool_use, session_start, stop
from ledger import proc
from hooks.pre_tool_use import should_block
from hooks.session_start import build_exports, check_secret_hook, hub_summary, maybe_refresh, summary
from ledger.cli import main as cli_main
from ledger.config import LedgerConfig, PlaneProject, save_config
from ledger.factory import connection_env
from ledger.history import HistoryEntry, append_entry
from ledger.settings import resolve_settings
from ledger.worklog import LocalLog, new_entry
from tests.fakes import FakePlaneServer
from tests.gitlab_fake import FakeGitLab
from tests.platform_support import IS_NT, child_env, home_env, nt_rules, posix_only, windows_only
from ledger.hubstore import DB_NAME, EntityRow, HubStore, LinkRow, save_registry

PLUGIN_ROOT = Path(__file__).resolve().parent.parent / "plugins" / "forge-ledger"
HOOKS_DIR = PLUGIN_ROOT / "hooks"


def run_hook(
    script_name: str,
    payload: dict[str, object] | None = None,
    *,
    env: dict[str, str] | None = None,
    raw_stdin: str | None = None,
    default_mcp_url: bool = True,
) -> subprocess.CompletedProcess[str]:
    script = HOOKS_DIR / script_name
    if default_mcp_url and script_name == "session_start.py":
        # Plane MCP 주소 경고가 다른 출력 비교에 끼지 않게 기본으로 주소를 준다. 경고 시험은 default_mcp_url=False로 끈다.
        env = {"CLAUDE_PLUGIN_OPTION_PLANE_MCP_URL": "http://mcp.invalid/mcp", **(env or {})}
    stdin_data = raw_stdin if raw_stdin is not None else json.dumps(payload or {})
    return subprocess.run(
        [sys.executable, str(script)],
        input=stdin_data,
        text=True,
        encoding="utf-8",
        capture_output=True,
        env=child_env(env or {}),
        check=False,
    )


NOW = datetime(2026, 11, 25, 12, 0, 0, tzinfo=timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


class HooksTest(unittest.TestCase):
    def setUp(self) -> None:
        # 같은 프로세스에서 부르는 훅 main()이 시험 실행기의 진짜 sys.stdout/stderr를 reconfigure하지 않게 막는다.
        configure = patch("ledger.stdio.configure")
        configure.start()
        self.addCleanup(configure.stop)
        # Plane MCP 주소 경고는 전용 시험(자식 프로세스 실행)이 확인한다. 같은 프로세스 시험의 출력 비교에는 끼지 않게 한다.
        no_mcp_warning = patch.object(session_start, "_missing_mcp_url", return_value=False)
        no_mcp_warning.start()
        self.addCleanup(no_mcp_warning.stop)
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.envfile = self.tmp_path / "claude.env"
        self.repo = self.tmp_path.resolve() / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True, capture_output=True)
        # 훅이 실제 사용자의 상태 폴더를 읽지 않게 모든 실행에 넘긴다.
        self.state_dir = self.tmp_path / "state"
        self.state_env = {"FORGE_LEDGER_STATE_DIR": str(self.state_dir)}

        cfg = LedgerConfig(
            method_version=1,
            workspace="forge",
            projects=[
                PlaneProject(key="CORE", title="Core", default=True),
                PlaneProject(key="WEB", title="Web"),
                PlaneProject(key="OPS", title="Ops"),
            ],
        )
        save_config(cfg, self.repo / ".ledger" / "ledger.yml")
        append_entry(
            self.repo / ".ledger" / "history.md",
            HistoryEntry(
                date="2026-11-23",
                kind="decision",
                ref_id="D-261123-0001",
                projects="CORE",
                title="초기 결정",
                detail="2026-11-23T10:00:00Z",
            ),
        )
        append_entry(
            self.repo / ".ledger" / "history.md",
            HistoryEntry(
                date="2026-11-23",
                kind="decision",
                ref_id="D-261123-0002",
                projects="CORE,WEB",
                title="두 번째 결정",
                detail="2026-11-23T11:00:00Z",
            ),
        )

        self.opts = {
            "CLAUDE_PLUGIN_OPTION_PLANE_URL": "http://h:1",
            "CLAUDE_PLUGIN_OPTION_PLANE_WORKSPACE": "forge",
            "CLAUDE_PLUGIN_OPTION_PLANE_API_KEY": "plane_api_" + "a" * 32,
            "CLAUDE_PLUGIN_OPTION_PLANE_MCP_URL": "http://h:2/http/api-key/mcp",
        }

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_session_policy_matrix_and_broken_profile(self) -> None:
        profile = self.tmp_path / "profiles.yml"
        env = {
            **self.state_env,
            "CLAUDE_PROJECT_DIR": str(self.repo),
            "FORGE_LEDGER_PROFILES_FILE": str(profile),
            "CLAUDE_ENV_FILE": str(self.envfile),
            "CLAUDE_PLUGIN_OPTION_PLANE_API_KEY": "personal",
        }
        LocalLog(self.state_dir).append(new_entry("작업", source="manual", env=env, now=NOW))
        save_registry(self.state_dir, [str(self.repo)])
        script = str(PLUGIN_ROOT / "scripts" / "ledger.py")
        for show in ("on", "off"):
            for sync in ("on", "off"):
                profile.write_text(
                    f"profiles:\n  sample:\n    storage: repo-ledger\n    worklog: plane\n"
                    f"    tracker:\n      kind: plane\n    forge:\n      kind: gitea\n"
                    f"    hooks:\n      session_summary: {show}\n      auto_sync: {sync}\n"
                    f"rules:\n  - path: {self.repo}\n    profile: sample\n",
                    encoding="utf-8",
                )
                out = io.StringIO()
                spawned: list[tuple[list[str], dict[str, str]]] = []
                self.envfile.unlink(missing_ok=True)
                with (
                    patch.dict(os.environ, env, clear=True),
                    patch.object(session_start, "_spawn_detached", lambda argv, child: spawned.append((argv, child))),
                    redirect_stdout(out),
                ):
                    self.assertEqual(session_start.main(), 0)
                self.assertEqual(bool(out.getvalue()), show == "on")
                self.assertEqual("forge-ledger 프로필: sample" in out.getvalue().splitlines(), show == "on")
                self.assertEqual("작업 일지 미전송 1건" in out.getvalue(), show == "on")
                self.assertEqual(self.envfile.read_text(encoding="utf-8"), "export FORGE_LEDGER_PLANE_TOKEN=personal\n")
                commands = [
                    [sys.executable, script, "log", "sync"],
                    [sys.executable, script, "sync", "--repo", str(self.repo), "--quiet"],
                ]
                self.assertEqual([argv for argv, _ in spawned], commands if sync == "on" else [])
                for _, child in spawned:
                    self.assertEqual(child, {**env, "FORGE_LEDGER_PLANE_TOKEN": "personal"})
        profile.write_text("profiles: [broken", encoding="utf-8")
        self.envfile.unlink(missing_ok=True)
        out = io.StringIO()
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(session_start, "_spawn_detached") as spawned,
            redirect_stdout(out),
        ):
            self.assertEqual(session_start.main(), 0)
        self.assertEqual(len(out.getvalue().splitlines()), 1)
        self.assertIn("추가 MCP 검사 목록을 적용하지 못했습니다", out.getvalue())
        self.assertEqual(self.envfile.read_text(encoding="utf-8"), "export FORGE_LEDGER_PLANE_TOKEN=personal\n")
        spawned.assert_not_called()

    def test_future_profile_policy_matrix(self) -> None:
        repo = self.tmp_path / "future"
        repo.mkdir()
        profile = self.tmp_path / "future.yml"
        env = {
            **self.state_env,
            "CLAUDE_PROJECT_DIR": str(repo),
            "FORGE_LEDGER_PROFILES_FILE": str(profile),
            "CLAUDE_ENV_FILE": str(self.envfile),
            "CLAUDE_PLUGIN_OPTION_PLANE_URL": "https://personal.invalid",
            "CLAUDE_PLUGIN_OPTION_PLANE_WORKSPACE": "personal",
            "CLAUDE_PLUGIN_OPTION_PLANE_API_KEY": "personal-token",
            "FORGE_LEDGER_PLANE_URL": "https://old.invalid",
            "FORGE_LEDGER_PLANE_TOKEN": "old-token",
            "TRACKER_TOKEN": "tracker-token",
        }
        LocalLog(self.state_dir).append(
            new_entry("작업", source="manual", env={**env, "FORGE_LEDGER_PLANE_WORKSPACE": "personal"}, now=NOW)
        )
        save_registry(self.state_dir, [str(repo)])
        for show in ("on", "off"):
            for sync in ("on", "off"):
                profile.write_text(
                    f"profiles:\n  future:\n    storage: agent-memory\n    worklog: plane\n"
                    f"    tracker:\n      kind: linear\n      workspace: sample\n"
                    f"      url: https://tracker.invalid\n      token_env: TRACKER_TOKEN\n"
                    f"    forge:\n      kind: gitlab\n    instructions:\n      record: [save]\n      search: find\n"
                    f"    hooks:\n      session_summary: {show}\n      auto_sync: {sync}\n"
                    f"rules:\n  - path: {repo}\n    profile: future\n",
                    encoding="utf-8",
                )
                out = io.StringIO()
                spawned: list[tuple[list[str], dict[str, str]]] = []
                self.envfile.unlink(missing_ok=True)
                with (
                    patch.dict(os.environ, env, clear=True),
                    patch.object(session_start, "_spawn_detached", lambda argv, child: spawned.append((argv, child))),
                    redirect_stdout(out),
                ):
                    self.assertEqual(session_start.main(), 0)
                self.assertEqual("docs/profiles.md" in out.getvalue(), show == "on")
                self.assertEqual(
                    self.envfile.read_text(encoding="utf-8"),
                    "export FORGE_LEDGER_PLANE_URL=https://personal.invalid\n"
                    "export FORGE_LEDGER_PLANE_WORKSPACE=personal\n"
                    "export FORGE_LEDGER_PLANE_TOKEN=personal-token\n",
                )
                expected = [[sys.executable, str(PLUGIN_ROOT / "scripts" / "ledger.py"), "log", "sync"]]
                self.assertEqual([argv for argv, _ in spawned], expected if sync == "on" else [])
                expected_env = {
                    **env,
                    "FORGE_LEDGER_PLANE_URL": "https://personal.invalid",
                    "FORGE_LEDGER_PLANE_WORKSPACE": "personal",
                    "FORGE_LEDGER_PLANE_TOKEN": "personal-token",
                }
                for _, spawned_env in spawned:
                    self.assertEqual(spawned_env, expected_env)
                    self.assertEqual(spawned_env["TRACKER_TOKEN"], "tracker-token")

    def test_non_plane_worklog_does_not_create_local_log(self) -> None:
        profile = self.tmp_path / "non-plane.yml"
        for target in ("agent-memory", "off"):
            for show in ("on", "off"):
                for sync in ("on", "off"):
                    with self.subTest(target=target, summary=show, sync=sync):
                        state = self.tmp_path / f"state-{target}-{show}-{sync}"
                        profile.write_text(
                            f"profiles:\n  sample:\n    storage: repo-ledger\n    worklog: {target}\n"
                            f"    tracker:\n      kind: plane\n    forge:\n      kind: gitea\n"
                            f"    instructions:\n      record: [save]\n      search: find\n"
                            f"    hooks:\n      session_summary: {show}\n      auto_sync: {sync}\n"
                            f"rules:\n  - path: {self.repo}\n    profile: sample\n",
                            encoding="utf-8",
                        )
                        env = {
                            "FORGE_LEDGER_STATE_DIR": str(state),
                            "CLAUDE_PROJECT_DIR": str(self.repo),
                            "FORGE_LEDGER_PROFILES_FILE": str(profile),
                            "FORGE_LEDGER_PLANE_TOKEN": "personal",
                        }
                        with (
                            patch.dict(os.environ, env, clear=True),
                            patch.object(session_start, "LocalLog") as local,
                            patch.object(session_start, "_spawn_detached") as spawn,
                            redirect_stdout(io.StringIO()),
                        ):
                            self.assertEqual(session_start.main(), 0)
                        local.assert_not_called()
                        spawn.assert_not_called()
                        self.assertFalse((state / "worklog").exists())

    def test_named_tracker_and_standard_log_children(self) -> None:
        with FakePlaneServer() as personal, FakePlaneServer() as tracker:
            tracker.projects = {"p1": {"id": "p1", "identifier": "CORE", "name": "Core"}}
            profile = self.tmp_path / "named.yml"
            profile.write_text(
                f"profiles:\n  named:\n    storage: repo-ledger\n    worklog: plane\n"
                f"    tracker:\n      kind: plane\n      url: {tracker.base_url}\n"
                f"      workspace: forge\n      token_env: TRACKER_TOKEN\n    forge:\n      kind: gitea\n"
                f"rules:\n  - path: {self.repo}\n    profile: named\n",
                encoding="utf-8",
            )
            subprocess.run(
                ["git", "remote", "add", "origin", "https://host/owner/name.git"],
                cwd=self.repo,
                check=True,
                capture_output=True,
            )
            env = {
                **self.state_env,
                "CLAUDE_PROJECT_DIR": str(self.repo),
                "FORGE_LEDGER_PROFILES_FILE": str(profile),
                "CLAUDE_PLUGIN_OPTION_PLANE_URL": personal.base_url,
                "CLAUDE_PLUGIN_OPTION_PLANE_WORKSPACE": "forge",
                "CLAUDE_PLUGIN_OPTION_PLANE_API_KEY": "personal-token",
                "TRACKER_TOKEN": "tracker-token",
            }
            LocalLog(self.state_dir).append(new_entry("작업", source="manual", env=env, now=NOW))
            save_registry(self.state_dir, [str(self.repo)])
            spawned: list[tuple[list[str], dict[str, str]]] = []
            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(session_start, "_spawn_detached", lambda argv, child: spawned.append((argv, child))),
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(session_start.main(), 0)
            self.assertEqual(len(spawned), 2)
            (log_args, log_env), (hub_args, hub_env) = spawned
            script = str(PLUGIN_ROOT / "scripts" / "ledger.py")
            self.assertEqual(log_args, [sys.executable, script, "log", "sync"])
            self.assertEqual(hub_args, [sys.executable, script, "sync", "--repo", str(self.repo), "--quiet"])
            expected_env = {
                **env,
                "FORGE_LEDGER_PLANE_URL": personal.base_url,
                "FORGE_LEDGER_PLANE_WORKSPACE": "forge",
                "FORGE_LEDGER_PLANE_TOKEN": "personal-token",
            }
            self.assertEqual(log_env, expected_env)
            self.assertEqual(hub_env, expected_env)
            self.assertEqual(
                (log_env["FORGE_LEDGER_PLANE_URL"], log_env["FORGE_LEDGER_PLANE_TOKEN"]),
                (personal.base_url, "personal-token"),
            )
            selected = resolve_settings(self.repo, hub_env, exact_root=True).tracker_conn
            self.assertEqual(connection_env(selected, hub_env)["FORGE_LEDGER_PLANE_TOKEN"], "tracker-token")
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                cli_main(hub_args[2:], env=hub_env)
                cli_main(log_args[2:], env=log_env)
            self.assertTrue(tracker.requests)
            self.assertTrue(any(req.method == "POST" for req in personal.requests))
            self.assertFalse(any(req.method == "POST" for req in tracker.requests))
            tracker_reads = {
                req.path for req in tracker.requests if req.method == "GET" and "/projects/p1/" in req.path
            }
            personal_reads = {req.path for req in personal.requests if req.method == "GET"}
            self.assertTrue(tracker_reads)
            self.assertTrue(tracker_reads.isdisjoint(personal_reads))
            self.assertTrue(all(req.headers.get("X-API-Key") == "tracker-token" for req in tracker.requests))
            self.assertTrue(all(req.headers.get("X-API-Key") == "personal-token" for req in personal.requests))

    def test_named_profile_session_makes_no_plane_call_for_both_storage_types(self) -> None:
        with FakePlaneServer() as server:
            server.projects = {"p1": {"id": "p1", "identifier": "CORE", "name": "Core"}}
            profile = self.tmp_path / "named-next.yml"
            memory_repo = self.tmp_path / "memory-repo"
            memory_repo.mkdir()
            for storage, repo in (("repo-ledger", self.repo), ("agent-memory", memory_repo)):
                with self.subTest(storage=storage):
                    profile.write_text(
                        f"profiles:\n  named:\n    storage: {storage}\n    worklog: off\n"
                        f"    tracker:\n      kind: plane\n      url: {server.base_url}\n"
                        f"      workspace: forge\n      token_env: TRACKER_TOKEN\n"
                        f"    forge:\n      kind: gitea\n    hooks:\n      auto_sync: off\n"
                        f"    instructions:\n      record: [save]\n      search: memory-hint\n"
                        f"rules:\n  - path: {repo}\n    profile: named\n"
                        + (
                            f"repos:\n  - path: {repo}\n    profile: named\n    tracker: plane\n    forge: gitea\n"
                            "    plane:\n      projects:\n        - key: CORE\n          title: Core\n          default: true\n"
                            if storage == "agent-memory"
                            else ""
                        ),
                        encoding="utf-8",
                    )
                    env = {
                        **self.state_env,
                        "CLAUDE_PROJECT_DIR": str(repo),
                        "FORGE_LEDGER_PROFILES_FILE": str(profile),
                        "TRACKER_TOKEN": "tracker-token",
                    }
                    before = len(server.requests)
                    out = io.StringIO()
                    with patch.dict(os.environ, env, clear=True), redirect_stdout(out):
                        self.assertEqual(session_start.main(), 0)
                    self.assertIn("forge-ledger 프로필: named", out.getvalue().splitlines())
                    self.assertEqual(server.requests[before:], [])  # 세션 시작은 Plane을 부르지 않는다
                    self.assertNotIn("경고: Plane 작업 요약을 가져오지 못했습니다", out.getvalue())
                    if storage == "agent-memory":
                        self.assertEqual(out.getvalue().splitlines().count("memory-hint"), 1)
                    else:
                        self.assertIn("forge-ledger: Plane 프로젝트 3개", out.getvalue())

    def test_session_reserves_complete_search_hint(self) -> None:
        memory_repo = self.tmp_path / "memory-repo"
        memory_repo.mkdir()
        cases = (
            ("memory-entry", "agent-memory", "off", True, True, True, "plane", "on"),
            ("no-token", "agent-memory", "off", True, False, True, "plane", "on"),
            ("future", "agent-memory", "off", True, True, True, "linear", "on"),
            ("rule-only", "agent-memory", "off", False, False, True, "plane", "on"),
            ("worklog-memory", "repo-ledger", "agent-memory", True, False, False, "plane", "on"),
            ("summary-off", "agent-memory", "off", True, False, True, "plane", "off"),
        )
        for name, storage, worklog, entry, token, use_memory_repo, tracker_kind, show in cases:
            with self.subTest(case=name):
                repo = memory_repo if use_memory_repo else self.repo
                template = "가" * (512 - len(repo.name) - len("결정과 사실")) + "{repo}{kind}"
                hint = "가" * (512 - len(repo.name) - len("결정과 사실")) + repo.name + "결정과 사실"
                profile = self.tmp_path / "search-profile.yml"
                profile.write_text(
                    f"profiles:\n  named:\n    storage: {storage}\n    worklog: {worklog}\n"
                    f"    tracker:\n      kind: {tracker_kind}\n      workspace: sample\n"
                    "    forge:\n      kind: gitea\n"
                    f"    instructions:\n      record: [save]\n      search: {template}\n"
                    f"    hooks:\n      session_summary: {show}\n      auto_sync: off\n"
                    f"rules:\n  - path: {repo}\n    profile: named\n"
                    + (
                        f"repos:\n  - path: {repo}\n    profile: named\n    tracker: {tracker_kind}\n"
                        "    forge: gitea\n    plane:\n      projects:\n"
                        "        - key: CORE\n          title: Core\n          default: true\n"
                        if entry and storage == "agent-memory" and tracker_kind == "plane"
                        else ""
                    ),
                    encoding="utf-8",
                )
                env = {
                    **self.state_env,
                    "CLAUDE_PROJECT_DIR": str(repo),
                    "FORGE_LEDGER_PROFILES_FILE": str(profile),
                }
                if token:
                    env["FORGE_LEDGER_PLANE_TOKEN"] = "test-token"
                settings = resolve_settings(repo, env, exact_root=True)
                out = io.StringIO()
                with (
                    patch.dict(os.environ, env, clear=True),
                    patch.object(session_start, "hub_summary", return_value="가" * 2000),
                    redirect_stdout(out),
                ):
                    self.assertEqual(session_start.main(), 0)
                output = out.getvalue()
                expected_hint_count = 0 if show == "off" else 1
                self.assertEqual(output.splitlines().count(hint), expected_hint_count)
                self.assertLessEqual(len(output.rstrip("\n")), 1499)
                hook_hint = hint
                self.assertEqual(hook_hint, settings.search_line)

    def test_long_search_hint_with_pending_worklog_makes_no_plane_call(self) -> None:
        repo = self.tmp_path / "memory-repo"
        repo.mkdir()
        template = "가" * (512 - len(repo.name) - len("결정과 사실")) + "{repo}{kind}"
        hint = "가" * (512 - len(repo.name) - len("결정과 사실")) + repo.name + "결정과 사실"
        profile = self.tmp_path / "long-search.yml"
        with FakePlaneServer() as server:
            server.projects = {"p1": {"id": "p1", "identifier": "CORE", "name": "Core"}}
            profile.write_text(
                "profiles:\n  named:\n    storage: agent-memory\n    worklog: plane\n"
                f"    tracker:\n      kind: plane\n      url: {server.base_url}\n"
                "      workspace: forge\n      token_env: TRACKER_TOKEN\n"
                "    forge:\n      kind: gitea\n    hooks:\n      auto_sync: off\n"
                f"    instructions:\n      record: [save]\n      search: {template}\n"
                f"rules:\n  - path: {repo}\n    profile: named\n"
                f"repos:\n  - path: {repo}\n    profile: named\n    tracker: plane\n    forge: gitea\n"
                "    plane:\n      projects:\n        - key: CORE\n          title: Core\n          default: true\n",
                encoding="utf-8",
            )
            env = {
                **self.state_env,
                "CLAUDE_PROJECT_DIR": str(repo),
                "FORGE_LEDGER_PROFILES_FILE": str(profile),
                "FORGE_LEDGER_PLANE_WORKSPACE": "forge",
                "TRACKER_TOKEN": "tracker-token",
            }
            self.assertEqual(len(hint), 512)
            self.assertEqual(resolve_settings(repo, env, exact_root=True).search_line, hint)
            for pending in (False, True):
                with self.subTest(pending=pending):
                    if pending:
                        LocalLog(self.state_dir).append(new_entry("작업", source="manual", env=env, now=NOW))
                    out = io.StringIO()
                    with (
                        patch.dict(os.environ, env, clear=True),
                        patch.object(session_start, "hub_summary", return_value="가" * 2000),
                        patch.object(session_start, "_spawn_detached"),
                        redirect_stdout(out),
                    ):
                        self.assertEqual(session_start.main(), 0)
                    self.assertEqual(server.requests, [])
                    output = out.getvalue()
                    self.assertEqual(output.splitlines().count(hint), 1)
                    self.assertLessEqual(len(output.rstrip("\n")), 1499)
                    self.assertEqual("작업 일지 미전송 1건" in output.splitlines(), pending)
                    self.assertNotIn("경고: Plane 작업 요약을 가져오지 못했습니다", output)

    def test_plugin_json_worklog_options(self) -> None:
        config = json.loads((PLUGIN_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["userConfig"]
        self.assertEqual(config["worklog_project_key"]["default"], "WLOG")
        self.assertEqual(config["worklog_host_label"]["default"], "")
        self.assertIs(config["worklog_auto"]["default"], True)

    def test_plugin_json_outline_options_are_optional_and_sensitive_key(self) -> None:
        config = json.loads((PLUGIN_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["userConfig"]
        self.assertEqual(config["outline_url"]["type"], "string")
        self.assertNotIn("sensitive", config["outline_url"])
        self.assertIs(config["outline_api_key"]["sensitive"], True)
        for name in ("outline_url", "outline_api_key"):
            self.assertNotIn("required", config[name])
            self.assertNotIn("default", config[name])
        for name in ("plane_url", "plane_api_key", "gitea_url", "gitea_token", "gitlab_url", "gitlab_token"):
            self.assertIn(name, config)  # 기존 항목은 그대로다

    def test_session_start_worklog_pending(self) -> None:
        env = {
            **self.state_env,
            "CLAUDE_PROJECT_DIR": str(self.repo),
            "CLAUDE_PLUGIN_OPTION_PLANE_API_KEY": "sample",
            "CLAUDE_PLUGIN_OPTION_WORKLOG_AUTO": "true",
        }
        local = LocalLog(self.state_dir)
        for _ in range(3):
            local.append(new_entry("작업", source="manual", env=env, now=NOW))
        out = io.StringIO()
        spawned = []
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(session_start, "_spawn_detached", lambda argv, child: spawned.append(argv)),
            redirect_stdout(out),
        ):
            self.assertEqual(session_start.main(), 0)
        self.assertIn("작업 일지 미전송 3건", out.getvalue())
        self.assertEqual(spawned[0][-2:], ["log", "sync"])
        self.assertIn("FORGE_LEDGER_WORKLOG_AUTO", " ".join(build_exports(env)))

    def test_session_start_strips_workspace(self) -> None:
        env = {**self.state_env, "CLAUDE_PROJECT_DIR": str(self.repo), "FORGE_LEDGER_PLANE_WORKSPACE": "  forge  "}
        LocalLog(self.state_dir).append(
            new_entry("작업", source="manual", env={**env, "FORGE_LEDGER_PLANE_WORKSPACE": "forge"}, now=NOW)
        )
        out = io.StringIO()
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(session_start, "_spawn_detached"),
            redirect_stdout(out),
        ):
            self.assertEqual(session_start.main(), 0)
        self.assertIn("작업 일지 미전송 1건", out.getvalue())

    def test_worklog_corrupt_sent_preserves_summary_and_refresh(self) -> None:
        worklog = self.state_dir / "worklog"
        worklog.mkdir(parents=True)
        (worklog / "sent.json").write_text("{broken", encoding="utf-8")
        env = {**self.state_env, "CLAUDE_PROJECT_DIR": str(self.repo)}
        out = io.StringIO()
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(session_start, "_refresh_prepared") as refresh,
            redirect_stdout(out),
        ):
            self.assertEqual(session_start.main(), 0)
        self.assertIn("forge-ledger: Plane 프로젝트", out.getvalue())
        refresh.assert_called_once()

    def test_worklog_pending_long_summary_preserves_suffix(self) -> None:
        env = {**self.state_env, "CLAUDE_PROJECT_DIR": str(self.repo)}
        LocalLog(self.state_dir).append(new_entry("작업", source="manual", env=env, now=NOW))
        out = io.StringIO()
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(session_start, "hub_summary", return_value="가" * 2000),
            redirect_stdout(out),
        ):
            self.assertEqual(session_start.main(), 0)
        self.assertLessEqual(len(out.getvalue().rstrip("\n")), 1499)
        self.assertTrue(out.getvalue().endswith("\n작업 일지 미전송 1건\n"))

    def test_long_summary_keeps_worklog_line(self) -> None:
        env = {**self.state_env, **self.opts, "CLAUDE_PROJECT_DIR": str(self.repo)}
        LocalLog(self.state_dir).append(new_entry("작업", source="manual", env=env, now=NOW))
        out = io.StringIO()
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(session_start, "hub_summary", return_value="가" * 1499),
            patch.object(session_start, "_spawn_detached"),
            redirect_stdout(out),
        ):
            self.assertEqual(session_start.main(), 0)
        self.assertLessEqual(len(out.getvalue().rstrip("\n")), 1499)
        self.assertTrue(out.getvalue().endswith("\n작업 일지 미전송 1건\n"))

    def test_exports_from_plugin_options(self) -> None:
        env = {
            "CLAUDE_PLUGIN_OPTION_PLANE_URL": "http://h:1",
            "CLAUDE_PLUGIN_OPTION_PLANE_WORKSPACE": "forge",
            "CLAUDE_PLUGIN_OPTION_PLANE_API_KEY": "plane_api_" + "a" * 32,
        }
        self.assertEqual(
            build_exports(env),
            [
                "export FORGE_LEDGER_PLANE_URL=http://h:1",
                "export FORGE_LEDGER_PLANE_WORKSPACE=forge",
                "export FORGE_LEDGER_PLANE_TOKEN=plane_api_" + "a" * 32,
            ],
        )

    def test_exports_skips_empty_quotes_special_and_excludes_mcp_url(self) -> None:
        env = {
            "CLAUDE_PLUGIN_OPTION_PLANE_URL": "http://h:1/a b",
            "CLAUDE_PLUGIN_OPTION_PLANE_WORKSPACE": "",
            "CLAUDE_PLUGIN_OPTION_PLANE_MCP_URL": "http://h:2/mcp",
        }
        self.assertEqual(
            build_exports(env),
            ["export FORGE_LEDGER_PLANE_URL='http://h:1/a b'"],
        )

    def test_session_start_writes_env_file_and_prints_summary(self) -> None:
        r = run_hook(
            "session_start.py",
            {},
            env={
                **self.opts,
                **self.state_env,
                "CLAUDE_ENV_FILE": str(self.envfile),
                "CLAUDE_PROJECT_DIR": str(self.repo),
            },
        )
        self.assertEqual(r.returncode, 0)
        env_text = self.envfile.read_text(encoding="utf-8")
        self.assertIn("FORGE_LEDGER_PLANE_TOKEN", env_text)
        self.assertNotIn("MCP_URL", env_text)
        self.assertIn("forge-ledger: Plane 프로젝트 3개", r.stdout)
        self.assertIn("기본 CORE", r.stdout)
        self.assertIn("결정 2건", r.stdout)
        self.assertIn("마지막 D-261123-0002", r.stdout)
        self.assertNotIn("plane_api_", r.stdout)
        self.assertLessEqual(len(r.stdout), 1500)

    def test_session_start_does_not_call_plane(self) -> None:
        with FakePlaneServer() as server:
            env = {
                **self.state_env,
                **self.opts,
                "CLAUDE_PLUGIN_OPTION_PLANE_URL": server.base_url,
                "CLAUDE_PROJECT_DIR": str(self.repo),
            }
            out = io.StringIO()
            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(session_start, "_spawn_detached"),
                redirect_stdout(out),
            ):
                self.assertEqual(session_start.main(), 0)
            self.assertEqual(server.requests, [])
        self.assertIn("forge-ledger: Plane 프로젝트 3개", out.getvalue())
        self.assertNotIn("경고", out.getvalue())

    def test_summary_missing_ledger_returns_empty(self) -> None:
        empty_repo = self.tmp_path / "no-ledger"
        empty_repo.mkdir()
        self.assertEqual(summary(empty_repo), "")

    def test_session_start_fail_open(self) -> None:
        r = run_hook("session_start.py", {}, env={**self.state_env, "CLAUDE_PROJECT_DIR": "/nonexistent"})
        self.assertEqual(r.returncode, 0)

    def _register(self, synced_at: datetime | None = None, source: str = "forge") -> int:
        store = HubStore(self.state_dir)
        repo_id = store.upsert_repo("o", "n", str(self.repo), "forge")
        save_registry(self.state_dir, [str(self.repo)])
        if synced_at is not None:
            self._record_run(store, repo_id, source, synced_at)
        return repo_id

    def _record_run(self, store: HubStore, repo_id: int, source: str, moment: datetime) -> None:
        source_id = store.source_id(source, f"http://{source}.invalid")
        run_id = store.start_run(source_id, repo_id, _iso(moment))
        store.finish_run(run_id, "ok", 1, "", _iso(moment))

    def _refresh(self, env: dict[str, str]) -> tuple[bool, list[tuple[list[str], dict[str, str]]]]:
        spawned: list[tuple[list[str], dict[str, str]]] = []
        started = maybe_refresh(
            self.repo, {**self.state_env, **env}, NOW, lambda argv, child: spawned.append((argv, child))
        )
        return started, spawned

    def test_exports_include_gitea_and_bind(self) -> None:
        token = "tok" + "g" * 30
        env = {
            "CLAUDE_PLUGIN_OPTION_GITEA_URL": "http://h:3",
            "CLAUDE_PLUGIN_OPTION_GITEA_TOKEN": token,
            "CLAUDE_PLUGIN_OPTION_DASHBOARD_BIND": "127.0.0.1",
        }
        self.assertEqual(
            build_exports(env),
            [
                "export FORGE_LEDGER_GITEA_URL=http://h:3",
                f"export FORGE_LEDGER_GITEA_TOKEN={token}",
                "export FORGE_LEDGER_DASHBOARD_BIND=127.0.0.1",
            ],
        )

    def test_session_start_warns_once_when_plane_mcp_url_is_empty(self) -> None:
        warning = (
            "경고: Plane MCP가 설정되지 않아(plane_mcp_url 비어 있음) mcp__plane__* 도구를 쓸 수 없을 수 있습니다."
        )
        for value in (None, "", "  "):
            with self.subTest(value=value):
                opts = {k: v for k, v in self.opts.items() if k != "CLAUDE_PLUGIN_OPTION_PLANE_MCP_URL"}
                if value is not None:
                    opts["CLAUDE_PLUGIN_OPTION_PLANE_MCP_URL"] = value
                r = run_hook("session_start.py", {}, env={**opts, **self.state_env}, default_mcp_url=False)
                self.assertEqual(r.returncode, 0)
                lines = [line for line in r.stdout.splitlines() if "Plane MCP" in line]
                self.assertEqual(len(lines), 1, r.stdout)
                self.assertTrue(lines[0].startswith(warning), lines[0])
                self.assertIn("ledger 명령·훅·대시보드는 정상 동작합니다", lines[0])
                self.assertLessEqual(len(lines[0]), 200)

    def test_session_start_has_no_mcp_warning_when_plane_mcp_url_is_set(self) -> None:
        r = run_hook(
            "session_start.py",
            {},
            env={**self.opts, **self.state_env, "CLAUDE_PROJECT_DIR": str(self.repo)},
            default_mcp_url=False,
        )
        self.assertEqual(r.returncode, 0)
        self.assertNotIn("Plane MCP", r.stdout)
        self.assertNotIn("mcp__plane__", r.stdout)
        self.assertIn("forge-ledger: Plane 프로젝트 3개", r.stdout)

    def test_session_start_warning_coexists_with_summary_and_env_file(self) -> None:
        opts = {k: v for k, v in self.opts.items() if k != "CLAUDE_PLUGIN_OPTION_PLANE_MCP_URL"}
        r = run_hook(
            "session_start.py",
            {},
            env={
                **opts,
                **self.state_env,
                "CLAUDE_ENV_FILE": str(self.envfile),
                "CLAUDE_PROJECT_DIR": str(self.repo),
            },
            default_mcp_url=False,
        )
        self.assertEqual(r.returncode, 0)
        lines = r.stdout.splitlines()
        self.assertEqual(sum("Plane MCP" in line for line in lines), 1, r.stdout)
        self.assertIn("Plane MCP", lines[0])
        self.assertIn("forge-ledger: Plane 프로젝트 3개", r.stdout)
        self.assertIn("결정 2건", r.stdout)
        env_text = self.envfile.read_text(encoding="utf-8")
        self.assertIn("FORGE_LEDGER_PLANE_TOKEN", env_text)
        self.assertNotIn("MCP_URL", env_text)

    def test_incomplete_gitlab_options_clear_both_environments(self) -> None:
        import secrets

        for option in ("URL", "TOKEN"):
            with self.subTest(option=option):
                value = "https://new.invalid" if option == "URL" else secrets.token_hex()
                env = {
                    "CLAUDE_ENV_FILE": str(self.envfile),
                    "FORGE_LEDGER_GITLAB_URL": "https://old.invalid",
                    "FORGE_LEDGER_GITLAB_TOKEN": secrets.token_hex(),
                    "CLAUDE_PLUGIN_OPTION_GITLAB_" + option: value,
                    "CLAUDE_PLUGIN_OPTION_GITEA_URL": "https://forge.invalid",
                    "CLAUDE_PLUGIN_OPTION_PLANE_WORKSPACE": "example",
                }
                self.envfile.write_text("", encoding="utf-8")
                hook = run_hook("session_start.py", env=env)
                self.assertEqual(hook.returncode, 0)
                check = 'test -z "${FORGE_LEDGER_GITLAB_URL+x}" && test -z "${FORGE_LEDGER_GITLAB_TOKEN+x}"'
                shell = subprocess.run(["sh", "-c", '. "$1" && ' + check, "sh", str(self.envfile)], env=env)
                self.assertEqual(shell.returncode, 0)
                child = session_start.child_env_with_options(env)
                self.assertNotIn("FORGE_LEDGER_GITLAB_URL", child)
                self.assertNotIn("FORGE_LEDGER_GITLAB_TOKEN", child)
                self.assertEqual(child["FORGE_LEDGER_GITEA_URL"], "https://forge.invalid")
                self.assertEqual(child["FORGE_LEDGER_PLANE_WORKSPACE"], "example")
                [warning] = hook.stdout.splitlines()
                self.assertIn("GitLab", warning)
                self.assertIn("경고", warning)
                self.assertNotIn(value, warning)

    def test_gitlab_option_export_and_profile_refresh(self) -> None:
        fake = FakeGitLab()
        self.addCleanup(fake.close)
        config = self.repo / ".ledger" / "ledger.yml"
        config.write_text(config.read_text(encoding="utf-8") + "forge: gitlab\n", encoding="utf-8")
        token = "quoted ' value"
        profile = self.tmp_path / "gitlab.yml"
        profile.write_text(
            "profiles:\n  named:\n    storage: repo-ledger\n    worklog: off\n"
            "    tracker:\n      kind: plane\n      token_env: NAMED_TRACKER\n"
            f"    forge:\n      kind: gitlab\n      url: {fake.base_url}\n      token_env: NAMED_FORGE\n"
            f"rules:\n  - path: {self.repo}\n    profile: named\n",
            encoding="utf-8",
        )
        env = {
            "FORGE_LEDGER_PROFILES_FILE": str(profile),
            "CLAUDE_PLUGIN_OPTION_GITLAB_URL": fake.base_url,
            "CLAUDE_PLUGIN_OPTION_GITLAB_TOKEN": token,
            "FORGE_LEDGER_GITEA_TOKEN": "unselected",
        }
        exports = build_exports(env)
        self._register(NOW - timedelta(seconds=601))
        selected_started, spawned = self._refresh({**env, "NAMED_FORGE": token})
        missing_named_started, missing_spawn = self._refresh(env)
        self._register(NOW - timedelta(seconds=600))
        fresh_started, fresh_spawn = self._refresh({**env, "NAMED_FORGE": token})
        self.assertEqual((selected_started, missing_named_started, fresh_started), (True, False, False))
        self.assertIn(f"export FORGE_LEDGER_GITLAB_URL={shlex.quote(fake.base_url)}", exports)
        self.assertIn(f"export FORGE_LEDGER_GITLAB_TOKEN={shlex.quote(token)}", exports)
        self.assertEqual((missing_spawn, fresh_spawn), ([], []))
        [(argv, child)] = spawned
        self.assertEqual(child["FORGE_LEDGER_GITLAB_URL"], fake.base_url)
        self.assertEqual(child["FORGE_LEDGER_GITLAB_TOKEN"], token)
        self.assertNotIn(token, " ".join(argv))
        out, err = io.StringIO(), io.StringIO()
        with (
            patch.dict(
                os.environ,
                {**self.state_env, **env, "CLAUDE_PROJECT_DIR": str(self.repo), "NAMED_FORGE": token},
                clear=True,
            ),
            patch.object(session_start, "_spawn_detached"),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            self.assertEqual(session_start.main(), 0)
        self.assertNotIn(token, out.getvalue() + err.getvalue())

    @posix_only
    def test_relative_home_warns_and_still_exports_gitlab_options(self) -> None:
        env = {
            **self.state_env,
            "HOME": "relative-home",
            "CLAUDE_PROJECT_DIR": str(self.repo),
            "CLAUDE_ENV_FILE": str(self.envfile),
            "CLAUDE_PLUGIN_OPTION_GITLAB_URL": "https://forge.invalid",
            "CLAUDE_PLUGIN_OPTION_GITLAB_TOKEN": "sample-token",
        }
        out = io.StringIO()
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(session_start, "_spawn_detached") as spawned,
            redirect_stdout(out),
        ):
            self.assertEqual(session_start.main(), 0)
        self.assertIn("추가 MCP 검사 목록을 적용하지 못했습니다", out.getvalue())
        self.assertEqual(
            self.envfile.read_text(encoding="utf-8").splitlines(),
            [
                "export FORGE_LEDGER_GITLAB_URL=https://forge.invalid",
                "export FORGE_LEDGER_GITLAB_TOKEN=sample-token",
            ],
        )
        spawned.assert_not_called()

    def test_default_gitlab_refresh_uses_selected_token(self) -> None:
        config = self.repo / ".ledger" / "ledger.yml"
        config.write_text(config.read_text(encoding="utf-8") + "forge: gitlab\n", encoding="utf-8")
        self._register()
        for option, expected in (("GITLAB", 1), ("GITEA", 0)):
            env = {
                **self.state_env,
                **home_env(self.tmp_path),
                "CLAUDE_PROJECT_DIR": str(self.repo),
                f"CLAUDE_PLUGIN_OPTION_{option}_URL": "https://forge.invalid",
                f"CLAUDE_PLUGIN_OPTION_{option}_TOKEN": "sample-token",
            }
            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(session_start, "_spawn_detached") as spawned,
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(session_start.main(), 0)
            self.assertEqual(spawned.call_count, expected)

    def test_hub_summary_none_without_db_or_registration(self) -> None:
        self.assertIsNone(hub_summary(self.repo, self.state_env, NOW))
        self.assertFalse((self.state_dir / DB_NAME).exists())
        HubStore(self.state_dir).upsert_repo("o", "other", str(self.tmp_path / "other"), "")
        self.assertIsNone(hub_summary(self.repo, self.state_env, NOW))

    def test_session_start_prints_hub_summary_when_registered(self) -> None:
        self._register(NOW)
        (self.repo / "sub").mkdir()
        for project_dir in (self.repo, self.repo / "sub"):
            r = run_hook("session_start.py", {}, env={**self.state_env, "CLAUDE_PROJECT_DIR": str(project_dir)})
            self.assertEqual((r.returncode, r.stderr), (0, ""))
            self.assertTrue(r.stdout.startswith("forge-ledger 허브: o/n ("), r.stdout)
            self.assertIn("열린 결함 (Gitea): 0", r.stdout)
            self.assertNotIn("Plane 프로젝트 3개", r.stdout)
            self.assertLessEqual(len(r.stdout.rstrip("\n")), 1500)

    def test_session_start_fail_open_with_corrupt_db(self) -> None:
        self._register()
        for suffix in ("", "-wal", "-shm"):
            Path(f"{self.state_dir / DB_NAME}{suffix}").unlink(missing_ok=True)
        (self.state_dir / DB_NAME).write_bytes(b"not a database" * 100)
        r = run_hook("session_start.py", {}, env={**self.state_env, "CLAUDE_PROJECT_DIR": str(self.repo)})
        self.assertEqual(r.returncode, 0)
        self.assertIn("forge-ledger: Plane 프로젝트 3개", r.stdout)

    def test_session_start_falls_back_when_db_cannot_open(self) -> None:
        self.state_dir.mkdir()
        (self.state_dir / DB_NAME).write_bytes(b"")
        (self.state_dir / "hub-db.lock").mkdir()  # 잠금 파일을 열 수 없게 한다
        r = run_hook("session_start.py", {}, env={**self.state_env, "CLAUDE_PROJECT_DIR": str(self.repo)})
        self.assertEqual(r.returncode, 0)
        self.assertIn("forge-ledger: Plane 프로젝트 3개", r.stdout)

    def test_main_falls_back_to_discovered_root_from_subfolder(self) -> None:
        nested = self.repo / "a" / "b"
        nested.mkdir(parents=True)
        env = child_env({**self.state_env, "CLAUDE_PROJECT_DIR": str(nested)})
        out = io.StringIO()
        with patch.dict(os.environ, env, clear=True):
            with redirect_stdout(out):
                self.assertEqual(session_start.main(), 0)
        self.assertFalse((self.state_dir / DB_NAME).exists())
        self.assertIn("forge-ledger: Plane 프로젝트 3개", out.getvalue())

    def test_maybe_refresh_spawns_without_token_in_argv(self) -> None:
        self._register(NOW - timedelta(seconds=601))
        gitea_token = "tok" + "g" * 30
        plane_token = "tok" + "p" * 30
        started, spawned = self._refresh(
            {
                "CLAUDE_PLUGIN_OPTION_GITEA_TOKEN": gitea_token,
                "CLAUDE_PLUGIN_OPTION_PLANE_API_KEY": plane_token,
                "FORGE_LEDGER_GITEA_TOKEN": "stale",
            }
        )
        self.assertTrue(started)
        [(argv, child)] = spawned
        self.assertEqual(
            argv,
            [sys.executable, str(PLUGIN_ROOT / "scripts" / "ledger.py"), "sync", "--repo", str(self.repo), "--quiet"],
        )
        for token in (gitea_token, plane_token):
            self.assertNotIn(token, " ".join(argv))
        self.assertEqual(
            (child["FORGE_LEDGER_GITEA_TOKEN"], child["FORGE_LEDGER_PLANE_TOKEN"]), (gitea_token, plane_token)
        )
        self.assertEqual(child["FORGE_LEDGER_STATE_DIR"], str(self.state_dir))

    def test_maybe_refresh_counts_docs_run_as_fresh(self) -> None:
        repo_id = self._register(NOW - timedelta(hours=1), "forge")
        self._record_run(HubStore(self.state_dir), repo_id, "docs", NOW - timedelta(seconds=60))
        self.assertEqual(self._refresh({"FORGE_LEDGER_GITEA_TOKEN": "tok"}), (False, []))

    def test_exports_outline_options_and_clears_incomplete_pair(self) -> None:
        key = "ol_api_" + "a" * 38
        self.assertEqual(
            build_exports(
                {
                    "CLAUDE_PLUGIN_OPTION_OUTLINE_URL": "https://<OUTLINE_HOST>",
                    "CLAUDE_PLUGIN_OPTION_OUTLINE_API_KEY": key,
                }
            ),
            ["export FORGE_LEDGER_OUTLINE_URL='https://<OUTLINE_HOST>'", f"export FORGE_LEDGER_OUTLINE_TOKEN={key}"],
        )
        self.assertEqual(build_exports({}), [])
        for present in ("CLAUDE_PLUGIN_OPTION_OUTLINE_URL", "CLAUDE_PLUGIN_OPTION_OUTLINE_API_KEY"):
            with self.subTest(present=present):
                env = {
                    "CLAUDE_ENV_FILE": str(self.envfile),
                    "FORGE_LEDGER_OUTLINE_URL": "https://old.invalid",
                    "FORGE_LEDGER_OUTLINE_TOKEN": "old-key-value",
                    present: "x-value",
                    "CLAUDE_PLUGIN_OPTION_GITEA_URL": "https://forge.invalid",
                }
                self.assertEqual(
                    build_exports(env),
                    [
                        "export FORGE_LEDGER_GITEA_URL=https://forge.invalid",
                        "unset FORGE_LEDGER_OUTLINE_URL",
                        "unset FORGE_LEDGER_OUTLINE_TOKEN",
                    ],
                )
                child = session_start.child_env_with_options(env)
                self.assertNotIn("FORGE_LEDGER_OUTLINE_URL", child)
                self.assertNotIn("FORGE_LEDGER_OUTLINE_TOKEN", child)
                hook = run_hook("session_start.py", env=env)
                self.assertEqual(hook.returncode, 0)
                [warning] = hook.stdout.splitlines()
                self.assertIn("Outline", warning)
                self.assertIn("경고", warning)
                self.assertNotIn("x-value", warning)

    def _seed_hub_with_warnings(self, synced_at: datetime) -> None:
        """DB에 불완전 수집·병렬 시작 가능 작업·D8 고정 문서 변경을 심는다."""
        store = HubStore(self.state_dir)
        repo_id = self._register()
        self._record_run(store, repo_id, "forge", synced_at)
        source_id = store.source_id("docs", "http://docs.invalid")
        run_id = store.start_run(source_id, repo_id, _iso(synced_at))
        store.finish_run(run_id, "partial", 3, "", _iso(synced_at), truncated=True)
        stamp = _iso(synced_at)
        work = {
            "code": "CORE-1",
            "project": "CORE",
            "title": "병렬 작업",
            "state": "unstarted",
            "labels": [],
            "priority": "none",
            "relations_at": stamp,
        }
        pinned = {
            "code": "CORE-2",
            "project": "CORE",
            "title": "고정 작업",
            "state": "started",
            "labels": [],
            "priority": "none",
            "relations_at": stamp,
        }
        store.apply_kind(
            source_id,
            repo_id,
            "work_item",
            [EntityRow("work_item", "CORE-1", "open", work), EntityRow("work_item", "CORE-2", "open", pinned)],
            stamp,
        )
        doc = {"title": "설계 문서", "revision": 3, "sha256": "b" * 64}
        store.apply_kind(source_id, repo_id, "doc", [EntityRow("doc", "docAAAA", "open", doc)], stamp)
        store.replace_links(
            repo_id,
            "plane_doc",
            [LinkRow("work_doc", "work_item", "CORE-2", "doc", "docAAAA@2", "plane_doc", "sha256=" + "a" * 12)],
        )

    def test_session_start_prints_hub_warnings_from_db_only(self) -> None:
        self._seed_hub_with_warnings(NOW - timedelta(minutes=5))
        env = {**self.state_env, "CLAUDE_PROJECT_DIR": str(self.repo)}
        r = run_hook("session_start.py", {}, env=env)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        lines = r.stdout.splitlines()
        self.assertTrue(lines[0].startswith("forge-ledger 허브: o/n (마지막 수집 "), r.stdout)
        self.assertIn("  병렬 시작 가능 1건: CORE-1 병렬 작업", lines)
        self.assertTrue(
            any(line.startswith("  경고: 불완전 동기화: 문서 본문을 일부만 읽음") for line in lines), r.stdout
        )
        self.assertTrue(any(line.startswith("  경고: 고정 문서 변경됨: CORE-2 docAAAA@2") for line in lines), r.stdout)

    def test_session_start_restores_recent_records_from_local_files(self) -> None:
        from ledger.facts import Fact, upsert_fact

        upsert_fact(self.repo / ".ledger/facts.md", Fact("F1", "Active", "2026-11-25", "첫 사실", ""))
        upsert_fact(self.repo / ".ledger/facts.md", Fact("F2", "Active", "2026-11-26", "둘째 사실", ""))
        r = run_hook("session_start.py", {}, env={**self.state_env, "CLAUDE_PROJECT_DIR": str(self.repo)})
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        lines = r.stdout.splitlines()
        self.assertEqual(
            lines[1:],
            [
                "허브 미등록: ledger sync로 등록하면 진행 상황이 보입니다. 이어받을 작업은 ledger next",
                "최근 결정",
                "- D-261123-0002 두 번째 결정",
                "- D-261123-0001 초기 결정",
                "최근 사실",
                "- F2 둘째 사실",
                "- F1 첫 사실",
            ],
        )
        self.assertTrue(lines[0].startswith("forge-ledger: Plane 프로젝트 3개"))

    def test_session_start_shows_started_work_from_hub_and_no_unregistered_hint(self) -> None:
        self._seed_hub_with_warnings(NOW - timedelta(minutes=5))
        r = run_hook("session_start.py", {}, env={**self.state_env, "CLAUDE_PROJECT_DIR": str(self.repo)})
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        lines = r.stdout.splitlines()
        self.assertIn("진행 중", lines)
        self.assertEqual(lines[lines.index("진행 중") + 1], "- CORE-2 고정 작업")
        self.assertNotIn("- CORE-1 병렬 작업", lines[lines.index("진행 중") :])  # 착수 전 작업은 진행 중이 아니다
        self.assertEqual(lines[lines.index("진행 중") + 2], "최근 결정")
        self.assertFalse(any("허브 미등록" in line for line in lines))
        self.assertLessEqual(len(r.stdout.rstrip("\n")), 1499)

    def test_session_start_drops_extra_lines_before_cutting_hub_text(self) -> None:
        env = {**self.state_env, "CLAUDE_PROJECT_DIR": str(self.repo)}
        LocalLog(self.state_dir).append(new_entry("작업", source="manual", env=env, now=NOW))
        for size, expect_records in ((1000, True), (1480, False)):
            with self.subTest(hub_size=size):
                out = io.StringIO()
                with (
                    patch.dict(os.environ, env, clear=True),
                    patch.object(session_start, "hub_summary", return_value="가" * size),
                    patch.object(session_start, "_spawn_detached"),
                    redirect_stdout(out),
                ):
                    self.assertEqual(session_start.main(), 0)
                output = out.getvalue()
                self.assertEqual("최근 결정" in output, expect_records)
                self.assertLessEqual(len(output.rstrip("\n")), 1499)
                self.assertTrue(output.endswith("\n작업 일지 미전송 1건\n"))
                self.assertIn("가" * (size if size < 1400 else 1400), output)

    def test_agent_memory_session_survives_sensitive_looking_folder_name(self) -> None:
        repo = self.tmp_path / ("srv-10." + "1.2.3")  # 폴더 이름에 IP 모양이 있어도 요약은 나가야 한다
        repo.mkdir()
        profile = self.tmp_path / "memory-ip.yml"
        profile.write_text(
            "profiles:\n  named:\n    storage: agent-memory\n    worklog: off\n"
            "    tracker:\n      kind: plane\n    forge:\n      kind: gitea\n"
            "    instructions:\n      record: [save]\n      search: memory-hint\n"
            "    hooks:\n      auto_sync: off\n"
            f"rules:\n  - path: {repo}\n    profile: named\n"
            f"repos:\n  - path: {repo}\n    profile: named\n    tracker: plane\n    forge: gitea\n"
            "    plane:\n      projects:\n        - key: CORE\n          title: Core\n          default: true\n",
            encoding="utf-8",
        )
        env = {**self.state_env, "CLAUDE_PROJECT_DIR": str(repo), "FORGE_LEDGER_PROFILES_FILE": str(profile)}
        out = io.StringIO()
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(session_start, "hub_summary", return_value="허브 요약 줄"),
            redirect_stdout(out),
        ):
            self.assertEqual(session_start.main(), 0)
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[:2], ["forge-ledger 프로필: named", "허브 요약 줄"])
        self.assertEqual(lines.count("memory-hint"), 1)

    def test_session_start_without_network_keeps_one_second_with_records(self) -> None:
        import time

        self._seed_hub_with_warnings(NOW - timedelta(hours=1))
        env = {**self.state_env, "CLAUDE_PROJECT_DIR": str(self.repo), "FORGE_LEDGER_PLANE_URL": "http://127.0.0.1:9"}
        started = time.monotonic()
        out = io.StringIO()
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(session_start, "_spawn_detached"),
            redirect_stdout(out),
        ):
            self.assertEqual(session_start.main(), 0)
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertIn("최근 결정", out.getvalue())

    def test_session_start_ignores_unresponsive_outline(self) -> None:
        import socket
        import time

        self._seed_hub_with_warnings(NOW - timedelta(hours=1))  # 오래된 수집이라 백그라운드 갱신 대상이다
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.addCleanup(listener.close)
        listener.bind(("127.0.0.1", 0))
        listener.listen(8)
        port = listener.getsockname()[1]
        env = {
            **self.state_env,
            "CLAUDE_PROJECT_DIR": str(self.repo),
            "CLAUDE_PLUGIN_OPTION_OUTLINE_URL": f"http://127.0.0.1:{port}",
            "CLAUDE_PLUGIN_OPTION_OUTLINE_API_KEY": "ol_api_" + "a" * 38,
            "CLAUDE_PLUGIN_OPTION_GITEA_TOKEN": "tok" + "g" * 30,
        }
        out = io.StringIO()
        spawned: list[list[str]] = []
        started = time.monotonic()
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(session_start, "_spawn_detached", lambda argv, child: spawned.append(argv)),
            redirect_stdout(out),
        ):
            self.assertEqual(session_start.main(), 0)
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertTrue(out.getvalue().startswith("forge-ledger 허브: o/n (마지막 수집 "), out.getvalue())
        self.assertIn("병렬 시작 가능 1건", out.getvalue())
        # 갱신은 떼어 낸 동기화 명령으로만 맡기고, 세션 시작이 Outline에 연결하지 않는다.
        self.assertEqual([argv[-3:] for argv in spawned], [["--repo", str(self.repo), "--quiet"]])
        listener.settimeout(0.2)
        with self.assertRaises(socket.timeout):
            listener.accept()

    def test_maybe_refresh_skips_when_fresh(self) -> None:
        repo_id = self._register(NOW - timedelta(hours=1), "forge")
        # gitea·plane 중 가장 최근 시작이 기준이다. 600초까지는 새 것으로 본다.
        self._record_run(HubStore(self.state_dir), repo_id, "tracker", NOW - timedelta(seconds=600))
        self.assertEqual(self._refresh({"FORGE_LEDGER_GITEA_TOKEN": "tok"}), (False, []))

    def test_refresh_registered_gitea_without_plane_projects(self) -> None:
        (self.repo / ".ledger" / "ledger.yml").unlink()
        save_registry(self.state_dir, [str(self.repo)])
        env = {"FORGE_LEDGER_GITEA_TOKEN": "sample"}
        self.assertTrue(self._refresh(env)[0])
        profile = self.tmp_path / "profiles.yml"
        profile.write_text(
            "profiles:\n  sample:\n    storage: repo-ledger\n    worklog: off\n"
            "    tracker:\n      kind: plane\n    forge:\n      kind: gitea\n",
            encoding="utf-8",
        )
        self.assertTrue(self._refresh({**env, "FORGE_LEDGER_PROFILES_FILE": str(profile)})[0])

    def test_refresh_registered_memory_entry_without_plane_projects(self) -> None:
        (self.repo / ".ledger" / "ledger.yml").unlink()
        save_registry(self.state_dir, [str(self.repo)])
        profile = self.tmp_path / "profiles.yml"
        profile.write_text(
            "profiles:\n  sample:\n    storage: agent-memory\n    worklog: off\n"
            "    tracker:\n      kind: plane\n    forge:\n      kind: gitea\n"
            "    instructions:\n      record: [save]\n      search: find\n"
            f"repos:\n  - path: {self.repo}\n    profile: sample\n    tracker: plane\n    forge: gitea\n"
            "    plane:\n      projects: []\n",
            encoding="utf-8",
        )
        env = {"FORGE_LEDGER_GITEA_TOKEN": "sample", "FORGE_LEDGER_PROFILES_FILE": str(profile)}
        self.assertTrue(self._refresh(env)[0])

    def test_session_summary_for_plane_with_gitlab(self) -> None:
        config = self.repo / ".ledger" / "ledger.yml"
        config.write_text(config.read_text(encoding="utf-8") + "forge: gitlab\n", encoding="utf-8")
        result = run_hook("session_start.py", {}, env={**self.state_env, "CLAUDE_PROJECT_DIR": str(self.repo)})
        self.assertIn("Plane 프로젝트 3개(기본 CORE)", result.stdout)

    def test_maybe_refresh_without_runs_needs_registration_and_token(self) -> None:
        env = {"CLAUDE_PLUGIN_OPTION_PLANE_API_KEY": "tok"}
        self.assertEqual(self._refresh(env), (False, []))  # 등록 전
        save_registry(self.state_dir, [str(self.repo)])
        self.assertEqual(self._refresh({}), (False, []))
        self.assertTrue(self._refresh(env)[0])  # DB가 아직 없어도 다시 대조한다
        self.assertFalse((self.state_dir / DB_NAME).exists())
        self._register()
        self.assertTrue(self._refresh(env)[0])  # 실행 기록이 없다

    def test_registry_check_ignores_case_on_nt(self) -> None:
        save_registry(self.state_dir, [str(self.repo).swapcase()])
        env = {**self.state_env, "FORGE_LEDGER_PLANE_TOKEN": "tok"}
        settings = resolve_settings(self.repo, env, exact_root=True)
        spawned: list[list[str]] = []
        with nt_rules():
            started = session_start._refresh_prepared(
                self.repo, env, settings, NOW, lambda argv, child: spawned.append(argv)
            )
        self.assertTrue(started)
        self.assertEqual(len(spawned), 1)

    @patch("ledger.stdio.configure", new=lambda: None)
    def test_session_start_converts_project_dir_on_nt(self) -> None:
        with patch.dict(os.environ, {**self.state_env, "CLAUDE_PROJECT_DIR": "/c/r"}, clear=True):
            with nt_rules(), patch("ledger.locations.run_cygpath", return_value=r"C:\r"):
                with patch.object(session_start, "project_root", side_effect=ValueError("stop here")) as root:
                    self.assertEqual(session_start.main(), 0)
        root.assert_called_once_with(Path(r"C:\r"))

    @patch("ledger.stdio.configure", new=lambda: None)
    def test_stop_converts_project_dir_on_nt(self) -> None:
        env = {**self.state_env, "CLAUDE_PROJECT_DIR": "/c/r"}
        profiles = SimpleNamespace(rules=(1,), repos=())
        with patch.dict(os.environ, env, clear=True), patch("sys.stdin", io.StringIO("{}")):
            with nt_rules(), patch("ledger.locations.run_cygpath", return_value=r"C:\r"):
                with patch.object(stop, "load_profiles", return_value=profiles):
                    with patch("ledger.flows.Repo.discover", side_effect=ValueError("stop here")) as discover:
                        self.assertEqual(stop.main(), 0)
        discover.assert_called_once_with(Path(r"C:\r"))

    @windows_only
    def test_registered_path_with_other_case_reuses_repo(self) -> None:
        repo = self.tmp_path / "Work" / "R"
        repo.mkdir(parents=True)
        registered = str(repo.resolve()).upper()
        current = Path(str(repo.resolve()).lower())
        store = HubStore(self.state_dir)
        repo_id = store.upsert_repo("o", "n", registered, "forge")
        save_registry(self.state_dir, [registered])
        self._record_run(store, repo_id, "forge", NOW)
        env = {**self.state_env, "FORGE_LEDGER_PLANE_TOKEN": "tok"}
        spawned: list[list[str]] = []

        def refresh(now: datetime) -> bool:
            return maybe_refresh(current, env, now, lambda argv, child: spawned.append(argv))

        self.assertIsNotNone(hub_summary(current, env, NOW))
        self.assertFalse(refresh(NOW))  # 같은 DB 행의 최근 대조를 본다
        self.assertEqual(spawned, [])
        self.assertTrue(refresh(NOW + timedelta(seconds=601)))  # 등록 목록에서도 찾았다

    def test_default_spawn_is_detached_and_silent(self) -> None:
        with patch("ledger.oscompat.IS_NT", False), patch("ledger.proc.spawn_detached") as spawn:
            session_start._spawn_detached(["python3", "x"], {"A": "1"})
        spawn.assert_called_once_with(["python3", "x"], {"A": "1"})
        popen = Mock()
        with patch("ledger.oscompat.IS_NT", False):
            proc.spawn_detached(["python3", "x"], {"A": "1"}, popen=popen)
        popen.assert_called_once_with(
            ["python3", "x"],
            env={"A": "1"},
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def test_main_prints_stored_values_then_refreshes(self) -> None:
        self._register()
        env = child_env(
            {**self.state_env, "CLAUDE_PROJECT_DIR": str(self.repo), "CLAUDE_PLUGIN_OPTION_GITEA_TOKEN": "tok"}
        )
        out = io.StringIO()
        printed_before_spawn: list[str] = []
        with patch.dict(os.environ, env, clear=True):
            with patch.object(session_start, "_spawn_detached", lambda *_: printed_before_spawn.append(out.getvalue())):
                with redirect_stdout(out):
                    self.assertEqual(session_start.main(), 0)
        [text] = printed_before_spawn
        self.assertIn("forge-ledger 허브: o/n (수집 전)", text)

    def test_block_secret_in_ledger_write(self) -> None:
        p = {"tool_name": "Write", "tool_input": {"file_path": "/r/.ledger/design/data.md", "content": "10.1.2.3"}}
        blocked = should_block(p)
        self.assertIsNotNone(blocked)
        assert blocked is not None
        self.assertIn("ipv4", blocked)
        r = run_hook("pre_tool_use.py", p)
        self.assertEqual(r.returncode, 2)
        self.assertIn("forge-ledger: 비밀값(ipv4)이 있어 쓰기를 막았습니다", r.stderr)
        self.assertNotIn("10.1.2.3", r.stderr)

    def test_block_secret_in_multiedit_ledger(self) -> None:
        p = {
            "tool_name": "MultiEdit",
            "tool_input": {
                "file_path": "/r/.ledger/spec.md",
                "edits": [{"old_string": "a", "new_string": "ghp_" + "x" * 24}],
            },
        }
        blocked = should_block(p)
        self.assertIsNotNone(blocked)
        assert blocked is not None
        self.assertIn("github_token", blocked)

    def test_allow_other_paths_and_clean(self) -> None:
        self.assertIsNone(
            should_block({"tool_name": "Write", "tool_input": {"file_path": "/r/src/a.py", "content": "10.1.2.3"}})
        )
        self.assertIsNone(
            should_block({"tool_name": "Edit", "tool_input": {"file_path": "/r/.ledger/x.md", "new_string": "깨끗"}})
        )

    def test_block_plane_mcp_input(self) -> None:
        p = {
            "tool_name": "mcp__plugin_forge-ledger_plane__workitem",
            "tool_input": {"description_html": "plane_api_" + "b" * 32},
        }
        self.assertIsNotNone(should_block(p))
        # 직접 등록한 서버 이름(`claude mcp add ... plane`)의 도구 이름도 같은 검사를 받는다.
        self.assertIsNotNone(should_block({**p, "tool_name": "mcp__plane__workitem"}))

    def test_mcp_defaults_match_server_only(self) -> None:
        token = "ghp_" + "x" * 24
        secret_input = {"nested": {"text": token}}

        def check(name: str, data: dict[str, object]) -> str | None:
            return should_block(json.loads(json.dumps({"tool_name": name, "tool_input": data})))

        for server in ("myPlane", "LINEAR-test", "gItEa", "team-GitLab"):
            with self.subTest(server=server):
                self.assertIsNotNone(check("mcp__" + server + "__write", secret_input))
                self.assertIsNone(check("mcp__" + server + "__write", {"text": "clean"}))
        self.assertIsNotNone(check("mcp__team-GitLab", secret_input))
        self.assertIsNone(check("mcp__other__gitlab_write", secret_input))
        profile = self.tmp_path / "profiles.yml"
        profile.write_text(
            "profiles:\n  named:\n    storage: repo-ledger\n    worklog: off\n"
            "    tracker:\n      kind: plane\n    forge:\n      kind: gitea\n"
            '    secret_check_mcp: ["example-memory"]\n',
            encoding="utf-8",
        )
        homes = [home_env(self.tmp_path)]
        if not IS_NT:  # 상대 HOME 규칙은 POSIX 전용이다
            homes.append({"HOME": "relative-home"})
        for home in homes:
            env = {**self.state_env, **home, "FORGE_LEDGER_PROFILES_FILE": str(profile)}
            blocked = run_hook(
                "pre_tool_use.py", {"tool_name": "mcp__team-GitLab__write", "tool_input": secret_input}, env=env
            )
            unrelated = run_hook(
                "pre_tool_use.py", {"tool_name": "mcp__other__gitlab_write", "tool_input": secret_input}, env=env
            )
            extra = run_hook(
                "pre_tool_use.py", {"tool_name": "mcp__example-memory__write", "tool_input": secret_input}, env=env
            )
            self.assertEqual((blocked.returncode, unrelated.returncode), (2, 0))
            self.assertEqual(extra.returncode, 0 if home["HOME"] == "relative-home" else 2)
            self.assertEqual(blocked.stderr, "forge-ledger: 비밀값(github_token)이 있어 쓰기를 막았습니다\n")
            self.assertNotIn(token, blocked.stderr)

    def test_outline_mcp_is_checked_by_default(self) -> None:
        key = "ol_api_" + "A" * 38
        for tool in (
            "mcp__outline__documents_update",
            "mcp__plugin_forge-ledger_outline__create_document",
            "mcp__Outline",
        ):
            with self.subTest(tool=tool):
                blocked = should_block({"tool_name": tool, "tool_input": {"text": f"본문 {key}"}})
                self.assertIsNotNone(blocked)
                assert blocked is not None
                self.assertIn("outline_token", blocked)
                self.assertNotIn(key, blocked)
                self.assertIsNone(should_block({"tool_name": tool, "tool_input": {"text": "깨끗한 본문"}}))
        self.assertIsNone(should_block({"tool_name": "mcp__other__write", "tool_input": {"text": key}}))
        r = run_hook("pre_tool_use.py", {"tool_name": "mcp__outline__documents_update", "tool_input": {"text": key}})
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stderr, "forge-ledger: 비밀값(outline_token)이 있어 쓰기를 막았습니다\n")

    def test_outline_configured_host_is_blocked_in_mcp_input(self) -> None:
        payload = {
            "tool_name": "mcp__outline__documents_update",
            "tool_input": {"text": "접속: https://Wiki.Team-Docs.invalid:8443/doc/x"},
        }
        for url in ("https://wiki.team-docs.invalid:8443", "wiki.team-docs.invalid"):
            with self.subTest(url=url):
                hosts = pre_tool_use.configured_outline_hosts({"FORGE_LEDGER_OUTLINE_URL": url})
                blocked = should_block(payload, outline_hosts=hosts)
                self.assertIsNotNone(blocked)
                assert blocked is not None
                self.assertIn("outline_host", blocked)
                self.assertNotIn("team-docs", blocked)
                self.assertIsNone(should_block({**payload, "tool_input": {"text": "주소 없음"}}, outline_hosts=hosts))
        self.assertIsNone(should_block(payload))  # 설정된 호스트가 없으면 호스트 검사는 없다
        # 호스트가 없거나 루프백이면 검사 목록에 올리지 않는다(`localhost`가 들어간 모든 입력을 막지 않게).
        self.assertEqual(pre_tool_use.configured_outline_hosts({}), ())
        self.assertEqual(
            pre_tool_use.configured_outline_hosts(
                {
                    "FORGE_LEDGER_OUTLINE_URL": "http://localhost:3000",
                    "CLAUDE_PLUGIN_OPTION_OUTLINE_URL": "http://127.0.0.1",
                }
            ),
            (),
        )
        self.assertEqual(
            pre_tool_use.configured_outline_hosts(
                {"CLAUDE_PLUGIN_OPTION_OUTLINE_URL": "https://u:p" + "@wiki.example.org:9/x"}
            ),
            ("wiki.example.org", "wiki.example.org:9"),
        )

    def test_outline_host_block_through_hook_process_env_and_profile(self) -> None:
        payload = {
            "tool_name": "mcp__outline__documents_info",
            "tool_input": {"id": "https://wiki.team-docs.invalid/doc/x"},
        }
        for name in ("FORGE_LEDGER_OUTLINE_URL", "CLAUDE_PLUGIN_OPTION_OUTLINE_URL"):
            with self.subTest(env=name):
                r = run_hook("pre_tool_use.py", payload, env={name: "https://wiki.team-docs.invalid"})
                self.assertEqual(r.returncode, 2)
                self.assertEqual(r.stderr, "forge-ledger: 비밀값(outline_host)이 있어 쓰기를 막았습니다\n")
        self.assertEqual(run_hook("pre_tool_use.py", payload).returncode, 0)
        profile = self.tmp_path / "outline-profile.yml"
        profile.write_text(
            "profiles:\n  wiki:\n    storage: repo-ledger\n    worklog: off\n"
            "    tracker:\n      kind: plane\n    forge:\n      kind: gitea\n"
            "    docs:\n      kind: outline\n      url: https://wiki.team-docs.invalid\n      token_env: WIKI_KEY\n",
            encoding="utf-8",
        )
        r = run_hook(
            "pre_tool_use.py",
            payload,
            env={**self.state_env, **home_env(self.tmp_path), "FORGE_LEDGER_PROFILES_FILE": str(profile)},
        )
        self.assertEqual(r.returncode, 2, r.stderr)
        # 파일 쓰기에는 프로필을 읽지 않고, 입력 해석 실패는 통과(fail open)한다.
        self.assertEqual(run_hook("pre_tool_use.py", raw_stdin="not json").returncode, 0)

    def test_outline_host_check_ignores_short_hosts_in_keys_and_other_domains(self) -> None:
        cases = (
            ("http://doc:3000", {"documentId": "aB3kX9mP2q"}),
            ("http://wiki:3000", {"text": "see https://wikipedia.org/page"}),
            ("https://wiki.co", {"text": "see https://wiki.com/page"}),
            ("http://docs:3000", {"docs": ["documents", "docsify"]}),
        )
        for url, tool_input in cases:
            with self.subTest(url=url):
                hosts = pre_tool_use.configured_outline_hosts({"FORGE_LEDGER_OUTLINE_URL": url})
                self.assertTrue(hosts)
                self.assertIsNone(
                    should_block(
                        {"tool_name": "mcp__outline__documents_info", "tool_input": tool_input}, outline_hosts=hosts
                    )
                )
        # 키 이름이 호스트와 같아도 값에 없으면 통과하고, 값에 있으면 막는다.
        hosts = pre_tool_use.configured_outline_hosts({"FORGE_LEDGER_OUTLINE_URL": "http://doc:3000"})
        self.assertIsNone(
            should_block({"tool_name": "mcp__outline__x", "tool_input": {"doc": "문서"}}, outline_hosts=hosts)
        )
        self.assertIsNotNone(
            should_block(
                {"tool_name": "mcp__outline__x", "tool_input": {"list": ["http://doc:3000/d/1"]}}, outline_hosts=hosts
            )
        )

    def test_outline_host_check_normalizes_direct_arguments(self) -> None:
        payload = {"tool_name": "mcp__outline__x", "tool_input": {"text": "https://wiki.team-docs.invalid/d"}}
        self.assertIsNotNone(should_block(payload, outline_hosts=["Wiki.Team-Docs.Invalid"]))
        clean = {"tool_name": "mcp__outline__x", "tool_input": {"text": "깨끗한 본문"}}
        self.assertIsNone(should_block(clean, outline_hosts=["", "  "]))

    def test_outline_host_check_sees_percent_encoding_and_schemeless_urls(self) -> None:
        for text in ("https://wiki%2Eteam-docs%2Einvalid/doc/x", "https://%77iki.team-docs.invalid/doc/x"):
            with self.subTest(text=text):
                hosts = pre_tool_use.configured_outline_hosts(
                    {"FORGE_LEDGER_OUTLINE_URL": "wiki.team-docs.invalid/a//b"}
                )
                self.assertEqual(hosts, ("wiki.team-docs.invalid",))
                self.assertIsNotNone(
                    should_block({"tool_name": "mcp__outline__x", "tool_input": {"text": text}}, outline_hosts=hosts)
                )

    def test_outline_loopback_variants_are_not_checked(self) -> None:
        for url in ("http://localhost.:3000", "http://sub.localhost:3000", "http://LOCALHOST", "http://[::1]:3000"):
            with self.subTest(url=url):
                self.assertEqual(pre_tool_use.configured_outline_hosts({"FORGE_LEDGER_OUTLINE_URL": url}), ())

    def test_outline_host_block_survives_broken_profile_file(self) -> None:
        profile = self.tmp_path / "broken.yml"
        profile.write_text("profiles: [broken", encoding="utf-8")
        payload = {
            "tool_name": "mcp__outline__documents_info",
            "tool_input": {"id": "https://wiki.team-docs.invalid/d"},
        }
        env = {
            **self.state_env,
            "FORGE_LEDGER_PROFILES_FILE": str(profile),
            "FORGE_LEDGER_OUTLINE_URL": "https://wiki.team-docs.invalid",
        }
        r = run_hook("pre_tool_use.py", payload, env=env)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertEqual(r.stderr, "forge-ledger: 비밀값(outline_host)이 있어 쓰기를 막았습니다\n")

    def test_outline_host_is_blocked_in_ledger_file_writes_from_env_only(self) -> None:
        write = {
            "tool_name": "Write",
            "tool_input": {
                "file_path": "/r/.ledger/design/data.md",
                "content": "접속 https://wiki.team-docs.invalid/d",
            },
        }
        hosts = pre_tool_use.configured_outline_hosts({"FORGE_LEDGER_OUTLINE_URL": "https://wiki.team-docs.invalid"})
        blocked = should_block(write, outline_hosts=hosts)
        self.assertIsNotNone(blocked)
        assert blocked is not None
        self.assertIn("outline_host", blocked)
        self.assertNotIn("team-docs", blocked)
        self.assertIsNone(should_block(write))
        other = {
            "tool_name": "Write",
            "tool_input": {"file_path": "/r/src/a.py", "content": "https://wiki.team-docs.invalid"},
        }
        self.assertIsNone(should_block(other, outline_hosts=hosts))  # .ledger 밖의 쓰기는 대상이 아니다
        multi = {
            "tool_name": "MultiEdit",
            "tool_input": {
                "file_path": ".ledger/x.md",
                "edits": [{"old_string": "a", "new_string": "wiki.team-docs.invalid"}],
            },
        }
        self.assertIsNotNone(should_block(multi, outline_hosts=hosts))
        profile = self.tmp_path / "broken-write.yml"
        profile.write_text("profiles: [broken", encoding="utf-8")
        for name in ("FORGE_LEDGER_OUTLINE_URL", "CLAUDE_PLUGIN_OPTION_OUTLINE_URL"):
            with self.subTest(env=name):
                r = run_hook(
                    "pre_tool_use.py",
                    write,
                    env={
                        **self.state_env,
                        "FORGE_LEDGER_PROFILES_FILE": str(profile),
                        name: "https://wiki.team-docs.invalid",
                    },
                )
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertEqual(r.stderr, "forge-ledger: 비밀값(outline_host)이 있어 쓰기를 막았습니다\n")
        self.assertEqual(run_hook("pre_tool_use.py", write, env=self.state_env).returncode, 0)

    def test_maybe_refresh_runs_with_only_outline_token_when_docs_is_outline(self) -> None:
        save_config(
            LedgerConfig(
                method_version=1,
                workspace="forge",
                projects=[PlaneProject(key="CORE", title="Core", default=True)],
                docs="outline",
                outline_collection="문서",
            ),
            self.repo / ".ledger" / "ledger.yml",
        )
        self._register(NOW - timedelta(hours=1), "forge")
        env = {"FORGE_LEDGER_OUTLINE_URL": "https://<OUTLINE_HOST>", "FORGE_LEDGER_OUTLINE_TOKEN": "ol_api_" + "a" * 38}
        started, spawned = self._refresh(env)
        self.assertTrue(started)
        self.assertEqual(len(spawned), 1)
        # docs: plane이면 Outline 토큰만으로는 갱신하지 않는다.
        save_config(
            LedgerConfig(
                method_version=1, workspace="forge", projects=[PlaneProject(key="CORE", title="Core", default=True)]
            ),
            self.repo / ".ledger" / "ledger.yml",
        )
        self.assertEqual(self._refresh(env), (False, []))

    def test_file_writes_skip_broken_profiles(self) -> None:
        profile = self.tmp_path / "broken.yml"
        profile.write_text("profiles: [broken", encoding="utf-8")
        token = "ghp_" + "x" * 24
        for name, data in (
            ("Write", {"file_path": "/r/.ledger/x", "content": token}),
            ("Edit", {"file_path": "/r/.ledger/x", "new_string": token}),
        ):
            with self.subTest(tool=name):
                output, error = io.StringIO(), io.StringIO()
                with (
                    patch.dict(os.environ, {"FORGE_LEDGER_PROFILES_FILE": str(profile)}, clear=True),
                    patch.object(
                        pre_tool_use, "load_profiles", side_effect=AssertionError("unexpected profile load")
                    ) as load,
                    patch("sys.stdin", io.StringIO(json.dumps({"tool_name": name, "tool_input": data}))),
                    redirect_stdout(output),
                    redirect_stderr(error),
                ):
                    result = pre_tool_use.main()
                self.assertEqual(result, 2)
                self.assertEqual(output.getvalue(), "")
                self.assertEqual(error.getvalue(), "forge-ledger: 비밀값(github_token)이 있어 쓰기를 막았습니다\n")
                load.assert_not_called()

    def test_mcp_server_without_tool_is_checked(self) -> None:
        payload = {"tool_name": "mcp__example-memory", "tool_input": {"text": "ghp_" + "x" * 24}}
        self.assertIsNotNone(should_block(payload, ["example-memory"]))

    def test_mcp_union_matches_only_server_with_broken_file_fallback(self) -> None:
        profile = self.tmp_path / "profiles.yml"
        profile.write_text(
            "profiles:\n  selected:\n    storage: repo-ledger\n    worklog: plane\n"
            "    tracker:\n      kind: plane\n    forge:\n      kind: gitea\n"
            "  other:\n    storage: repo-ledger\n    worklog: plane\n"
            "    tracker:\n      kind: plane\n    forge:\n      kind: gitea\n"
            '    secret_check_mcp: ["  example-memory  "]\n'
            f"rules:\n  - path: {self.repo}\n    profile: selected\n",
            encoding="utf-8",
        )
        env = {**self.state_env, "FORGE_LEDGER_PROFILES_FILE": str(profile), "CLAUDE_PROJECT_DIR": str(self.repo)}
        registration = json.loads((HOOKS_DIR / "hooks.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"][0]
        command = registration["hooks"][0]["command"].replace("${CLAUDE_PLUGIN_ROOT}", str(PLUGIN_ROOT))
        token = "ghp_" + "x" * 24

        def invoke(name: str, data: dict[str, object], hook_env: dict[str, str]) -> subprocess.CompletedProcess[str]:
            if re.fullmatch(registration["matcher"], name) is None:
                return subprocess.CompletedProcess([], 0, "", "")
            return subprocess.run(
                shlex.split(command),
                input=json.dumps({"tool_name": name, "tool_input": data}),
                text=True,
                encoding="utf-8",
                capture_output=True,
                env=child_env(hook_env),
                check=False,
            )

        listed = invoke("mcp__prefix_EXAMPLE-MEMORY_suffix__save", {"nested": {"text": token}}, env)
        unlisted = invoke("mcp__other__save", {"text": token}, env)
        tool_only = invoke("mcp__other__example-memory", {"text": token}, env)
        listed_in_other_profile, not_listed, match_only_tool = (
            listed.returncode,
            unlisted.returncode,
            tool_only.returncode,
        )
        self.assertEqual((listed_in_other_profile, not_listed, match_only_tool), (2, 0, 0))
        self.assertIn("github_token", listed.stderr)
        self.assertNotIn(token, listed.stderr)
        self.assertEqual((unlisted.stderr, tool_only.stderr), ("", ""))
        self.assertEqual(invoke("mcp__example-memory__save", {"text": "clean"}, env).returncode, 0)
        other_env = {**env, "CLAUDE_PROJECT_DIR": str(self.tmp_path / "elsewhere")}
        self.assertEqual(invoke("mcp__example-memory__save", {"text": token}, other_env).returncode, 2)

        for invalid in (
            "profiles: [broken",
            profile.read_text(encoding="utf-8").replace('["  example-memory  "]', '[""]'),
        ):
            profile.write_text(invalid, encoding="utf-8")
            write = invoke("MultiEdit", {"file_path": r"C:\\r\\.ledger\\x", "edits": [{"new_string": token}]}, env)
            builtin = invoke("mcp__plugin_forge-ledger_plane__save", {"text": token}, env)
            extra = invoke("mcp__example-memory__save", {"text": token}, env)
            broken_file_write, broken_builtin, broken_extra = write.returncode, builtin.returncode, extra.returncode
            self.assertEqual((broken_file_write, broken_builtin, broken_extra), (2, 2, 0))
            self.assertNotIn(token, write.stderr + builtin.stderr)
            self.assertEqual(extra.stderr, "")
        profile.unlink()
        self.assertEqual(invoke("mcp__example-memory__save", {"text": token}, env).returncode, 0)
        self.assertEqual(invoke("mcp__plugin_forge-ledger_plane__save", {"text": token}, env).returncode, 2)

    def test_pre_tool_use_fail_open_on_bad_json(self) -> None:
        r = run_hook("pre_tool_use.py", raw_stdin="not json")
        self.assertEqual(r.returncode, 0)

    def test_block_ipv6_and_allow_non_ipv6(self) -> None:
        p = {"tool_name": "Write", "tool_input": {"file_path": "/r/.ledger/design/data.md", "content": "fd00::42"}}
        blocked = should_block(p)
        self.assertIsNotNone(blocked)
        assert blocked is not None
        self.assertIn("ipv6", blocked)
        self.assertIsNone(
            should_block(
                {
                    "tool_name": "Write",
                    "tool_input": {"file_path": "/r/.ledger/design/data.md", "content": "::1 10:30:00 std::vector"},
                }
            )
        )

    def _plugin_copy(self) -> Path:
        root = self.tmp_path / "plugin-copy"
        shutil.copytree(PLUGIN_ROOT, root, ignore=shutil.ignore_patterns("__pycache__"))
        return root

    def test_secret_hook_check_silent_when_healthy(self) -> None:
        self.assertIsNone(check_secret_hook(PLUGIN_ROOT))

    def test_secret_hook_check_reports_missing_file(self) -> None:
        root = self._plugin_copy()
        (root / "hooks" / "pre_tool_use.py").unlink()
        message = check_secret_hook(root)
        assert message is not None
        self.assertTrue(message.startswith("경고: 비밀값 검사 훅(PreToolUse)이 동작하지 않습니다: "))
        self.assertTrue(message.endswith(". docs/windows.md 확인"))
        self.assertEqual(len(message.splitlines()), 1)

    def test_secret_hook_check_reports_import_error(self) -> None:
        root = self._plugin_copy()
        (root / "hooks" / "pre_tool_use.py").write_text("def broken(:\n", encoding="utf-8")
        message = check_secret_hook(root)
        assert message is not None
        self.assertIn("비밀값 검사 훅(PreToolUse)이 동작하지 않습니다", message)

    def test_secret_hook_check_reports_broken_hooks_json(self) -> None:
        root = self._plugin_copy()
        (root / "hooks" / "hooks.json").write_text("{", encoding="utf-8")
        self.assertIsNotNone(check_secret_hook(root))

    def test_secret_hook_check_reports_command_without_wrapper(self) -> None:
        root = self._plugin_copy()
        path = root / "hooks" / "hooks.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["hooks"]["PreToolUse"][0]["hooks"][0]["command"] = "python3 x.py"
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertIsNotNone(check_secret_hook(root))

    def test_secret_hook_check_reports_sample_not_blocked(self) -> None:
        root = self._plugin_copy()
        path = root / "hooks" / "pre_tool_use.py"
        path.write_text(
            path.read_text(encoding="utf-8") + "\n\ndef should_block(payload, extra_servers=()):\n    return None\n",
            encoding="utf-8",
        )
        message = check_secret_hook(root)
        assert message is not None
        self.assertIn("표본", message)

    def test_session_start_prints_secret_hook_warning_without_project(self) -> None:
        out = io.StringIO()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("ledger.stdio.configure"),
            patch.object(session_start, "check_secret_hook", return_value="경고: 시험"),
            redirect_stdout(out),
        ):
            self.assertEqual(session_start.main(), 0)
        self.assertEqual(out.getvalue(), "경고: 시험\n")

    def test_session_start_secret_hook_check_exception_becomes_warning(self) -> None:
        out = io.StringIO()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("ledger.stdio.configure"),
            patch.object(session_start, "check_secret_hook", side_effect=RuntimeError("x")),
            redirect_stdout(out),
        ):
            self.assertEqual(session_start.main(), 0)
        self.assertIn("비밀값 검사 훅(PreToolUse)이 동작하지 않습니다", out.getvalue())

    def test_session_start_output_unchanged_when_healthy(self) -> None:
        env = {**self.state_env, **self.opts, "CLAUDE_PROJECT_DIR": str(self.repo)}

        def run(check: object) -> str:
            out = io.StringIO()
            with (
                patch.dict(os.environ, env, clear=True),
                patch("ledger.stdio.configure"),
                patch.object(session_start, "check_secret_hook", check),
                redirect_stdout(out),
            ):
                self.assertEqual(session_start.main(), 0)
            return out.getvalue()

        self.assertEqual(run(session_start.check_secret_hook), run(lambda _root: None))


if __name__ == "__main__":
    unittest.main()
