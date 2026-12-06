import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from ledger.errors import UnsupportedError
from ledger.settings import _config_exists, guard_command, resolve_settings
from tests.platform_support import home_env, nt_rules


class RepoSettingsTests(unittest.TestCase):
    def test_forge_explicit_tracks_config_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {**home_env(Path(tmp)), "FORGE_LEDGER_PROFILES_FILE": str(root / "absent.yml")}
            self.assertFalse(resolve_settings(root, env).forge_explicit)
            config = root / ".ledger" / "ledger.yml"
            config.parent.mkdir()
            config.write_text("method_version: 1\nplane:\n  workspace: ws\n", encoding="utf-8")
            self.assertFalse(resolve_settings(root, env).forge_explicit)
            config.write_text("method_version: 1\nforge: gitea\nplane:\n  workspace: ws\n", encoding="utf-8")
            self.assertTrue(resolve_settings(root, env).forge_explicit)

    def test_hub_guard_checks_future_connections_only_for_hub(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = resolve_settings(Path(tmp), home_env(Path(tmp)))
            gitlab = replace(settings, forge="gitlab", forge_conn=replace(settings.forge_conn, kind="gitlab"))
            guard_command(gitlab, "decide", "")
            guard_command(gitlab, "hub", "sync")
            guard_command(gitlab, "init", "")
            linear = replace(gitlab, tracker="linear")
            with self.assertRaisesRegex(UnsupportedError, "Linear.*ledger init"):
                guard_command(linear, "init", "")
            with self.assertRaisesRegex(UnsupportedError, "Linear.*ledger hub sync"):
                guard_command(linear, "hub", "sync")

    def test_storage_authority_and_future_kinds(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {**home_env(Path(tmp)), "FORGE_LEDGER_PLANE_WORKSPACE": "standard"}
            default = root / "default"
            default.mkdir()
            s = resolve_settings(default, env)
            self.assertEqual((s.profile, s.storage, s.worklog), ("default", "repo-ledger", "plane"))
            memory_repo = root / "memory"
            memory_repo.mkdir()
            future_repo = root / "future"
            future_repo.mkdir()
            file_repo = root / "file"
            file_repo.mkdir()
            manual_repo = root / "manual"
            manual_repo.mkdir()
            rules_repo = root / "rules"
            rules_repo.mkdir()
            path = root / "profiles.yml"
            env["FORGE_LEDGER_PROFILES_FILE"] = str(path)
            path.write_text(
                f"""profiles:
  mem:
    storage: agent-memory
    worklog: agent-memory
    tracker:
      kind: plane
    forge:
      kind: gitea
    instructions:
      record: ["record {{repo}}"]
      search: "find {{repo}}"
  future:
    storage: agent-memory
    worklog: off
    tracker:
      kind: linear
      workspace: future
    forge:
      kind: gitlab
    instructions:
      record: ["record {{repo}}"]
      search: "find {{repo}}"
  file:
    storage: repo-ledger
    worklog: plane
    tracker:
      kind: plane
      workspace: profile
    forge:
      kind: gitea
    instructions:
      record: ["record {{repo}}"]
      search: "find {{repo}}"
rules:
  - path: {rules_repo}
    profile: mem
  - path: {future_repo}
    profile: future
repos:
  - path: {memory_repo}
    profile: mem
    tracker: plane
    forge: gitea
    plane:
      projects:
        - key: APP
          title: App
  - path: {manual_repo}
    profile: mem
    tracker: plane
    forge: gitea
    plane:
      projects:
        - key: APP
          title: App
  - path: {file_repo}
    profile: file
""",
                encoding="utf-8",
            )
            (file_repo / ".ledger").mkdir()
            (file_repo / ".ledger" / "ledger.yml").write_text(
                "method_version: 1\nplane:\n  workspace: ledger\n  projects:\n    - key: APP\n      title: App\n",
                encoding="utf-8",
            )
            memory = resolve_settings(memory_repo, env)
            self.assertTrue(memory.forge_explicit)
            self.assertEqual(tuple(p.key for p in memory.projects), ("APP",))
            self.assertEqual(memory.search_line, "find memory")
            rule_only = resolve_settings(rules_repo, env)
            self.assertFalse(rule_only.forge_explicit)
            self.assertFalse(rule_only.has_repo_entry)
            self.assertEqual(rule_only.projects, ())
            future = resolve_settings(future_repo, env)
            self.assertEqual((future.tracker, future.forge), ("linear", "gitlab"))
            self.assertEqual((future.storage, future.worklog), ("agent-memory", "off"))
            file_settings = resolve_settings(file_repo, env)
            self.assertFalse(file_settings.forge_explicit)
            self.assertEqual((file_settings.tracker_conn.workspace, file_settings.hub_workspace), ("profile", "ledger"))
            self.assertIsNone(file_settings.search_line)
            (file_repo / ".ledger" / "ledger.yml").unlink()
            self.assertTrue(resolve_settings(file_repo, env).forge_explicit)
            manual = resolve_settings(manual_repo, env)
            self.assertEqual((manual.hub_workspace, manual.search_line), ("standard", "find manual"))

    def test_file_storage_with_memory_worklog_has_search_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile = root / "profiles.yml"
            profile.write_text(
                f"""profiles:
  named:
    storage: repo-ledger
    worklog: agent-memory
    tracker:
      kind: plane
    forge:
      kind: gitea
    instructions:
      record: ["record"]
      search: "find {{repo}}"
rules:
  - path: {root}
    profile: named
""",
                encoding="utf-8",
            )
            settings = resolve_settings(root, {**home_env(Path(tmp)), "FORGE_LEDGER_PROFILES_FILE": str(profile)})
            self.assertEqual(settings.search_line, f"find {root.name}")

    def test_search_kind_is_rendered_once_for_settings_and_memory_store(self):
        from ledger.records import AgentMemoryStore

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile = root / "profiles.yml"
            profile.write_text(
                f"""profiles:
  mem:
    storage: agent-memory
    worklog: off
    tracker:
      kind: plane
    forge:
      kind: gitea
    instructions:
      record: ["기록"]
      search: "{{kind}} 찾기 {{repo}}"
rules:
  - path: {root}
    profile: mem
""",
                encoding="utf-8",
            )
            env = {**home_env(Path(tmp)), "FORGE_LEDGER_PROFILES_FILE": str(profile)}
            for name in ("sample", "{kind}"):
                with self.subTest(name=name):
                    repo = root / name
                    repo.mkdir()
                    settings = resolve_settings(repo, env, exact_root=True)
                    expected = f"결정과 사실 찾기 {name}"
                    self.assertEqual(settings.search_line, expected)
                    self.assertEqual(AgentMemoryStore(name, settings.instructions).search_hint(), expected)

    def test_config_errors_and_exact_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = home_env(Path(tmp))
            ledger = root / ".ledger"
            ledger.mkdir()
            config = ledger / "ledger.yml"
            config.symlink_to(root / "missing")
            with self.assertRaises(ValueError):
                resolve_settings(root, env, exact_root=True)
            config.unlink()
            config.write_text("method_version: 1\ntracker: nonsense\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                resolve_settings(root, env, exact_root=True)
            config.write_text(
                "method_version: 1\ntracker: linear\nforge: gitlab\nlinear:\n"
                "  workspace: file\n  team: APP\n  projects:\n"
                "    - key: id\n      title: App\n",
                encoding="utf-8",
            )
            result = resolve_settings(root, env, exact_root=True)
            self.assertEqual((result.tracker, result.forge, result.hub_workspace), ("linear", "gitlab", "file"))
            self.assertEqual(
                (result.tracker_conn.kind, result.tracker_conn.url, result.tracker_conn.token_env), ("linear", "", "")
            )
            self.assertEqual(
                (result.forge_conn.kind, result.forge_conn.url, result.forge_conn.token_env), ("gitlab", "", "")
            )

    def test_memory_conflicts_and_config_io_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile = root / "profiles.yml"
            profile.write_text(
                f"""profiles:
  mem:
    storage: agent-memory
    worklog: off
    tracker:
      kind: plane
    forge:
      kind: gitea
    instructions:
      record: ["record"]
      search: "find {{repo}}"
rules:
  - path: {root}
    profile: mem
""",
                encoding="utf-8",
            )
            env = {**home_env(Path(tmp)), "FORGE_LEDGER_PROFILES_FILE": str(profile)}
            repo = root / "repo"
            repo.mkdir()
            ledger = repo / ".ledger"
            ledger.mkdir()
            config = ledger / "ledger.yml"
            config.write_text("config", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "conflicts with agent-memory"):
                resolve_settings(repo, env, exact_root=True)
            config.unlink()
            config.symlink_to(root / "missing")
            with self.assertRaisesRegex(ValueError, "conflicts with agent-memory"):
                resolve_settings(repo, env, exact_root=True)
            config.unlink()
            ledger.rmdir()
            ledger.write_text("file", encoding="utf-8")
            for config_env in (env, home_env(Path(tmp))):
                with (
                    self.subTest(env=config_env),
                    self.assertRaisesRegex(ValueError, "cannot inspect repository config"),
                ):
                    resolve_settings(repo, config_env, exact_root=True)

    def test_nt_config_under_file_cannot_be_inspected(self):
        # Windows는 파일 아래 경로의 lstat 실패를 NotADirectoryError가 아니라 FileNotFoundError로 알린다
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            config = repo / ".ledger" / "ledger.yml"
            with nt_rules(), patch.object(Path, "lstat", autospec=True, side_effect=FileNotFoundError):
                self.assertFalse(_config_exists(config))  # .ledger 없음
                (repo / ".ledger").write_text("file", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "cannot inspect repository config"):
                    _config_exists(config)

    def test_nt_parent_lookup_error_cannot_be_inspected(self):
        # 상위 경로 조회가 거부되어도 같은 검사 실패로 알린다
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / ".ledger" / "ledger.yml"
            with (
                nt_rules(),
                patch.object(Path, "lstat", autospec=True, side_effect=FileNotFoundError),
                patch.object(Path, "stat", autospec=True, side_effect=PermissionError),
                self.assertRaisesRegex(ValueError, "cannot inspect repository config"),
            ):
                _config_exists(config)

    def test_named_profile_conflicts_with_ledger_kinds(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile = root / "profiles.yml"
            profile.write_text(
                f"""profiles:
  named:
    storage: repo-ledger
    worklog: plane
    tracker:
      kind: plane
    forge:
      kind: gitea
rules:
  - path: {root}
    profile: named
""",
                encoding="utf-8",
            )
            env = {**home_env(Path(tmp)), "FORGE_LEDGER_PROFILES_FILE": str(profile)}
            ledger = root / ".ledger"
            ledger.mkdir()
            (ledger / "ledger.yml").write_text(
                "method_version: 1\nforge: gitlab\nplane:\n  workspace: file\n", encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "repository config conflicts with profile"):
                resolve_settings(root, env, exact_root=True)
