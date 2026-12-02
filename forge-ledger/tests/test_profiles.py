from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ledger.miniyaml import loads
from ledger.profiles import profiles_path, read_profile_mapping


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
