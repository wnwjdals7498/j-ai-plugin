from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ledger.miniyaml import loads
from ledger.profiles import (
    HookPolicy,
    Instructions,
    load_profiles,
    profiles_path,
    read_profile_mapping,
    render_instruction,
    render_search_hint,
)


class ProfilesTests(unittest.TestCase):
    def test_profile_file_errors_and_duplicates(self) -> None:
        self.assertIsNone(profiles_path({}))
        self.assertIsNone(read_profile_mapping({}))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "profiles.yml"
            env = {"FORGE_LEDGER_PROFILES_FILE": str(path)}
            self.assertIsNone(read_profile_mapping(env))
            path.symlink_to(root / "missing")
            with self.assertRaises(ValueError):
                read_profile_mapping(env)
            path.unlink()
            path.write_text("", encoding="utf-8")
            self.assertEqual(read_profile_mapping(env), {})
            path.write_text("k: a\nk: b", encoding="utf-8")
            with self.assertRaises(ValueError):
                read_profile_mapping(env)
        with self.assertRaises(ValueError):
            loads("k: a\nk: b", reject_duplicates=True)
        self.assertEqual(loads("k: a\nk: b")["k"], "b")

    def test_profile_schema_and_manual_entry(self) -> None:
        sample = """profiles:
  sample:
    storage: agent-memory
    worklog: agent-memory
    tracker:
      kind: plane
    forge:
      kind: gitea
    hooks:
      stop_worklog: off
    secret_check_mcp:
      - example-memory
    instructions:
      record:
        - "{repo}의 {kind} 기록을 지정한 시험 도구에 저장하라"
        - "도구 결과를 확인하고 저장 여부를 알려라"
      search: "{repo}의 이전 기록은 시험 도구에서 찾는다"
rules:
  - path: "~/profile-test"
    profile: sample
repos:
  - path: "~/profile-test/sample"
    profile: sample
    tracker: plane
    forge: gitea
    plane:
      projects:
        - key: APP
          title: 계획
          default: true
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profiles.yml"
            (Path(tmp) / "profile-test" / "sample").mkdir(parents=True)
            env = {"FORGE_LEDGER_PROFILES_FILE": str(path), "HOME": tmp}
            self.assertIn("default", load_profiles(env).profiles)
            path.write_text(sample, encoding="utf-8")
            file = load_profiles(env)
            self.assertEqual(file.repos[0].projects[0].key, "APP")
            self.assertEqual(file.profiles["sample"].hooks, HookPolicy(True, True, False))
            self.assertEqual(file.secret_check_mcp, ("example-memory",))
            self.assertEqual(render_instruction("{repo}", "사실", "{kind}"), "{kind}")
            self.assertEqual(len(render_search_hint(Instructions(("a",), "{repo}"), "x" * 512)), 512)
            with self.assertRaises(ValueError):
                render_search_hint(Instructions(("a",), "{repo}"), "x" * 513)
            with self.assertRaises(ValueError):
                render_search_hint(Instructions(("a",), "{repo}"), "x\ny")
            path.write_text(sample.split("repos:")[0], encoding="utf-8")
            self.assertEqual(load_profiles(env).repos, ())
            invalid = [
                "",
                sample.replace("sample:", "default:", 1),
                sample.replace("kind: plane", "kind: plane\n      token: secret", 1),
                sample.replace("kind: plane", "kind: plane\n      url: example", 1),
                sample.replace("stop_worklog: off", "stop_worklog: on"),
                sample.replace("stop_worklog: off", "pre_tool_use: off"),
                sample.replace("stop_worklog: off", "stop_worklog: true"),
                sample.replace("example-memory", "   "),
                sample.replace("worklog: agent-memory", "worklog: linear"),
                sample.replace("profile: sample", "profile: missing"),
                sample.replace("key: APP", "key: 123"),
                sample.replace("tracker: plane\n    forge: gitea", "tracker: linear\n    forge: gitea"),
            ]
            for content in invalid:
                with self.subTest(content=content):
                    path.write_text(content, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        load_profiles(env)
            missing = Path(tmp) / "absent" / "profiles.yml"
            self.assertIsNone(read_profile_mapping({"FORGE_LEDGER_PROFILES_FILE": str(missing)}))
            self.assertFalse(missing.parent.exists())

    def test_future_profiles_and_invalid_unselected_entries(self) -> None:
        future = """profiles:
  future:
    storage: agent-memory
    worklog: off
    tracker:
      kind: linear
      workspace: example
    forge:
      kind: gitlab
    instructions:
      record:
        - save
      search: find
repos:
  - path: ~/future
    profile: future
    tracker: linear
    forge: gitlab
    linear:
      team: APP
      project_id: abc
      project_name: Example
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profiles.yml"
            env = {"FORGE_LEDGER_PROFILES_FILE": str(path)}
            path.write_text(future, encoding="utf-8")
            self.assertEqual(load_profiles(env).repos[0].team, "APP")
            for invalid in (
                future.replace("workspace: example", "workspace: true"),
                future.replace("project_id: abc", "project_id: 123"),
                future.replace("kind: gitlab", "kind: gitlab\n      token_env: BAD-NAME"),
                future.replace("search: find", 'search: "bad\\nline"'),
            ):
                path.write_text(invalid, encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_profiles(env)

    def test_path_precedence(self) -> None:
        env = {"FORGE_LEDGER_PROFILES_FILE": "/explicit", "XDG_CONFIG_HOME": "/xdg", "HOME": "/home"}
        self.assertEqual(profiles_path(env), Path("/explicit"))
        del env["FORGE_LEDGER_PROFILES_FILE"]
        self.assertEqual(profiles_path(env), Path("/xdg/forge-ledger/profiles.yml"))
        del env["XDG_CONFIG_HOME"]
        self.assertEqual(profiles_path(env), Path("/home/.config/forge-ledger/profiles.yml"))

    def test_file_types_and_read_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "profiles.yml"
            env = {"FORGE_LEDGER_PROFILES_FILE": str(path)}
            target = root / "target"
            target.write_text("key: value", encoding="utf-8")
            path.symlink_to(target)
            self.assertEqual(read_profile_mapping(env), {"key": "value"})
            path.unlink()
            path.mkdir()
            with self.assertRaises(ValueError):
                read_profile_mapping(env)
            path.rmdir()
            os.mkfifo(path)
            with self.assertRaises(ValueError):
                read_profile_mapping(env)
            path.unlink()
            path.write_bytes(b"\xff")
            with self.assertRaises(ValueError):
                read_profile_mapping(env)
            with patch("os.open", side_effect=PermissionError("denied")):
                with self.assertRaises(ValueError):
                    read_profile_mapping(env)

    def test_duplicate_scopes_and_safe_errors(self) -> None:
        cases = [
            "a: one\na: two",
            "a:\n  b: one\n  b: two",
            "items:\n  - key: one\n    key: two",
            "items:\n  - first: one\n    key: one\n    key: two",
            "items:\n  - child:\n      key: one\n      key: two",
        ]
        for content in cases:
            with self.subTest(content=content):
                with self.assertRaises(ValueError) as caught:
                    loads(content, reject_duplicates=True)
                self.assertNotIn("one", str(caught.exception))
                self.assertNotIn("two", str(caught.exception))
                self.assertIn("line", str(caught.exception))
        self.assertEqual(loads("items:\n  - key: a\n    key: b")["items"][0]["key"], "b")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profiles.yml"
            path.write_text('key: "secret-value" trailing', encoding="utf-8")
            with self.assertRaises(ValueError) as caught:
                read_profile_mapping({"FORGE_LEDGER_PROFILES_FILE": str(path)})
            self.assertNotIn("secret-value", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
