from __future__ import annotations

import io
import json
import os
import secrets
import sqlite3
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any, Mapping
from unittest.mock import patch

from ledger import factory
from ledger.cli import main
from ledger.config import LedgerConfig, PlaneProject, save_config
from ledger.hubstore import load_registry
from ledger.hubsync import MissingForgeUrl, sync_lock
from ledger.ratelimit import RateLimiter, make_shared_limiter
from tests.fakes import FakePlaneServer
from tests.hub_fakes import FakeGiteaServer
from tests.platform_support import child_env, home_env, nt_rules

_SCRIPT = Path(__file__).resolve().parent.parent / "plugins" / "forge-ledger" / "scripts" / "ledger.py"
_EMPTY_TEXT = "등록된 저장소 없음 — ledger sync로 등록하세요"
_BUSY_TEXT = "다른 대조가 진행 중입니다"


class _CountingLimiter:
    def __init__(self) -> None:
        self.acquired = 0

    def acquire(self) -> None:
        self.acquired += 1


class HubCliTest(unittest.TestCase):
    def _profiles(self, entries: list[tuple[Path, str]], *, rule: Path | None = None) -> Path:
        path = self.tmp / "profiles.yml"
        text = """profiles:
  memory:
    storage: agent-memory
    worklog: off
    tracker:
      kind: plane
      workspace: forge
    forge:
      kind: gitea
    instructions:
      record: [save]
      search: find
  future:
    storage: agent-memory
    worklog: off
    tracker:
      kind: linear
      workspace: future
    forge:
      kind: gitlab
    instructions:
      record: [save]
      search: find
"""
        if rule is not None:
            text += f"rules:\n  - path: {rule}\n    profile: memory\n"
        if entries:
            text += "repos:\n"
        for repo, kind in entries:
            text += f"  - path: {repo}\n    profile: {kind}\n"
            if kind == "future":
                text += "    tracker: linear\n    forge: gitlab\n    linear:\n      team: APP\n"
                text += "      project_id: abc\n      project_name: Example\n"
            else:
                text += "    tracker: plane\n    forge: gitea\n    plane:\n      projects:\n"
                text += "        - key: HUB\n          title: 계획\n          default: true\n"
        path.write_text(text, encoding="utf-8")
        return path

    def _snapshot(self, roots: tuple[Path, ...]) -> list[tuple[str, str, bytes]]:
        return [
            (str(path), "dir" if path.is_dir() else "file", b"" if path.is_dir() else path.read_bytes())
            for root in roots
            if root.exists()
            for path in [root, *sorted(root.rglob("*"))]
        ]

    def test_preflight_rejections_leave_state_untouched(self) -> None:
        repo = self._git_repo("manual-preflight", "git@host:o/manual.git")
        profile = self._profiles([], rule=repo)
        env = {**self.env, "FORGE_LEDGER_PROFILES_FILE": str(profile)}
        for mode in ("rule", "future", "invalid"):
            if mode == "future":
                self._profiles([(repo, "future")])
            elif mode == "invalid":
                profile.write_text("profiles: [invalid\n", encoding="utf-8")
            before = self._snapshot((repo, self.state_dir))
            with (
                patch("ledger.hubcli.sync_lock") as lock,
                patch("ledger.hubcli.HubStore") as store,
                patch("ledger.hubcli.make_forge") as forge,
                patch("ledger.hubcli.make_pm") as pm,
                patch("ledger.factory.make_shared_limiter") as limiter,
            ):
                rc, _, err = self._cli("sync", "--repo", str(repo), env=env)
            self.assertEqual(rc, 5 if mode == "future" else 1, err)
            self.assertEqual(self._snapshot((repo, self.state_dir)), before)
            for mock in (lock, store, forge, pm, limiter):
                mock.assert_not_called()
            if mode == "rule":
                self.assertIn("docs/profiles.md", err)
        self.assertEqual((self.gitea.requests, self.plane.requests), ([], []))

    def test_rule_only_unsupported_profiles_exit_five(self) -> None:
        repo = self._git_repo("rule-future", "https://forge.invalid/group/repo.git")
        profile = self._profiles([], rule=repo)
        original = profile.read_text(encoding="utf-8").replace("    profile: memory", "    profile: future")
        env = {**self.env, "FORGE_LEDGER_PROFILES_FILE": str(profile)}
        for forge in ("gitlab", "gitea"):
            profile.write_text(original.replace("      kind: gitlab", f"      kind: {forge}"), encoding="utf-8")
            rc, _, err = self._cli("sync", "--repo", str(repo), env=env)
            self.assertEqual(rc, 5, err)
            self.assertIn("Linear", err)

    def test_registered_clone_with_unsupported_tracker_does_not_block_sync(self) -> None:
        clone = self._git_repo("other-clone", "git@host:o/n.git")
        self._write_ledger(clone)
        for repo in (self.repo, clone):
            rc, _, err = self._cli("sync", "--repo", str(repo))
            self.assertEqual(rc, 0, err)
        (clone / ".ledger" / "ledger.yml").write_text(
            "method_version: 1\ntracker: linear\nlinear:\n  workspace: ws\n  team: APP\n"
            "  projects:\n    - key: id\n      title: App\n",
            encoding="utf-8",
        )
        rc, out, err = self._cli("sync", "--repo", str(self.repo))
        self.assertEqual(rc, 0, err)
        self.assertIn("o/n gitea: ok", out)

    def test_mixed_registered_profiles_continue_after_future(self) -> None:
        from ledger.hubsync import sync_repo

        bad = self._git_repo("bad-profile", "git@host:o/bad.git")
        good = self._git_repo("good-profile", "git@host:o/good.git")
        profile = self._profiles([(bad, "memory"), (good, "memory")])
        env = {**self.env, "FORGE_LEDGER_PROFILES_FILE": str(profile)}
        for repo in (bad, good):
            rc, _, err = self._cli("sync", "--repo", str(repo), env=env)
            self.assertEqual(rc, 0, err)
        self._profiles([(bad, "future"), (good, "memory")])
        self.gitea.requests.clear()
        self.plane.requests.clear()
        processed: list[str] = []
        plane_requests: dict[str, int] = {}

        def observe(store: Any, ref: Any, *args: Any, **kwargs: Any) -> Any:
            before = len(self.plane.requests)
            result = sync_repo(store, ref, *args, **kwargs)
            processed.append(ref.path)
            plane_requests[ref.path] = len(self.plane.requests) - before
            return result

        with patch("ledger.hubsync.sync_repo", side_effect=observe):
            rc, out, _ = self._cli("sync", env=env)
        self.assertEqual(rc, 2)
        self.assertIn("o/good gitea: ok", out)
        self.assertNotIn("o/bad gitea:", out)
        self.assertTrue(self.gitea.requests)
        self.assertFalse(any("/bad" in str(request) for request in self.gitea.requests))
        self.assertEqual(processed, [str(good)])
        self.assertEqual(plane_requests.get(str(bad), 0), 0)
        self.assertGreater(plane_requests[str(good)], 0)

    def test_sync_from_invalid_cwd_continues_registered_repos(self) -> None:
        bad = self._git_repo("cwd-bad", "git@host:o/bad.git")
        good = self._git_repo("cwd-good", "git@host:o/good.git")
        profile = self._profiles([(good, "memory")])
        env = {**self.env, "FORGE_LEDGER_PROFILES_FILE": str(profile)}
        self.assertEqual(self._cli("sync", "--repo", str(good), env=env)[0], 0)
        for kind in ("future", "rule", "conflict"):
            if kind == "future":
                self._profiles([(good, "memory"), (bad, "future")])
            else:
                self._profiles([(good, "memory")], rule=bad)
                if kind == "conflict":
                    profile.write_text(
                        profile.read_text(encoding="utf-8").replace(
                            "repos:\n", f"  - path: {bad}\n    profile: future\nrepos:\n"
                        ),
                        encoding="utf-8",
                    )
            self.gitea.requests.clear()
            self.plane.requests.clear()
            rc, out, _ = self._cli("sync", env=env, cwd=bad)
            self.assertEqual(rc, 2, kind)
            self.assertIn(f"{bad} -: failed", out)
            self.assertIn("o/good gitea: ok", out)
            self.assertTrue(self.gitea.requests)
            self.assertTrue(self.plane.requests)
            self.assertNotIn(str(bad), load_registry(self.state_dir))

    def test_explicit_broken_default_ledger_keeps_legacy_message(self) -> None:
        (self.repo / ".ledger" / "ledger.yml").write_text("method_version: x\n", encoding="utf-8")
        for args, cwd in ((("sync", "--repo", str(self.repo)), None), (("sync",), self.repo)):
            rc, out, err = self._cli(*args, cwd=cwd)
            self.assertEqual((rc, out, err), (1, "", "ledger.yml을 읽지 못했다\n"))

    def test_explicit_broken_profile_is_not_ledger_error(self) -> None:
        profile = self.tmp / "bad-profile.yml"
        profile.write_text("profiles: [invalid\n", encoding="utf-8")
        rc, _, err = self._cli(
            "sync", "--repo", str(self.repo), env={**self.env, "FORGE_LEDGER_PROFILES_FILE": str(profile)}
        )
        self.assertEqual(rc, 1)
        self.assertNotIn("ledger.yml을 읽지 못했다", err)

    def test_file_and_manual_workspace_are_registered_from_settings(self) -> None:
        from ledger.hubstore import HubStore
        from ledger.hubsync import repo_ref
        from ledger.settings import resolve_settings

        manual = self._git_repo("manual-workspace", "git@host:o/manual.git")
        profile = self._profiles([(manual, "memory")])
        env = {**self.env, "FORGE_LEDGER_PROFILES_FILE": str(profile), "FORGE_LEDGER_PLANE_WORKSPACE": "standard"}
        text = profile.read_text(encoding="utf-8").replace("      workspace: forge\n", "")
        text = text.replace(
            "repos:\n",
            "  file:\n    storage: repo-ledger\n    worklog: off\n"
            "    tracker:\n      kind: plane\n      workspace: profile\n"
            "    forge:\n      kind: gitea\n"
            "    instructions:\n      record: [save]\n      search: find\n"
            f"repos:\n  - path: {self.repo}\n    profile: file\n",
        )
        profile.write_text(text, encoding="utf-8")
        file_ref = repo_ref(resolve_settings(self.repo, env, exact_root=True), "git@host:o/n.git", env=env)
        manual_ref = repo_ref(resolve_settings(manual, env, exact_root=True), "git@host:o/manual.git", env=env)
        self.assertEqual((file_ref.tracker_workspace, manual_ref.tracker_workspace), ("forge", "standard"))
        for repo in (self.repo, manual):
            rc, _, err = self._cli("sync", "--repo", str(repo), env=env)
            self.assertEqual(rc, 0, err)
        rows = {row.name: row.tracker_workspace for row in HubStore(self.state_dir).repos()}
        self.assertEqual(rows, {"n": "forge", "manual": "standard"})

    def test_manual_repo_registration_uses_profile_projects(self) -> None:
        repo = self._git_repo("manual", "git@host:o/manual.git")
        profile = self.tmp / "profiles.yml"
        profile.write_text(
            f"""profiles:
  memory:
    storage: agent-memory
    worklog: off
    tracker:
      kind: plane
      workspace: forge
    forge:
      kind: gitea
    instructions:
      record: [save]
      search: find
repos:
  - path: {repo}
    profile: memory
    tracker: plane
    forge: gitea
    plane:
      projects:
        - key: HUB
          title: 계획
          default: true
""",
            encoding="utf-8",
        )
        env = {**self.env, "FORGE_LEDGER_PROFILES_FILE": str(profile)}
        code, _, err = self._cli("sync", "--repo", str(repo), env=env)
        self.assertEqual(code, 0, err)
        from ledger.hubstore import HubStore

        store = HubStore(self.state_dir)
        [row] = store.repos()
        [project] = store.entities(row.id, "tracker_project")
        project_attrs = project.attrs
        self.assertEqual(project_attrs["title"], "계획")
        self.assertTrue(project_attrs["default"])

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.state_dir = self.tmp / "state"
        self.gitea = FakeGiteaServer()
        self.addCleanup(self.gitea.close)
        self.gitea.issues = [
            {"number": n, "title": f"이슈 {n}", "labels": [], "created_at": "2026-11-20T00:00:00Z"} for n in (1, 2, 3)
        ]
        self.plane = FakePlaneServer()
        self.addCleanup(self.plane.close)
        self.plane.projects = {"p1": {"id": "p1", "identifier": "HUB", "name": "허브"}}
        self.plane.cycles = {
            "p1": [
                {"id": "c1", "name": "허브 골격", "end_date": "2026-11-29", "total_issues": 8, "completed_issues": 3}
            ]
        }
        self.gitea_token = "tok" + "g" * 30
        self.plane_token = "tok" + "p" * 30
        self.env = {
            "FORGE_LEDGER_STATE_DIR": str(self.state_dir),
            "FORGE_LEDGER_GITEA_URL": self.gitea.base_url,
            "FORGE_LEDGER_GITEA_TOKEN": self.gitea_token,
            "FORGE_LEDGER_PLANE_URL": self.plane.base_url,
            "FORGE_LEDGER_PLANE_TOKEN": self.plane_token,
        }
        self.repo = self._git_repo("work", "git@host:o/n.git")
        self._write_ledger(self.repo)

    def _git_repo(self, name: str, remote: str) -> Path:
        root = self.tmp / name
        root.mkdir()
        for command in (["git", "init", "-q"], ["git", "remote", "add", "origin", remote]):
            subprocess.run(command, cwd=root, check=True, capture_output=True)
        return root

    def _write_ledger(self, root: Path) -> None:
        config = LedgerConfig(method_version=1, workspace="forge", projects=[PlaneProject("HUB", "허브", True)])
        save_config(config, root / ".ledger" / "ledger.yml")

    def _cli(self, *args: str, env: Mapping[str, str] | None = None, cwd: Path | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        previous = os.getcwd()
        os.chdir(cwd if cwd is not None else self.tmp)
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = main(list(args), env=self.env if env is None else env)
        finally:
            os.chdir(previous)
        return code, out.getvalue(), err.getvalue()

    def _status(self) -> dict[str, Any]:
        code, out, _ = self._cli("status", "--json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        return {repo["repo"]: repo for repo in data["repos"]}

    def test_gitea_registration_ignores_broken_nested_ssh_repo(self) -> None:
        from ledger.hubstore import save_registry

        other = self._git_repo("broken", "ssh://forge.invalid/parent/o/r.git")
        self._write_ledger(other)
        (other / ".ledger" / "ledger.yml").write_text("plane: [broken", encoding="utf-8")
        save_registry(self.state_dir, [str(other)])
        target = self._git_repo("target", "ssh://forge.invalid/o/r.git")
        rc, out, err = self._cli("sync", "--repo", str(target))
        self.assertEqual((rc, out), (0, "o/r gitea: ok\n"), err)
        self.assertEqual(load_registry(self.state_dir), [str(other), str(target)])

    def test_explicit_switch_ignores_distinct_nested_gitlab_repo(self) -> None:
        from ledger.hubstore import HubStore, save_registry

        for label, remote in (
            ("scp", "forge.invalid:parent/o/r.git"),
            ("http", "https://forge.invalid/install/parent/o/r.git"),
        ):
            with self.subTest(remote=remote):
                state = self.tmp / ("state-" + label)
                env = {
                    **self.env,
                    "FORGE_LEDGER_STATE_DIR": str(state),
                    "FORGE_LEDGER_GITLAB_URL": "https://forge.invalid/install",
                }
                target = self._git_repo("target-" + label, "forge.invalid:o/r.git")
                self.assertEqual(self._cli("sync", "--repo", str(target), env=env)[0], 0)
                store = HubStore(state)
                [previous] = store.repos()
                other = self._git_repo("nested-" + label, remote)
                gitlab = LedgerConfig(method_version=1, workspace="", forge="gitlab", projects=[])
                for repo in (target, other):
                    save_config(gitlab, repo / ".ledger" / "ledger.yml")
                save_registry(state, [str(target), str(other)])
                rc, out, err = self._cli("sync", "--repo", str(target), env=env)
                self.assertEqual((rc, out), (0, "o/r gitlab: skipped (no_token)\n"), err)
                [current] = store.repos()
                self.assertEqual((current.id, current.forge), (previous.id, "gitlab"))

    def test_invalid_gitlab_url_fails_only_affected_sync_path(self) -> None:
        from ledger.hubstore import save_registry

        bad = self._git_repo("bad-url", "https://forge.invalid/lab/group/repo.git")
        save_config(
            LedgerConfig(method_version=1, workspace="", forge="gitlab", projects=[]), bad / ".ledger" / "ledger.yml"
        )
        save_registry(self.state_dir, [str(bad), str(self.repo)])
        env = {
            **self.env,
            **home_env(self.tmp),
            "FORGE_LEDGER_GITLAB_URL": "private-marker",
            "FORGE_LEDGER_GITLAB_TOKEN": secrets.token_hex(),
        }
        rc, out, err = self._cli("sync", "--repo", str(bad), env=env)
        with self.subTest(explicit=True):
            self.assertEqual((rc, out, err), (1, "", "설정 오류: FORGE_LEDGER_GITLAB_URL\n"))
        profile = self.tmp / "profiles.yml"
        profile.write_text(
            "profiles:\n  named:\n    storage: repo-ledger\n    worklog: off\n"
            "    tracker:\n      kind: plane\n    forge:\n      kind: gitlab\n"
            "      url: private-marker\n      token_env: SAMPLE_READ\n"
            f"rules:\n  - path: {bad}\n    profile: named\n",
            encoding="utf-8",
        )
        env.update({"FORGE_LEDGER_PROFILES_FILE": str(profile), "SAMPLE_READ": secrets.token_hex()})
        del env["FORGE_LEDGER_GITLAB_URL"]
        for cwd in (self.tmp, bad):
            with self.subTest(cwd=cwd.name):
                rc, out, err = self._cli("sync", env=env, cwd=cwd)
                self.assertEqual(rc, 1)
                self.assertIn(f"{bad} gitlab: failed (config)", out)
                self.assertIn("o/n gitea: ok", out)
                self.assertNotIn("private-marker", out + err)

    def test_full_sync_source_failure_outranks_config_error(self) -> None:
        from ledger.hubstore import save_registry

        bad = self._git_repo("bad-url-mixed", "https://forge.invalid/lab/group/repo.git")
        save_config(
            LedgerConfig(method_version=1, workspace="", forge="gitlab", projects=[]), bad / ".ledger" / "ledger.yml"
        )
        save_registry(self.state_dir, [str(bad), str(self.repo)])
        env = {
            **self.env,
            **home_env(self.tmp),
            "FORGE_LEDGER_GITLAB_URL": "private-marker",
            "FORGE_LEDGER_GITLAB_TOKEN": secrets.token_hex(),
        }
        self.gitea.status_queue = [401] * 5
        rc, out, err = self._cli("sync", env=env)
        self.assertEqual(rc, 2, err)
        self.assertIn(f"{bad} gitlab: failed (config)", out)
        self.assertIn("o/n gitea: failed (auth)", out)
        self.assertNotIn("private-marker", out + err)

    def test_missing_gitlab_url_skips_before_registration(self) -> None:
        from ledger.hubstore import HubStore, save_registry

        repo = self._git_repo("gitlab-missing", "https://forge.invalid/lab/Group/Repo.git")
        config = LedgerConfig(
            method_version=1, workspace="ws", forge="gitlab", projects=[PlaneProject("APP", "Project", True)]
        )
        save_config(config, repo / ".ledger" / "ledger.yml")
        env = {**self.env, **home_env(self.tmp), "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "profiles.yml")}
        for registered in (False, True):
            if registered:
                store = HubStore(self.state_dir)
                store.upsert_repo("Group", "Repo", str(repo), "ws", forge="gitlab")
                save_registry(self.state_dir, [str(repo)])
            before = load_registry(self.state_dir)
            with patch("ledger.hubcli.make_forge") as forge, patch("ledger.hubcli.make_pm") as pm:
                rc, out, err = self._cli("sync", "--repo", str(repo), env=env)
            self.assertEqual(rc, 0)
            self.assertIn("gitlab: skipped (no_token)", out)
            event = json.loads(err)
            self.assertEqual(
                (event["source"], event["result"], event["correlation_id"], event["api_calls"]),
                ("gitlab", "skipped", "", 0),
            )
            self.assertEqual(load_registry(self.state_dir), before)
            forge.assert_not_called()
            pm.assert_not_called()

    def test_linear_gitlab_https_without_url_is_unsupported(self) -> None:
        repo = self._git_repo("linear-http", "https://forge.invalid/group/repo.git")
        profile = self._profiles([(repo, "future")])
        env = {**self.env, "FORGE_LEDGER_PROFILES_FILE": str(profile)}
        rc, _, err = self._cli("sync", "--repo", str(repo), env=env)
        self.assertEqual(rc, 5, err)
        self.assertIn("Linear", err)
        subprocess.run(["git", "remote", "remove", "origin"], cwd=repo, check=True, capture_output=True)
        rc, _, err = self._cli("sync", "--repo", str(repo), env=env)
        self.assertEqual(rc, 5, err)

    def test_missing_gitlab_url_does_not_stop_other_registered_repos(self) -> None:
        from ledger.hubstore import HubStore, save_registry

        bad = self._git_repo("missing-cwd", "https://forge.invalid/lab/group/repo.git")
        save_config(
            LedgerConfig(
                method_version=1, workspace="ws", forge="gitlab", projects=[PlaneProject("APP", "Project", True)]
            ),
            bad / ".ledger" / "ledger.yml",
        )
        env = {**self.env, **home_env(self.tmp), "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "profiles.yml")}
        self.assertEqual(self._cli("sync", "--repo", str(self.repo), env=env)[0], 0)
        store = HubStore(self.state_dir)
        store.upsert_repo("group", "repo", str(bad), "ws", forge="gitlab")
        save_registry(self.state_dir, [str(bad), str(self.repo)])
        self.gitea.requests.clear()
        rc, out, err = self._cli("sync", env=env, cwd=bad)
        self.assertEqual(rc, 0, err)
        self.assertIn(f"{bad} gitlab: skipped (no_token)", out)
        self.assertIn("o/n gitea: ok", out)
        self.assertTrue(self.gitea.requests)
        self.assertEqual(load_registry(self.state_dir), [str(bad), str(self.repo)])
        events = [json.loads(line) for line in err.splitlines()]
        self.assertEqual(sum(event["source"] == "gitlab" for event in events), 1)

    def test_status_empty_message(self) -> None:
        code, out, err = self._cli("status")
        self.assertEqual((code, out, err), (0, _EMPTY_TEXT + "\n", ""))

    def test_reregister_preserves_roles_and_rejects_collisions(self) -> None:
        from ledger.hubstore import HubStore, REGISTRY_NAME

        reregister_rc = self._cli("sync", "--repo", str(self.repo))[0]
        self.assertEqual(reregister_rc, 0)
        original_rows = HubStore(self.state_dir).repos()
        reregister_rc = self._cli("sync", "--repo", str(self.repo))[0]
        registered_path_count = load_registry(self.state_dir).count(str(self.repo))
        self.assertEqual((reregister_rc, registered_path_count), (0, 1))
        self.assertEqual(HubStore(self.state_dir).repos(), original_rows)
        collision = self._git_repo("collision", "git@other-host:o/n.git")
        store = HubStore(self.state_dir)
        registry_before = (self.state_dir / REGISTRY_NAME).read_bytes()
        rows_before = store.repos()
        self.gitea.requests.clear()
        self.plane.requests.clear()
        collision_rc, _, collision_err = self._cli("sync", "--repo", str(collision))
        registry_after = (self.state_dir / REGISTRY_NAME).read_bytes()
        rows_after = store.repos()
        collision_requests = self.gitea.requests + self.plane.requests
        self.assertEqual(collision_rc, 1)
        self.assertIn("충돌", collision_err)
        self.assertEqual((registry_after, rows_after, collision_requests), (registry_before, rows_before, []))

    def test_register_after_previous_path_disappears(self) -> None:
        from ledger.hubstore import HubStore

        rc, _, err = self._cli("sync", "--repo", str(self.repo))
        self.assertEqual(rc, 0, err)
        original = HubStore(self.state_dir).repos()[0]
        shutil.rmtree(self.repo)
        moved = self._git_repo("moved", "git@host:o/n.git")
        for key in ("FORGE_LEDGER_GITEA_URL", "FORGE_LEDGER_PLANE_URL"):
            env = {**self.env, key: self.env[key] + "/other"}
            with self.subTest(key=key):
                rc, _, err = self._cli("sync", "--repo", str(moved), env=env)
                self.assertEqual(rc, 1, err)
                self.assertIn("충돌", err)
                self.assertEqual(HubStore(self.state_dir).repos(), [original])
                self.assertEqual(load_registry(self.state_dir), [str(self.repo)])
        rc, out, err = self._cli("sync", "--repo", str(moved))
        self.assertEqual(rc, 0, err)
        self.assertIn("o/n gitea: ok", out)
        rows = HubStore(self.state_dir).repos()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].id, original.id)
        self.assertEqual(rows[0].local_paths, tuple(sorted((str(self.repo), str(moved)))))
        self.assertEqual(load_registry(self.state_dir), sorted((str(self.repo), str(moved))))

    def test_move_without_current_forge_url_skips_forge(self) -> None:
        self.assertEqual(self._cli("sync", "--repo", str(self.repo))[0], 0)
        shutil.rmtree(self.repo)
        moved = self._git_repo("moved", "git@host:o/n.git")
        env = {key: value for key, value in self.env.items() if key != "FORGE_LEDGER_GITEA_URL"}
        rc, out, err = self._cli("sync", "--repo", str(moved), env=env)
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, "o/n gitea: skipped (no_token)\n")
        self.assertEqual(load_registry(self.state_dir), sorted((str(self.repo), str(moved))))

    def test_move_without_sync_history_reuses_existing_row(self) -> None:
        from ledger.hubstore import HubStore

        store = HubStore(self.state_dir)
        missing = str(self.tmp / "missing")
        old_id = store.upsert_repo("o", "n", missing, "")
        self.assertEqual(self._cli("sync", "--repo", str(self.repo))[0], 0)
        [row] = store.repos()
        self.assertEqual((row.id, set(row.local_paths)), (old_id, {missing, str(self.repo)}))

    def test_collision_is_rechecked_after_lock(self) -> None:
        from ledger.hubstore import HubStore, REGISTRY_NAME, save_registry

        other = self._git_repo("first", "git@other-host:o/n.git")
        state: dict[str, Any] = {}

        @contextmanager
        def concurrent_registration(state_dir: Path) -> Any:
            with sync_lock(state_dir) as acquired:
                store = HubStore(state_dir)
                store.upsert_repo("o", "n", str(other), "")
                save_registry(state_dir, [str(other)])
                state["registry"] = (state_dir / REGISTRY_NAME).read_bytes()
                state["rows"] = store.repos()
                yield acquired

        with patch("ledger.hubcli.sync_lock", concurrent_registration):
            rc, _, err = self._cli("sync", "--repo", str(self.repo))
        self.assertEqual(rc, 1)
        self.assertIn("충돌", err)
        self.assertEqual((self.state_dir / REGISTRY_NAME).read_bytes(), state["registry"])
        self.assertEqual(HubStore(self.state_dir).repos(), state["rows"])
        self.assertEqual((self.gitea.requests, self.plane.requests), ([], []))

    def test_sync_then_status_json(self) -> None:
        code, out, err = self._cli("sync", "--repo", str(self.repo))
        self.assertEqual(code, 0, err)
        self.assertIn("o/n gitea: ok", out)
        self.assertIn("o/n plane: ok", out)
        logs = [json.loads(line) for line in err.splitlines()]
        self.assertEqual([(line["source"], line["result"]) for line in logs], [("gitea", "ok"), ("plane", "ok")])
        self.assertEqual(load_registry(self.state_dir), [str(self.repo)])

        repo = self._status()["o/n"]
        self.assertEqual(repo["open_issues"], 3)
        cycle = repo["projects"][0]["cycle"]
        self.assertEqual((cycle["name"], cycle["completed"], cycle["total"]), ("허브 골격", 3, 8))
        self.assertEqual(
            {name: item["state"] for name, item in repo["sources"].items()}, {"gitea": "ok", "plane": "ok"}
        )

        code, text, _ = self._cli("status")
        self.assertEqual(code, 0)
        self.assertIn("열린 결함 (Gitea): 3", text)

        stored = [path.read_bytes() for path in self.state_dir.iterdir()]
        for token in (self.gitea_token, self.plane_token):
            self.assertNotIn(token, out + err + text)
            for content in stored:
                self.assertNotIn(token.encode(), content)

    def test_default_hub_clients_use_each_repo_workspace(self) -> None:
        other = self._git_repo("other-workspace", "git@host:o/other.git")
        save_config(LedgerConfig(1, "other", []), other / ".ledger" / "ledger.yml")
        for repo in (self.repo, other):
            self.assertEqual(self._cli("sync", "--repo", str(repo))[0], 0)
        env = {**self.env, "FORGE_LEDGER_PLANE_WORKSPACE": "standard"}
        for profile in (self.tmp / "absent.yml", self._profiles([])):
            with patch("ledger.hubcli.make_pm", return_value=(None, self.plane.base_url)) as make_pm:
                self.assertEqual(self._cli("sync", env={**env, "FORGE_LEDGER_PROFILES_FILE": str(profile)})[0], 0)
            self.assertCountEqual([call.args[2] for call in make_pm.call_args_list], ["forge", "other"])

    def test_unrelated_broken_remote_does_not_block_registration(self) -> None:
        self.assertEqual(self._cli("sync", "--repo", str(self.repo))[0], 0)
        subprocess.run(["git", "remote", "remove", "origin"], cwd=self.repo, check=True)
        good = self._git_repo("healthy", "git@host:o/healthy.git")
        self.assertEqual(self._cli("sync", "--repo", str(good))[0], 0)
        rc, out, _ = self._cli("sync", cwd=good)
        self.assertEqual(rc, 2)
        self.assertIn("o/healthy gitea: ok", out)
        self.assertIn(f"{self.repo} -: failed", out)

    def test_registered_sibling_with_broken_remote_only_fails_its_own_path(self) -> None:
        sibling = self._git_repo("sibling", "git@host:o/n.git")
        for repo in (self.repo, sibling):
            self.assertEqual(self._cli("sync", "--repo", str(repo))[0], 0)
        subprocess.run(["git", "remote", "remove", "origin"], cwd=sibling, check=True)
        rc, out, _ = self._cli("sync", cwd=self.repo)
        self.assertEqual(rc, 2)
        self.assertIn("o/n gitea: ok", out)
        self.assertIn(f"{sibling} -: failed", out)

    def test_full_sync_reports_invalid_standard_connection(self) -> None:
        self.assertEqual(self._cli("sync", "--repo", str(self.repo))[0], 0)
        for profile in (self.tmp / "absent.yml", self._profiles([])):
            for key in ("FORGE_LEDGER_GITEA_URL", "FORGE_LEDGER_PLANE_URL"):
                with self.subTest(profile=profile.name, key=key):
                    env = {**self.env, "FORGE_LEDGER_PROFILES_FILE": str(profile), key: "no-scheme"}
                    self.assertEqual(self._cli("sync", env=env), (1, "", f"설정 오류: {key}\n"))

    def test_invalid_named_connection_does_not_stop_other_registered_paths(self) -> None:
        bad = self._git_repo("bad-connection", "git@host:o/bad.git")
        good = self._git_repo("good-connection", "git@host:o/good.git")
        for repo in (bad, good):
            self.assertEqual(self._cli("sync", "--repo", str(repo))[0], 0)
        profile = self._profiles([(bad, "memory")])
        profile.write_text(
            profile.read_text(encoding="utf-8").replace(
                "      kind: gitea", "      kind: gitea\n      url: invalid\n      token_env: FORGE_LEDGER_GITEA_TOKEN"
            ),
            encoding="utf-8",
        )
        env = {**self.env, "FORGE_LEDGER_PROFILES_FILE": str(profile)}
        self.assertEqual(self._cli("sync", "--repo", str(bad), env=env)[0], 1)
        rc, out, _ = self._cli("sync", env=env)
        self.assertEqual(rc, 2)
        self.assertIn("o/good gitea: ok", out)
        self.assertIn(f"{bad} -: failed", out)

    def test_unmatched_profile_path_restores_stored_roles(self) -> None:
        from ledger.hubstore import HubStore

        repo = self._git_repo("stored", "git@host:o/stored.git")
        store = HubStore(self.state_dir)
        store.upsert_repo("o", "stored", str(repo), "", forge="gitlab", tracker="linear")
        env = {**self.env, **home_env(self.tmp)}
        for path in (self.tmp / "absent.yml", self._profiles([])):
            with self.subTest(path=path):
                rc, _, err = self._cli(
                    "sync", "--repo", str(repo), env={**env, "FORGE_LEDGER_PROFILES_FILE": str(path)}
                )
                self.assertEqual((rc, err.strip()), (1, "지원하지 않는 저장소 역할"))

    def test_restored_forge_must_match_settings(self) -> None:
        from ledger.hubstore import HubStore, save_registry

        repo = self._git_repo("stored-forge", "git@host:o/stored-forge.git")
        store = HubStore(self.state_dir)
        store.upsert_repo("o", "stored-forge", str(repo), "", forge="gitlab", tracker="plane")
        save_registry(self.state_dir, [str(repo)])
        before_rows, before_registry = store.repos(), load_registry(self.state_dir)
        env = {**self.env, **home_env(self.tmp), "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "absent.yml")}
        with patch("ledger.hubcli.make_forge") as forge, patch("ledger.hubcli.make_pm") as pm:
            mismatch_rc, _, mismatch_err = self._cli("sync", "--repo", str(repo), env=env)
        adapters_created = forge.mock_calls + pm.mock_calls
        self.assertEqual((mismatch_rc, mismatch_err.strip()), (1, "지원하지 않는 저장소 역할"))
        self.assertEqual(
            (store.repos(), load_registry(self.state_dir), adapters_created), (before_rows, before_registry, [])
        )
        store.upsert_repo("o", "n", str(self.repo), "forge")
        save_registry(self.state_dir, [str(repo), str(self.repo)])
        rc, out, _ = self._cli("sync", env=env)
        self.assertEqual(rc, 2)
        self.assertIn(f"{repo} -: failed", out)
        self.assertIn("o/n gitea: ok", out)
        self.assertEqual(store.find_repo_by_path(str(repo)), before_rows[0])
        self.assertEqual(load_registry(self.state_dir), [str(repo), str(self.repo)])

    def test_default_gitlab_sync_round_trip(self) -> None:
        from tests.gitlab_fake import FakeGitLab

        fake = FakeGitLab()
        self.addCleanup(fake.close)
        repo = self._git_repo("gitlab", "git@host:o/n.git")
        save_config(
            LedgerConfig(
                method_version=1, workspace="forge", forge="gitlab", projects=[PlaneProject("HUB", "허브", True)]
            ),
            repo / ".ledger" / "ledger.yml",
        )
        base = "/api/v4/projects/o%2Fn"
        fake.respond(base, 200, {"path_with_namespace": "o/n", "default_branch": "main", "web_url": ""})
        for suffix in (
            "issues?state=opened&scope=all&page=1&per_page=50",
            "merge_requests?state=opened&scope=all&page=1&per_page=50",
            "pipelines?order_by=id&sort=desc&page=1&per_page=50",
        ):
            fake.respond(base + "/" + suffix, 200, [])
        env = {
            **self.env,
            **home_env(self.tmp),
            "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "absent.yml"),
            "FORGE_LEDGER_GITLAB_URL": fake.base_url,
            "FORGE_LEDGER_GITLAB_TOKEN": fake.token,
        }
        rc, _, err = self._cli("sync", "--repo", str(repo), env=env)
        self.assertEqual(rc, 0, err)
        row = self._status()["o/n"]
        self.assertEqual((rc, row["sources"]["gitlab"]["state"], row["sources"]["plane"]["state"]), (0, "ok", "ok"))
        self.assertEqual((fake.auth_matches, fake.user_requests, self.gitea.requests), (True, 0, []))

    def test_named_gitlab_sync_isolates_credentials(self) -> None:
        from ledger.hubstore import HubStore, save_registry
        from tests.gitlab_fake import FakeGitLab

        for shared in (False, True):
            with self.subTest(shared=shared):
                first, other, decoy = FakeGitLab(), FakeGitLab(), FakeGitLab()
                for server in (first, other, decoy):
                    self.addCleanup(server.close)
                second = first if shared else other
                repos = [self._git_repo(f"isolation-{shared}-{i}", f"git@host:group/repo{i}.git") for i in range(3)]
                projects = [f"group/repo{i}" for i in range(3)]
                tokens = [secrets.token_hex() for _ in repos]
                first.expected_tokens[projects[0]] = tokens[0]
                second.expected_tokens[projects[1]] = tokens[1]
                profile = self.tmp / f"isolation-{shared}.yml"
                text = "profiles:\n"
                for index, server in enumerate((first, second, decoy)):
                    text += (
                        f"  p{index}:\n    storage: repo-ledger\n    worklog: off\n"
                        f"    tracker:\n      kind: plane\n    forge:\n      kind: gitlab\n"
                        f"      url: {server.base_url}\n      token_env: TOKEN_{index}\n"
                    )
                text += "rules:\n"
                for index, repo in enumerate(repos):
                    save_config(
                        LedgerConfig(method_version=1, workspace="", forge="gitlab", projects=[]),
                        repo / ".ledger" / "ledger.yml",
                    )
                    text += f"  - path: {repo}\n    profile: p{index}\n"
                profile.write_text(text, encoding="utf-8")
                for index, server in enumerate((first, second)):
                    base = f"/api/v4/projects/group%2Frepo{index}"
                    stamp = "2026-01-02T03:04:05Z"
                    server.respond(base, 200, {"path_with_namespace": projects[index], "default_branch": f"b{index}"})
                    server.respond(
                        base + "/issues?state=opened&scope=all&page=1&per_page=50",
                        200,
                        [{"iid": index + 1, "title": f"issue{index}", "created_at": stamp}],
                    )
                    server.respond(
                        base + "/merge_requests?state=opened&scope=all&page=1&per_page=50",
                        200,
                        [{"iid": index + 1, "title": f"pull{index}", "created_at": stamp}],
                    )
                    server.respond(
                        base + "/pipelines?order_by=id&sort=desc&page=1&per_page=50",
                        200,
                        [
                            {
                                "id": index + 1,
                                "status": "success",
                                "source": "web",
                                "sha": "abc",
                                "ref": "refs/merge-requests/1/head",
                                "created_at": stamp,
                            }
                        ],
                    )
                state_dir = self.tmp / f"state-{shared}"
                save_registry(state_dir, [str(repo) for repo in repos])
                env = {
                    **self.env,
                    **home_env(self.tmp),
                    "FORGE_LEDGER_PROFILES_FILE": str(profile),
                    "FORGE_LEDGER_STATE_DIR": str(state_dir),
                    "TOKEN_0": tokens[0],
                    "TOKEN_1": tokens[1],
                    "FORGE_LEDGER_GITLAB_URL": decoy.base_url,
                    "FORGE_LEDGER_GITLAB_TOKEN": decoy.token,
                }
                rc, out, err = self._cli("sync", env=env)
                self.assertGreater(second.accepted_by_project.get(projects[1], 0), 0)
                self.assertEqual(rc, 0, err)
                self.assertIn("group/repo2 gitlab: skipped (no_token)", out)
                self.assertEqual((first.foreign_requests, second.foreign_requests, decoy.paths), (0, 0, []))
                self.assertGreater(
                    min(first.accepted_by_project[projects[0]], second.accepted_by_project[projects[1]]), 0
                )
                store = HubStore(state_dir)
                registered = {row.name: row for row in store.repos()}
                for index in range(2):
                    row = registered[f"repo{index}"]
                    for kind, key, field, value in (
                        ("repo", projects[index], "default_branch", f"b{index}"),
                        ("issue", str(index + 1), "title", f"issue{index}"),
                        ("pull", str(index + 1), "title", f"pull{index}"),
                        ("ci_run", str(index + 1), "run_id", index + 1),
                    ):
                        [entity] = store.entities(row.id, kind)
                        self.assertEqual((entity.ext_key, entity.attrs[field]), (key, value))

    def test_gitlab_partial_preserves_failed_kind(self) -> None:
        from ledger.hubstore import HubStore
        from ledger.hubsync import sync_repo
        from tests.gitlab_fake import FakeGitLab

        kinds = ("repo", "issue", "pull", "ci_run")
        for failure in (*kinds, "all", "auxiliary", "empty_project"):
            with self.subTest(failure=failure):
                fake = FakeGitLab()
                self.addCleanup(fake.close)
                repo = self._git_repo("partial-" + failure, "git@host:group/repo.git")
                save_config(
                    LedgerConfig(method_version=1, workspace="", forge="gitlab", projects=[]),
                    repo / ".ledger" / "ledger.yml",
                )
                state = self.tmp / ("partial-state-" + failure)
                env = {
                    **self.env,
                    **home_env(self.tmp),
                    "FORGE_LEDGER_STATE_DIR": str(state),
                    "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "absent.yml"),
                    "FORGE_LEDGER_GITLAB_URL": fake.base_url,
                    "FORGE_LEDGER_GITLAB_TOKEN": fake.token,
                }
                base = "/api/v4/projects/group%2Frepo"
                paths = {
                    "repo": base,
                    "issue": base + "/issues?state=opened&scope=all&page=1&per_page=50",
                    "pull": base + "/merge_requests?state=opened&scope=all&page=1&per_page=50",
                    "ci_run": base + "/pipelines?order_by=id&sort=desc&page=1&per_page=50",
                }
                stamp = "2026-01-02T03:04:05Z"

                def queue(version: int, failed: str) -> None:
                    branch = failed == "auxiliary" and version == 2
                    data = {
                        "repo": {
                            "path_with_namespace": "group/repo",
                            "default_branch": f"branch-{version}",
                            "web_url": fake.base_url,
                        },
                        "issue": [{"iid": version, "title": f"issue-{version}", "created_at": stamp}],
                        "pull": [{"iid": version, "title": f"pull-{version}", "created_at": stamp}],
                        "ci_run": [
                            {
                                "id": version,
                                "status": "success",
                                "source": "web",
                                "sha": "abc",
                                "ref": "topic" if branch else "refs/merge-requests/1/head",
                                "created_at": stamp,
                            }
                        ],
                    }
                    if failed == "empty_project":
                        data["repo"] = {}
                    for kind in kinds:
                        bad = failed in (kind, "all") or (failed == "auxiliary" and kind == "pull")
                        fake.respond(paths[kind], 403 if bad else 200, {} if bad else data[kind])
                    if failed == "all":  # 커밋 목록도 실패해야 모든 종류가 실패한 것이다
                        fake.respond(base + "/repository/commits?per_page=50&page=1", 403, {})
                    if branch:
                        fake.respond(base + "/pipelines?scope=tags&order_by=id&sort=desc&page=1&per_page=100", 200, [])
                        fake.respond(paths["pull"], 403, {})

                def rows() -> dict[str, dict[str, object]]:
                    store = HubStore(state)
                    [registered] = store.repos()
                    return {
                        kind: {row.ext_key: row.attrs for row in store.entities(registered.id, kind)} for kind in kinds
                    }

                queue(1, "")
                rc, _, err = self._cli("sync", "--repo", str(repo), env=env)
                self.assertEqual(rc, 0, err)
                before = rows()
                queue(2, failure)
                before_calls = len(fake.paths)
                outcomes = []

                def capture(*args, **kwargs):
                    result = sync_repo(*args, **kwargs)
                    outcomes.extend(result)
                    return result

                with patch("ledger.hubsync.sync_repo", side_effect=capture):
                    partial_rc, _, err = self._cli("sync", "--repo", str(repo), env=env)
                [event] = [json.loads(line) for line in err.splitlines()]
                self.assertEqual((event["result"], partial_rc), ("failed", 2) if failure == "all" else ("partial", 0))
                error_kind = "error" if failure == "empty_project" else "auth"
                [outcome] = outcomes
                self.assertEqual(
                    (outcome.result, outcome.error_kind, outcome.api_calls),
                    (event["result"], error_kind, event["api_calls"]),
                )
                self.assertEqual(
                    (outcome.api_calls, len(fake.paths) - before_calls),
                    (7, 7) if failure == "auxiliary" else (5, 5),  # 마지막 1회는 기본 브랜치 커밋 목록
                )
                [registered] = HubStore(state).repos()
                if failure == "empty_project":
                    self.assertEqual((registered.default_branch, registered.html_url), ("branch-1", fake.base_url))
                run = HubStore(state).last_run(registered.id, "forge")
                assert run is not None
                self.assertEqual((run.error_kind, run.api_calls), (error_kind, event["api_calls"]))
                after = rows()

                def expected(version: int) -> dict[str, dict[str, object]]:
                    return {
                        "repo": {
                            "group/repo": {
                                "full_name": "group/repo",
                                "default_branch": f"branch-{version}",
                                "html_url": fake.base_url,
                            }
                        },
                        "issue": {
                            str(version): {
                                "number": version,
                                "title": f"issue-{version}",
                                "labels": [],
                                "created_at": stamp,
                            }
                        },
                        "pull": {
                            str(version): {
                                "number": version,
                                "title": f"pull-{version}",
                                "draft": False,
                                "created_at": stamp,
                            }
                        },
                        "ci_run": {
                            str(version): {
                                "run_id": version,
                                "run_number": version,
                                "event": "web",
                                "status": "completed",
                                "conclusion": "success",
                                "workflow": "",
                                "ref": "refs/merge-requests/1/head",
                                "head_sha": "abc",
                                "pull_numbers": [1],
                                "started_at": stamp,
                            }
                        },
                    }

                old, new = expected(1), expected(2)
                self.assertEqual(before, old)
                preserved = (
                    set(kinds) if failure == "all" else ({"pull", "ci_run"} if failure == "auxiliary" else {failure})
                )
                expected_rows_by_kind = {kind: old[kind] if kind in preserved else new[kind] for kind in kinds}
                if failure == "empty_project":
                    expected_rows_by_kind["repo"] = old["repo"]
                self.assertEqual(after, expected_rows_by_kind)

    def test_gitlab_memory_and_factory_errors(self) -> None:
        from ledger.errors import ServiceError
        from ledger.hubstore import HubStore, save_registry
        from ledger.hubsync import sync_paths
        from tests.gitlab_fake import FakeGitLab
        from datetime import datetime, timezone

        gitlab = FakeGitLab()
        self.addCleanup(gitlab.close)
        bad = self._git_repo("factory-bad", "git@host:o/bad.git")
        good = self._git_repo("factory-good", "git@host:o/good.git")

        def gitlab_profiles(entries, *, rule=None):
            path = self._profiles(entries, rule=rule)
            text = path.read_text(encoding="utf-8").replace("kind: gitea", "kind: gitlab")
            path.write_text(text.replace("forge: gitea", "forge: gitlab"), encoding="utf-8")
            return path

        profile = gitlab_profiles([(bad, "memory"), (good, "memory")])
        env = {
            **self.env,
            **home_env(self.tmp),
            "FORGE_LEDGER_PROFILES_FILE": str(profile),
            "FORGE_LEDGER_GITLAB_URL": gitlab.base_url,
            "FORGE_LEDGER_GITLAB_TOKEN": gitlab.token,
        }
        base = "/api/v4/projects/o%2Fgood"
        for _ in range(3):
            stamp = "2026-01-02T03:04:05Z"
            gitlab.respond(base, 200, {"path_with_namespace": "o/good", "default_branch": "policy-branch"})
            gitlab.respond(
                base + "/issues?state=opened&scope=all&page=1&per_page=50",
                200,
                [{"iid": 4, "title": "policy-issue", "created_at": stamp}],
            )
            gitlab.respond(
                base + "/merge_requests?state=opened&scope=all&page=1&per_page=50",
                200,
                [{"iid": 5, "title": "policy-pull", "created_at": stamp}],
            )
            gitlab.respond(
                base + "/pipelines?order_by=id&sort=desc&page=1&per_page=50",
                200,
                [
                    {
                        "id": 6,
                        "status": "success",
                        "source": "web",
                        "sha": "abc",
                        "ref": "refs/merge-requests/5/head",
                        "created_at": stamp,
                    }
                ],
            )
        original = factory.make_forge

        def select(settings, supplied):
            if settings.repo.root == bad:
                raise ServiceError("test error")
            return original(settings, supplied)

        save_registry(self.state_dir, [str(bad), str(good)])
        with patch("ledger.hubcli.make_forge", side_effect=select):
            explicit_rc, _, _ = self._cli("sync", "--repo", str(bad), env=env)
            all_rc, out, _ = self._cli("sync", env=env)
        self.assertEqual((explicit_rc, all_rc), (1, 2))
        self.assertIn("o/good gitlab: ok", out)
        self.assertIn(f"{bad} -: failed", out)
        self.assertFalse((good / ".ledger").exists())
        policy_store = HubStore(self.state_dir)
        registered = {row.name: row for row in policy_store.repos()}
        self.assertEqual(set(registered), {"bad", "good"})
        for kind, key, field, value in (
            ("repo", "o/good", "default_branch", "policy-branch"),
            ("issue", "4", "title", "policy-issue"),
            ("pull", "5", "title", "policy-pull"),
            ("ci_run", "6", "run_id", 6),
        ):
            self.assertEqual(policy_store.entities(registered["bad"].id, kind), [])
            [entity] = policy_store.entities(registered["good"].id, kind)
            self.assertEqual((entity.ext_key, entity.attrs[field]), (key, value))

        rule = self._git_repo("rule-only", "git@host:o/rule.git")
        gitlab_profiles([], rule=rule)
        before = self._snapshot((rule, self.state_dir))
        self.gitea.requests.clear()
        self.plane.requests.clear()
        gitlab.paths.clear()
        rule_rc, _, _ = self._cli("sync", "--repo", str(rule), env=env)
        self.assertEqual(rule_rc, 1)
        self.assertEqual(
            (self._snapshot((rule, self.state_dir)), self.gitea.requests, self.plane.requests, gitlab.paths),
            (before, [], [], []),
        )
        with patch("ledger.hubcli.make_forge", side_effect=ServiceError("test error")):
            default_rc, _, _ = self._cli("sync", "--repo", str(self.repo), env=env)
        self.assertEqual(default_rc, 1)

        gitlab_profiles([(bad, "memory"), (good, "memory")])
        store = HubStore(self.tmp / "injected-state")

        def now():
            return datetime.now(timezone.utc)

        def adapters(settings):
            if settings.repo.root == bad:
                raise ServiceError("test error")
            return original(settings, env)[0], gitlab.base_url, None, ""

        outcomes = sync_paths(
            store,
            [str(bad), str(good)],
            lambda: (None, ""),
            lambda workspace: (None, ""),
            now,
            lambda event: None,
            env=env,
            adapters_for=adapters,
        )
        self.assertEqual((outcomes[0].result, outcomes[1].result), ("failed", "ok"))
        self.assertEqual(outcomes[1].repo, "o/good")

        def forge_settings(settings):
            if settings.repo.root == bad:
                raise ServiceError("test error")
            return original(settings, env)

        outcomes = sync_paths(
            HubStore(self.tmp / "settings-factory-state"),
            [str(bad), str(good)],
            lambda: (None, ""),
            lambda workspace: (None, ""),
            now,
            lambda event: None,
            env=env,
            make_forge_settings=forge_settings,
            make_pm_settings=lambda settings: (None, ""),
        )
        self.assertEqual((outcomes[0].result, outcomes[1].result), ("failed", "ok"))
        self.assertEqual(outcomes[1].repo, "o/good")

    def test_sync_cache_separates_credentials(self) -> None:
        from dataclasses import replace
        from ledger.hubcli import _sync
        from ledger.hubstore import HubStore
        from ledger.settings import resolve_settings
        from ledger.profiles import Connection
        from datetime import datetime, timezone

        settings = resolve_settings(self.repo, self.env, exact_root=True)
        first = replace(
            settings,
            profile="named",
            forge_conn=Connection("gitea", token_env="FIRST"),
            tracker_conn=Connection("plane", token_env="FIRST"),
        )
        second = replace(
            settings,
            profile="named",
            forge_conn=Connection("gitea", token_env="SECOND"),
            tracker_conn=Connection("plane", token_env="SECOND"),
        )
        env = {**self.env, "FIRST": "first-value", "SECOND": "second-value"}
        made = []
        pm_made = []

        def make_pm(kind, supplied, workspace):
            pm_made.append(factory.connection_env(kind.tracker_conn, supplied)["FORGE_LEDGER_PLANE_TOKEN"])
            return object(), self.plane.base_url

        def make(kind, supplied):
            token = factory.connection_env(kind.forge_conn, supplied)["FORGE_LEDGER_GITEA_TOKEN"]
            made.append(token)
            return object(), self.gitea.base_url

        def run(store, paths, forge, pm, now, log, **kwargs):
            select = kwargs["adapters_for"]
            select(first)
            select(second)
            select(first)
            return []

        with (
            patch("ledger.hubcli.sync_paths", side_effect=run),
            patch("ledger.hubcli.make_forge", side_effect=make),
            patch("ledger.hubcli.make_pm", side_effect=make_pm),
            patch("ledger.hubcli.make_worklog_store", return_value=None),
        ):
            _sync(HubStore(self.state_dir), [], env, lambda: datetime.now(timezone.utc), io.StringIO())
        self.assertEqual(made, ["first-value", "second-value"])
        self.assertEqual(pm_made, ["first-value", "second-value"])

    def test_sync_profiles_use_their_own_servers_and_credentials(self) -> None:
        from datetime import datetime, timezone
        from ledger.hubcli import _sync
        from ledger.hubstore import HubStore

        other = FakePlaneServer()
        self.addCleanup(other.close)
        other.projects = dict(self.plane.projects)
        repos = [self._git_repo(name, f"git@host:o/{name}.git") for name in ("one", "two", "three")]
        credentials = [secrets.token_urlsafe(24) for _ in repos]
        profile = self.tmp / "connections.yml"
        content = "profiles:\n"
        for index, url in enumerate((self.plane.base_url, self.plane.base_url, other.base_url)):
            content += (
                f"  p{index}:\n    storage: agent-memory\n    worklog: off\n"
                f"    tracker:\n      kind: plane\n      url: {url}\n      workspace: forge\n"
                f"      token_env: CRED_{index}\n    forge:\n      kind: gitea\n"
                f"      url: {self.gitea.base_url}\n      token_env: CRED_{index}\n"
                "    instructions:\n      record: [save]\n      search: find\n"
            )
        content += "repos:\n"
        for index, repo in enumerate(repos):
            content += (
                f"  - path: {repo}\n    profile: p{index}\n    tracker: plane\n    forge: gitea\n"
                "    plane:\n      projects:\n        - key: HUB\n          title: 계획\n          default: true\n"
            )
        profile.write_text(content, encoding="utf-8")
        env = {**self.env, "FORGE_LEDGER_PROFILES_FILE": str(profile)}
        env.update({f"CRED_{index}": value for index, value in enumerate(credentials)})
        events = io.StringIO()
        from ledger.hubsync import sync_repo

        observed: dict[str, list[str | None]] = {}

        def observe(store, ref, *args, **kwargs):
            before = len(self.plane.requests)
            result = sync_repo(store, ref, *args, **kwargs)
            observed[ref.name] = [request.headers.get("X-API-Key") for request in self.plane.requests[before:]]
            return result

        with patch("ledger.hubsync.sync_repo", side_effect=observe):
            outcomes = _sync(
                HubStore(self.state_dir), [str(repo) for repo in repos], env, lambda: datetime.now(timezone.utc), events
            )
        self.assertTrue(all(outcome.result == "ok" for outcome in outcomes))
        counts_by_identity = [
            sum(request[2].get("Authorization") == f"token {value}" for request in self.gitea.requests)
            for value in credentials
        ]
        expected_counts = [5, 5, 5]
        self.assertEqual(counts_by_identity, expected_counts)
        for index, name in enumerate(("one", "two")):
            self.assertGreater(len(observed[name]), 0)
            self.assertTrue(all(value == credentials[index] for value in observed[name]))
        counts_by_plane_identity = [
            sum(request.headers.get("X-API-Key") == value for request in self.plane.requests)
            for value in credentials[:2]
        ]
        self.assertTrue(all(count > 0 for count in counts_by_plane_identity))
        crossed_requests = [
            request
            for server, allowed in ((self.plane, credentials[:2]), (other, credentials[2:]))
            for request in server.requests
            if request.headers.get("X-API-Key") not in allowed
        ]
        self.assertEqual(crossed_requests, [])
        for credential in credentials:
            self.assertNotIn(credential, events.getvalue())

    def test_named_tracker_does_not_change_standard_worklog_connection(self) -> None:
        second = FakePlaneServer()
        self.addCleanup(second.close)
        second.projects = {"p1": {"id": "p1", "identifier": "HUB", "name": "허브"}}
        repo = self._git_repo("named-worklog", "git@host:o/named.git")
        profile = self._profiles([(repo, "memory")])
        text = profile.read_text(encoding="utf-8").replace(
            "      workspace: forge\n",
            f"      workspace: forge\n      url: {second.base_url}\n      token_env: NAMED_TOKEN\n",
        )
        profile.write_text(text, encoding="utf-8")
        credential = secrets.token_urlsafe(24)
        env = {
            **self.env,
            "FORGE_LEDGER_PROFILES_FILE": str(profile),
            "FORGE_LEDGER_PLANE_WORKSPACE": "forge",
            "NAMED_TOKEN": credential,
        }
        rc, _, err = self._cli("sync", "--repo", str(repo), env=env)
        self.assertEqual(rc, 0, err)
        self.assertTrue(second.requests)
        self.assertTrue(self.plane.requests)
        self.assertTrue(all(req.headers.get("X-API-Key") == credential for req in second.requests))
        self.assertTrue(all(req.headers.get("X-API-Key") == self.plane_token for req in self.plane.requests))
        self.assertEqual(sum(json.loads(line)["source"] == "worklog" for line in err.splitlines()), 1)

    def test_hub_service_error_redacts_named_connection(self) -> None:
        from ledger.errors import ServiceError

        repo = self._git_repo("redact", "git@host:o/redact.git")
        profile = self._profiles([(repo, "memory")])
        url = self.plane.base_url
        profile.write_text(
            profile.read_text(encoding="utf-8").replace(
                "      workspace: forge\n", f"      workspace: forge\n      url: {url}\n      token_env: NAMED_TOKEN\n"
            ),
            encoding="utf-8",
        )
        credential = secrets.token_urlsafe(24)
        env = {**self.env, "FORGE_LEDGER_PROFILES_FILE": str(profile), "NAMED_TOKEN": credential}
        with patch("ledger.hubcli._run_sync", side_effect=ServiceError(f"{url} {credential}")):
            rc, _, err = self._cli("sync", env=env)
        self.assertEqual(rc, 1)
        self.assertNotIn(url, err)
        self.assertNotIn(credential, err)

    def test_unsupported_error_redacts_named_connection(self) -> None:
        from ledger.errors import UnsupportedError

        repo = self._git_repo("redact-unsupported", "git@host:o/unsupported.git")
        profile = self._profiles([(repo, "memory")])
        url = self.plane.base_url
        profile.write_text(
            profile.read_text(encoding="utf-8").replace(
                "      workspace: forge\n", f"      workspace: forge\n      url: {url}\n      token_env: NAMED_TOKEN\n"
            ),
            encoding="utf-8",
        )
        credential = secrets.token_urlsafe(24)
        env = {**self.env, "FORGE_LEDGER_PROFILES_FILE": str(profile), "NAMED_TOKEN": credential}
        with patch("ledger.hubcli._run_sync", side_effect=UnsupportedError(f"{url} {credential}")):
            rc, _, err = self._cli("sync", env=env)
        self.assertEqual(rc, 5)
        self.assertNotIn(url, err)
        self.assertNotIn(credential, err)

    def test_broken_profile_missing_path_does_not_stop_next_repo(self) -> None:
        from ledger.hubstore import HubStore, save_registry
        from ledger.hubsync import hub_settings

        self.assertEqual(self._cli("sync", "--repo", str(self.repo))[0], 0)
        good = self._git_repo("zz-after-missing", "git@host:o/good.git")
        self._write_ledger(good)
        settings = hub_settings(good, self.env)
        store = HubStore(self.state_dir)
        missing = str(self.repo)
        [row] = store.repos()
        previous = [store.last_source_id(row.id, role) for role in ("forge", "tracker")]
        with closing(sqlite3.connect(store.path)) as conn:
            source_count = conn.execute("SELECT COUNT(*) FROM source").fetchone()[0]
        shutil.rmtree(self.repo)
        save_registry(self.state_dir, [missing, str(good)])
        profile = self.tmp / "broken.yml"
        profile.write_text("profiles: [invalid\n", encoding="utf-8")
        env = {
            **self.env,
            "FORGE_LEDGER_PROFILES_FILE": str(profile),
            "FORGE_LEDGER_GITEA_URL": "http://new-forge.invalid",
            "FORGE_LEDGER_PLANE_URL": "http://new-pm.invalid",
        }
        self.gitea.requests.clear()
        self.plane.requests.clear()
        with (
            patch("ledger.hubcli.load_profiles"),
            patch("ledger.hubsync.hub_settings", return_value=settings),
            patch("ledger.hubcli.make_forge", side_effect=lambda kind, supplied: factory.make_forge("gitea", self.env)),
            patch(
                "ledger.hubcli.make_pm", side_effect=lambda kind, supplied, ws: factory.make_pm("plane", self.env, ws)
            ),
        ):
            rc, out, err = self._cli("sync", env=env)
        self.assertEqual(rc, 0, err)
        self.assertIn("o/good gitea: ok", out)
        self.assertEqual([store.last_source_id(row.id, role) for role in ("forge", "tracker")], previous)
        with closing(sqlite3.connect(store.path)) as conn:
            after = conn.execute("SELECT COUNT(*) FROM source").fetchone()[0]
        self.assertEqual(after, source_count)
        self.assertTrue(self.gitea.requests)
        self.assertTrue(self.plane.requests)
        self.assertTrue(all("/good" in request[1] for request in self.gitea.requests))

    def test_sync_quiet_has_no_stdout(self) -> None:
        code, out, err = self._cli("sync", "--repo", str(self.repo), "--quiet")
        self.assertEqual((code, out), (0, ""))
        self.assertEqual(len(err.splitlines()), 2)

    def test_sync_lock_busy_exit_zero(self) -> None:
        with sync_lock(self.state_dir) as acquired:
            self.assertTrue(acquired)
            code, out, _ = self._cli("sync", "--repo", str(self.repo))
            quiet = self._cli("sync", "--repo", str(self.repo), "--quiet")
        self.assertEqual((code, out), (0, _BUSY_TEXT + "\n"))
        self.assertEqual(quiet[:2], (0, ""))
        self.assertEqual(self.gitea.requests, [])
        self.assertEqual(load_registry(self.state_dir), [])

    def test_sync_failed_exit_two(self) -> None:
        self.gitea.status_queue = [401] * 5
        code, out, err = self._cli("sync", "--repo", str(self.repo))
        self.assertEqual(code, 2, err)
        self.assertIn("o/n gitea: failed (auth)", out)
        event = json.loads(err.splitlines()[0])
        self.assertEqual(event["source"], "gitea")
        self.assertNotIn("error_kind", event)
        self.assertNotIn(self.gitea.base_url, err)
        self.assertNotIn(self.gitea_token, err)
        self.assertEqual(self._status()["o/n"]["sources"]["gitea"]["state"], "failed")

    def _commit_requests(self, since: int) -> int:
        return sum("/commits" in path for _, path, _ in self.gitea.requests[since:])

    def test_sync_full_commits_rereads_history_and_trace_needs_no_server(self) -> None:
        sha = "ab" * 20
        self.gitea.commits = [
            {
                "sha": f"{n:040x}" if n != 60 else sha,
                "html_url": "",
                "commit": {
                    "message": "feat: 커밋" + ("\n\nWork: HUB-7" if n == 60 else ""),
                    "author": {"name": "작성자", "date": "2026-11-20T09:00:00+09:00"},
                },
                "parents": [],
            }
            for n in range(60, 0, -1)
        ]
        self.assertEqual(self._cli("sync", "--repo", str(self.repo))[0], 0)
        before = len(self.gitea.requests)
        self.assertEqual(self._cli("sync", "--repo", str(self.repo))[0], 0)
        self.assertEqual(self._commit_requests(before), 1)  # 평시는 직전 커밋을 만나 첫 쪽에서 멈춘다
        before = len(self.gitea.requests)
        self.assertEqual(self._cli("sync", "--repo", str(self.repo), "--full-commits")[0], 0)
        self.assertEqual(self._commit_requests(before), 2)  # 처음부터 끝까지 다시 읽는다(50건 쪽 2개)
        before = len(self.gitea.requests)
        code, out, err = self._cli("trace", "HUB-7", "--repo", str(self.repo))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("작업 HUB-7", out)
        self.assertIn(f"{sha[:7]} feat: 커밋", out)
        self.assertEqual(len(self.gitea.requests), before)  # trace는 서버를 부르지 않는다
        code, out, err = self._cli("trace", "HUB-99", "--repo", str(self.repo))
        self.assertEqual((code, out), (1, ""))
        self.assertIn("연결된 항목 없음", err)
        self.assertEqual(len(self.gitea.requests), before)

    def test_sync_unresolvable_remote_exit_one(self) -> None:
        broken = self._git_repo("broken", "https://host/only")
        for args, cwd in ((("sync", "--repo", str(broken)), None), (("sync",), broken)):
            code, out, err = self._cli(*args, cwd=cwd)
            self.assertEqual((code, out), (1, ""), args)
            self.assertIn("원격 주소", err)
        self.assertEqual(load_registry(self.state_dir), [])
        self.assertEqual(self._status(), {})

    def test_sync_without_repo_registers_cwd_and_syncs_all(self) -> None:
        self.assertEqual(self._cli("sync", "--repo", str(self.repo))[0], 0)
        other = self._git_repo("other", "git@host:o/other.git")
        (other / "sub").mkdir()
        code, out, err = self._cli("sync", cwd=other / "sub")
        self.assertEqual(code, 0, err)
        self.assertEqual(load_registry(self.state_dir), sorted([str(self.repo), str(other)]))
        self.assertIn("o/n gitea: ok", out)
        self.assertIn("o/other gitea: ok", out)

    def test_sync_with_repo_syncs_only_that_repo(self) -> None:
        other = self._git_repo("other", "git@host:o/other.git")
        self.assertEqual(self._cli("sync", "--repo", str(other))[0], 0)
        code, out, _ = self._cli("sync", "--repo", str(self.repo))
        self.assertEqual(code, 0)
        self.assertNotIn("o/other", out)

    def test_sync_uses_ledger_folder_inside_larger_repo(self) -> None:
        mono = self._git_repo("mono", "git@host:o/n.git")
        nested = mono / "tool"
        (nested / "src").mkdir(parents=True)
        self._write_ledger(nested)
        for args, cwd in ((("sync", "--repo", str(nested / "src")), None), (("sync",), nested / "src")):
            code, out, err = self._cli(*args, cwd=cwd)
            self.assertEqual(code, 0, err)
            self.assertIn("o/n plane: ok", out)
            self.assertEqual(load_registry(self.state_dir), [str(nested)])

    def test_sync_registers_ledger_subfolder_from_cwd_on_first_run(self) -> None:
        mono = self._git_repo("mono", "git@host:o/n.git")
        nested = mono / "tool"
        (nested / "src").mkdir(parents=True)
        self._write_ledger(nested)
        code, _, err = self._cli("sync", cwd=nested / "src")
        self.assertEqual(code, 0, err)
        self.assertEqual(load_registry(self.state_dir), [str(nested)])

    def test_registration_keeps_workspace_of_other_path(self) -> None:
        mono = self._git_repo("mono", "git@host:o/n.git")
        nested = mono / "tool"
        self._write_ledger(nested)
        self.assertEqual(self._cli("sync", "--repo", str(nested))[0], 0)
        # 등록한 뒤 대조 전에 실패해도 등록 단계가 Plane 설정을 지우지 않는다.
        env = {**self.env, "FORGE_LEDGER_GITEA_URL": "no-scheme"}
        self.assertEqual(self._cli("sync", "--repo", str(mono), env=env)[0], 1)
        self.assertEqual(list(self._status()["o/n"]["sources"]), ["gitea", "plane"])

    def test_registration_ignores_case_on_nt(self) -> None:
        from ledger.hubstore import save_registry

        self.assertEqual(self._cli("sync", "--repo", str(self.repo))[0], 0)
        other = str(self.repo).swapcase()
        save_registry(self.state_dir, [other])
        with nt_rules(), patch("ledger.locations.run_cygpath", side_effect=lambda value: value):
            code, _, err = self._cli("sync", "--repo", str(self.repo))
        self.assertEqual(code, 0, err)
        self.assertEqual(load_registry(self.state_dir), [other])

    def test_unresolved_target_is_not_synced_twice_on_nt(self) -> None:
        from ledger.hubstore import save_registry

        save_registry(self.state_dir, [str(self.repo).swapcase()])
        with nt_rules(), patch("ledger.hubcli.hub_repo_ref", side_effect=MissingForgeUrl("x")):
            with patch("ledger.hubcli._sync", return_value=[]) as sync:
                self._cli("sync", cwd=self.repo)
        self.assertEqual(sync.call_args.args[1], [])

    def test_sync_outside_git_syncs_registered_only(self) -> None:
        code, out, _ = self._cli("sync")
        self.assertEqual((code, out), (0, _EMPTY_TEXT + "\n"))
        self.assertEqual(self._cli("sync", "--repo", str(self.repo))[0], 0)
        code, out, _ = self._cli("sync")
        self.assertEqual(code, 0)
        self.assertIn("o/n gitea: ok", out)
        self.assertEqual(load_registry(self.state_dir), [str(self.repo)])

    def test_skipped_stderr_matches_stage_one_for_default_and_unmatched(self) -> None:
        from datetime import datetime, timezone

        profiles = self._profiles([])
        env = {k: v for k, v in self.env.items() if not k.endswith("_TOKEN")}
        for profile in (self.tmp / "absent.yml", profiles):
            with self.subTest(profile=profile):
                env["FORGE_LEDGER_PROFILES_FILE"] = str(profile)
                env["FORGE_LEDGER_STATE_DIR"] = str(self.tmp / (profile.stem + "-state"))
                with patch("ledger.hubcli.datetime") as clock, patch("ledger.hubsync.time") as timer:
                    clock.now.return_value = datetime(2026, 11, 25, tzinfo=timezone.utc)
                    timer.monotonic.return_value = 0.0
                    rc, _, err = self._cli("sync", "--repo", str(self.repo), env=env)
                expected = [
                    {
                        "ts": "2026-11-25T00:00:00Z",
                        "level": "warning",
                        "component": "sync",
                        "source": source,
                        "action": "sync",
                        "result": "skipped",
                        "duration_ms": 0,
                        "correlation_id": f"run-{number}",
                        "api_calls": 0,
                    }
                    for number, source in enumerate(("gitea", "plane"), 1)
                ]
                self.assertEqual((rc, err), (0, "".join(json.dumps(event) + "\n" for event in expected)))

    def test_sync_skips_source_without_token(self) -> None:
        env = {key: value for key, value in self.env.items() if key != "FORGE_LEDGER_GITEA_TOKEN"}
        code, out, err = self._cli("sync", "--repo", str(self.repo), env=env)
        self.assertEqual(code, 0, err)
        self.assertIn("o/n gitea: skipped (no_token)", out)
        self.assertNotIn("error_kind", json.loads(err.splitlines()[0]))
        self.assertEqual(self.gitea.requests, [])

    def test_sync_bad_url_exit_one(self) -> None:
        env = {**self.env, "FORGE_LEDGER_GITEA_URL": "no-scheme"}
        code, _, err = self._cli("sync", "--repo", str(self.repo), env=env)
        self.assertEqual(code, 1)
        self.assertIn("설정 오류: FORGE_LEDGER_GITEA_URL", err)
        self.assertNotIn(self.gitea_token, err)

    def test_clients_use_shared_limiters(self) -> None:
        made: list[tuple[str, str, int]] = []
        limiters: dict[str, _CountingLimiter] = {}

        def spy(base_url: str, token: str, env: Mapping[str, str], per_minute: int = 50) -> RateLimiter:
            self.assertIs(env, self.env)
            made.append((base_url, token, per_minute))
            return limiters.setdefault(base_url, _CountingLimiter())

        self.assertIs(factory.make_shared_limiter, make_shared_limiter)
        with patch.object(factory, "make_shared_limiter", spy):
            self.assertEqual(self._cli("sync", "--repo", str(self.repo))[0], 0)
        self.assertEqual(
            sorted(made),
            sorted([(self.gitea.base_url, self.gitea_token, 120), (self.plane.base_url, self.plane_token, 50)]),
        )
        self.assertEqual(limiters[self.gitea.base_url].acquired, len(self.gitea.requests))
        self.assertEqual(limiters[self.plane.base_url].acquired, len(self.plane.requests))

    def test_hub_commands_do_not_require_plane_env(self) -> None:
        env = {"FORGE_LEDGER_STATE_DIR": str(self.state_dir)}
        code, out, err = self._cli("status", env=env)
        self.assertEqual((code, out, err), (0, _EMPTY_TEXT + "\n", ""))
        code, out, _ = self._cli("sync", "--repo", str(self.repo), env=env)
        self.assertEqual(code, 0)
        self.assertIn("o/n plane: skipped (no_token)", out)

    def test_script_entry_runs_status(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(_SCRIPT), "status"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=child_env({"FORGE_LEDGER_STATE_DIR": str(self.state_dir)}),
            check=False,
        )
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, _EMPTY_TEXT + "\n", ""))


if __name__ == "__main__":
    unittest.main()
