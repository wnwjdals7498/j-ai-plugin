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
from tests.platform_support import home_env, posix_only

_SELECTOR_PROFILE = (
    "profiles:\n  sample:\n    storage: repo-ledger\n    worklog: off\n"
    "    tracker:\n      kind: plane\n    forge:\n      kind: gitea\n"
)


class ProfilesTests(unittest.TestCase):
    @posix_only
    def test_relative_home_fails_in_two_workdirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            explicit_env = {"FORGE_LEDGER_PROFILES_FILE": str(root / "profiles.yml")}
            previous = Path.cwd()
            try:
                for name in ("one", "two"):
                    directory = root / name
                    directory.mkdir()
                    os.chdir(directory)
                    for env in (
                        {"HOME": "relative"},
                        {**explicit_env, "HOME": "relative"},
                        {"XDG_CONFIG_HOME": str(root), "HOME": "relative"},
                    ):
                        with self.subTest(directory=name, env=env), self.assertRaisesRegex(ValueError, "HOME"):
                            profiles_path(env)
            finally:
                os.chdir(previous)

    def test_selector_paths_must_be_absolute_or_home_relative(self) -> None:
        profile = _SELECTOR_PROFILE
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "profiles.yml"
            env = {"FORGE_LEDGER_PROFILES_FILE": str(file)}
            for section in ("rules", "repos"):
                for value in ("relative/path", "../outside", "~user/path", "~"):
                    with self.subTest(section=section, value=value):
                        file.write_text(
                            profile + f"{section}:\n  - path: '{value}'\n    profile: sample\n", encoding="utf-8"
                        )
                        with self.assertRaises(ValueError) as caught:
                            load_profiles(env)
                        self.assertNotIn(value, str(caught.exception))
                # 이 OS 형식의 실제 절대 경로. 작은따옴표라 Windows의 백슬래시도 그대로 읽힌다.
                for value in (str(Path(tmp) / "absolute"), "~/path"):
                    file.write_text(
                        profile + f"{section}:\n  - path: '{value}'\n    profile: sample\n", encoding="utf-8"
                    )
                    load_profiles(env)

    @posix_only
    def test_posix_selector_accepts_slash_rooted_path(self) -> None:
        # Windows 규칙에서는 `/`로 시작하는 경로가 절대 경로가 아니다(tests/test_locations.py의 nt 시험).
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "profiles.yml"
            for section in ("rules", "repos"):
                with self.subTest(section=section):
                    file.write_text(
                        _SELECTOR_PROFILE + f'{section}:\n  - path: "/absolute/path"\n    profile: sample\n',
                        encoding="utf-8",
                    )
                    load_profiles({"FORGE_LEDGER_PROFILES_FILE": str(file)})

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
            env = {**home_env(Path(tmp)), "FORGE_LEDGER_PROFILES_FILE": str(path)}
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
            profile_only = sample.split("rules:")[0]
            linear_profile = sample.replace("kind: plane", "kind: linear\n      workspace: example", 1)
            linear_repo = linear_profile.replace(
                "    tracker: plane\n    forge: gitea\n    plane:\n      projects:\n"
                "        - key: APP\n          title: 계획\n          default: true",
                "    tracker: linear\n    forge: gitea\n    linear:\n"
                "      team: APP\n      project_id: abc\n      project_name: Example",
            )
            path.write_text(linear_repo, encoding="utf-8")
            self.assertEqual(load_profiles(env).repos[0].tracker, "linear")
            repo_ledger = sample.replace("storage: agent-memory", "storage: repo-ledger")
            invalid = [
                ("empty", "", "invalid profiles"),
                ("reserved", profile_only.replace("sample:", "default:", 1), "invalid profile name"),
                (
                    "token",
                    sample.replace("kind: plane", "kind: plane\n      token: secret", 1),
                    "invalid mapping: tracker",
                ),
                (
                    "url",
                    sample.replace("kind: plane", "kind: plane\n      url: example", 1),
                    "missing token_env: tracker",
                ),
                (
                    "stop conflict",
                    sample.replace("stop_worklog: off", "stop_worklog: on"),
                    "invalid hooks.stop_worklog",
                ),
                ("unknown hook", sample.replace("stop_worklog: off", "pre_tool_use: off"), "invalid mapping: hooks"),
                ("boolean hook", sample.replace("stop_worklog: off", "stop_worklog: true"), "invalid hooks"),
                ("blank pattern", sample.replace("example-memory", "   "), "invalid secret_check_mcp"),
                (
                    "linear worklog",
                    sample.replace("worklog: agent-memory", "worklog: linear"),
                    "아직 지원하지 않음: worklog",
                ),
                ("missing profile", sample.replace("profile: sample", "profile: missing"), "unknown profile: selector"),
                ("integer key", sample.replace("key: APP", "key: 123"), "invalid string: repos.plane.projects.key"),
                (
                    "tracker mismatch",
                    linear_repo.replace("    tracker: linear\n", "    tracker: plane\n"),
                    "inconsistent tool kind: repos",
                ),
                ("repo ledger tools", repo_ledger, "invalid tool block: repos"),
                (
                    "wrong tracker block",
                    sample.replace("    plane:\n", "    linear:\n"),
                    "invalid tracker block: repos",
                ),
                (
                    "both tracker blocks",
                    sample.replace("    plane:\n", "    linear:\n      team: APP\n    plane:\n"),
                    "invalid tracker block: repos",
                ),
                (
                    "both selectors",
                    sample.replace(
                        '  - path: "~/profile-test/sample"', '  - remote: example\n    path: "~/profile-test/sample"'
                    ),
                    "invalid selector",
                ),
                (
                    "no selector",
                    sample.replace('  - path: "~/profile-test/sample"\n    profile: sample', "  - profile: sample"),
                    "invalid selector",
                ),
                (
                    "project default nonboolean",
                    sample.replace("default: true", "default: on"),
                    "invalid default: repos.plane.projects",
                ),
                (
                    "project key missing",
                    sample.replace("        - key: APP\n          title: 계획", "        - title: 계획"),
                    "invalid string: repos.plane.projects.key",
                ),
                (
                    "project title missing",
                    sample.replace("          title: 계획\n", ""),
                    "invalid string: repos.plane.projects.title",
                ),
            ]
            for name, content, expected in invalid:
                with self.subTest(case=name):
                    path.write_text(content, encoding="utf-8")
                    with self.assertRaises(ValueError) as caught:
                        load_profiles(env)
                    self.assertEqual(str(caught.exception), expected)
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
                with self.subTest(content=invalid):
                    path.write_text(invalid, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        load_profiles(env)

    @posix_only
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
            path.write_bytes(b"\xff")
            with self.assertRaises(ValueError) as unicode_error:
                read_profile_mapping(env)
            with patch("os.open", side_effect=PermissionError("denied")):
                with self.assertRaises(ValueError) as permission_error:
                    read_profile_mapping(env)
            unicode_message = str(unicode_error.exception)
            permission_message = str(permission_error.exception)
            self.assertEqual(unicode_message, "profile file is not UTF-8")
            self.assertEqual(permission_message, "cannot read profile file")
            self.assertNotEqual(unicode_message, permission_message)
            for message in (unicode_message, permission_message):
                self.assertNotIn(str(path), message)
                self.assertNotIn("denied", message)
                self.assertNotIn("\\xff", message)

    @posix_only
    def test_fifo_profile_file_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profiles.yml"
            os.mkfifo(path)
            with self.assertRaises(ValueError):
                read_profile_mapping({"FORGE_LEDGER_PROFILES_FILE": str(path)})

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
            self.assertEqual(str(caught.exception), "invalid profile file at line 1")
            self.assertNotIn("secret-value", str(caught.exception))
            self.assertNotIn(str(path), str(caught.exception))


if __name__ == "__main__":
    unittest.main()
