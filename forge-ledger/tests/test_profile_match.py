import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ledger.flows import Repo
from ledger.profiles import Match, ProfileFile, RepoEntry
from ledger.settings import normalize_remote, select_profile, selected_remote
from tests.platform_support import home_env, nt_rules, posix_only


class ProfileMatchTests(unittest.TestCase):
    @posix_only
    def test_relative_home_fails_in_two_workdirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = Repo.at(root)
            tilde_rule = ProfileFile({}, (Match("", "~/team", "work"),), (), ())
            bad_env = {"HOME": "relative"}
            previous = Path.cwd()
            try:
                for name in ("one", "two"):
                    directory = root / name
                    directory.mkdir()
                    os.chdir(directory)
                    with self.subTest(directory=name), self.assertRaisesRegex(ValueError, "HOME"):
                        select_profile(repo, tilde_rule, bad_env)
            finally:
                os.chdir(previous)

    def test_remote_equivalence_and_path_boundaries(self):
        variants = [
            "https://USER@HOST:443/Group/Sub/Repo.git/",
            "ssh://git@host:22/group/sub/repo",
            "git@HOST:group/sub/repo.git",
        ]
        self.assertEqual({normalize_remote(s) for s in variants}, {"host/group/sub/repo"})
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            home = root / "real"
            home.mkdir()
            (root / "linked").symlink_to(home, target_is_directory=True)
            team = home / "team"
            team.mkdir()
            repo_path = team / "repo"
            repo_path.mkdir()
            sibling_path = home / "team-old"
            sibling_path.mkdir()
            env = home_env(root / "linked")
            rules = (Match("", "~/team", "work"),)
            entries = (RepoEntry("", "~/team/repo", "specific"),)
            profiles = ProfileFile({}, rules, entries, ())
            selected = select_profile(Repo.at(repo_path), profiles, env)
            sibling = select_profile(Repo.at(sibling_path), profiles, env)
            linked_rule = select_profile(Repo.at(team), profiles, env)
            linked_entry = selected
            self.assertEqual(selected.reason, "repo")
            self.assertEqual(sibling.name, "default")
            self.assertEqual((linked_rule.reason, linked_entry.reason), ("rule", "repo"))
            conflicting = ProfileFile({}, rules + (Match("", "~/team", "other"),), (), ())
            with self.assertRaises(ValueError):
                select_profile(Repo.at(repo_path), conflicting, env)
            duplicate = ProfileFile({}, rules + rules, (), ())
            self.assertEqual(select_profile(Repo.at(repo_path), duplicate, env).name, "work")
            duplicate_entries = ProfileFile({}, (), entries + entries, ())
            with self.assertRaises(ValueError):
                select_profile(Repo.at(repo_path), duplicate_entries, env)

    def test_remote_repo_entries_and_missing_home(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            subprocess.run(["git", "remote", "add", "origin", "https://host/group/sub/repo.git"], cwd=root, check=True)
            entry = RepoEntry("HOST/Group/Sub/Repo", "", "work")
            file = ProfileFile({}, (), (entry,), ())
            selected = select_profile(Repo.at(root), file, {})
            self.assertEqual((selected.name, selected.reason, selected.entry), ("work", "repo", entry))
            with self.assertRaises(ValueError):
                select_profile(Repo.at(root), ProfileFile({}, (), (entry, entry), ()), {})

    @posix_only
    def test_missing_home_fails_tilde_rule(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(ValueError, "^HOME 설정 없음$"):
                select_profile(Repo.at(Path(temp)), ProfileFile({}, (Match("", "~/team", "work"),), (), ()), {})

    def test_remote_rules_and_non_repository(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            selectors = ProfileFile({}, (Match("host/group/repo.1", "", "one"),), (), ())
            self.assertEqual(select_profile(Repo.at(root), selectors, {}).name, "default")
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            subprocess.run(["git", "remote", "add", "origin", "ssh://user@host/group/repoX1"], cwd=root, check=True)
            self.assertEqual(select_profile(Repo.at(root), selectors, {}).name, "default")
            with patch("ledger.settings.subprocess.run", side_effect=subprocess.TimeoutExpired("git", 30)):
                with self.assertRaises(ValueError):
                    select_profile(Repo.at(root), selectors, {})

    def test_git_remote_selection_and_failures(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            subprocess.run(["git", "init", "-q", str(root)], check=True)

            def git(*args):
                subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)

            git("remote", "add", "origin", "https://host/group/sub/repo.git")
            git("remote", "add", "other", "git@host:other/repo.git")
            file = ProfileFile({}, (Match("host/group/*", "", "one"),), (), ())
            self.assertEqual(select_profile(Repo.at(root), file, {}).name, "one")
            git("config", "forge-ledger.remote", "other")
            self.assertEqual(selected_remote(root), "git@host:other/repo.git")
            self.assertEqual(select_profile(Repo.at(root), file, {}).name, "default")
            git("config", "forge-ledger.remote", "missing")
            self.assertIsNone(selected_remote(root))
            (root / ".git" / "config").write_text("[broken\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                select_profile(Repo.at(root), file, {})
            with patch("ledger.settings.subprocess.run", side_effect=OSError("secret")):
                with self.assertRaises(ValueError) as caught:
                    select_profile(Repo.at(root), file, {})
                self.assertNotIn("secret", str(caught.exception))
            with patch("ledger.settings.subprocess.run", side_effect=AssertionError("unneeded")):
                self.assertEqual(select_profile(Repo.at(root), ProfileFile({}, (), (), ()), {}).name, "default")


class DriveLetterRemoteTests(unittest.TestCase):
    def _select(self) -> str:
        profiles = ProfileFile({}, (Match("c//repos/x", "", "work"),), (), ())
        with tempfile.TemporaryDirectory() as temp:
            with patch("ledger.settings.selected_remote", return_value="C:/repos/x.git"):
                return select_profile(Repo(Path(temp), "x"), profiles, {}).name

    def test_drive_letter_remote_does_not_match_remote_selector_on_nt(self):
        with nt_rules(), patch("ledger.flows.resolve_path", side_effect=AssertionError("unneeded")):
            self.assertEqual(self._select(), "default")

    @posix_only
    def test_drive_letter_remote_still_matches_on_posix(self):
        self.assertEqual(self._select(), "work")


if __name__ == "__main__":
    unittest.main()
