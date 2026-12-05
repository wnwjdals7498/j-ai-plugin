from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ledger.flows import Repo
from ledger.locations import (
    default_state_root,
    home,
    is_absolute,
    is_local_path_remote,
    migrations_dir,
    native_path,
    path_key,
    profiles_file,
    run_cygpath,
    state_dir,
)
from ledger.migrate import Manifest, manifest_path, resolve_source_dir
from ledger.profiles import Match, ProfileFile, _match, load_profiles, profiles_path
from ledger.ratelimit import default_state_dir
from ledger.settings import normalize_remote, select_profile
from tests.platform_support import nt_rules, posix_only, windows_only

ABS = {r"C:\x": True, "C:/x": True, "C:x": False, "/c/x": False, r"\\s\h\x": True, "//s/h/x": True, r"\x": False}
PROFILE = r"D:\Profiles\u"
ROAMING = r"D:\Profiles\u\AppData\Roaming"
LOCAL = r"D:\Profiles\u\AppData\Local"
EXAMPLE = r" \(예: C:/Users/<사용자>/…\)$"


def _manifest(source_dir: str) -> Manifest:
    return Manifest(version=1, slug="s", source_dir=source_dir, records=(), unknown_fields={})


class NtRuleTests(unittest.TestCase):
    def test_nt_absolute_rules(self) -> None:
        with nt_rules():
            for value, expected in ABS.items():
                self.assertIs(is_absolute(value), expected, value)

    def test_nt_profiles_order(self) -> None:
        with nt_rules():
            self.assertEqual(profiles_file({"APPDATA": ROAMING}), ROAMING + r"\forge-ledger\profiles.yml")
            self.assertIsNone(profiles_file({}))
            self.assertEqual(
                profiles_file({"XDG_CONFIG_HOME": "C:/cfg", "APPDATA": "C:/a"}), r"C:/cfg\forge-ledger\profiles.yml"
            )
            self.assertEqual(
                profiles_file(
                    {"FORGE_LEDGER_PROFILES_FILE": "C:/p.yml", "XDG_CONFIG_HOME": "C:/cfg", "APPDATA": "C:/a"}
                ),
                "C:/p.yml",
            )
            self.assertEqual(profiles_path({"APPDATA": ROAMING}), Path(ROAMING + r"\forge-ledger\profiles.yml"))
            self.assertIsNone(profiles_path({"HOME": "/d/profiles/u"}))

    def test_nt_relative_values_show_windows_example(self) -> None:
        with nt_rules():
            for name, message in (
                ("FORGE_LEDGER_PROFILES_FILE", "^profile file path must be absolute"),
                ("XDG_CONFIG_HOME", "^XDG_CONFIG_HOME must be absolute"),
            ):
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, message + EXAMPLE):
                    profiles_file({name: "/c/cfg"})
            with self.assertRaisesRegex(ValueError, "^invalid selector path" + EXAMPLE):
                _match({"path": "/c/work/x", "profile": "p"}, {"p": None})  # type: ignore[dict-item]
            self.assertEqual(
                _match({"path": "C:/work/x", "profile": "p"}, {"p": None}).path,  # type: ignore[dict-item]
                "C:/work/x",
            )

    def test_nt_state_dir_order(self) -> None:
        env = {
            "FORGE_LEDGER_STATE_DIR": "C:/explicit",
            "XDG_STATE_HOME": "C:/xdg",
            "LOCALAPPDATA": LOCAL,
            "USERPROFILE": r"E:\other",
        }
        with nt_rules():
            self.assertEqual(state_dir(env), "C:/explicit")
            del env["FORGE_LEDGER_STATE_DIR"]
            self.assertEqual(state_dir(env), r"C:/xdg\forge-ledger")
            del env["XDG_STATE_HOME"]
            self.assertEqual(state_dir(env), LOCAL + r"\forge-ledger")
            self.assertEqual(default_state_dir(env), Path(LOCAL + r"\forge-ledger"))
            del env["LOCALAPPDATA"]
            self.assertEqual(state_dir(env), r"E:\other\AppData\Local\forge-ledger")
            with self.assertRaisesRegex(ValueError, "^상태 폴더를 정할 수 없음: LOCALAPPDATA·USERPROFILE 없음$"):
                state_dir({"HOME": "/d/profiles/u"})

    def test_nt_default_state_root_ignores_override_vars(self) -> None:
        overrides = {"FORGE_LEDGER_STATE_DIR": "C:/explicit", "XDG_STATE_HOME": "C:/xdg"}
        with nt_rules():
            self.assertEqual(
                default_state_root({**overrides, "LOCALAPPDATA": LOCAL, "USERPROFILE": r"E:\other"}),
                LOCAL + r"\forge-ledger",
            )
            self.assertEqual(
                default_state_root({**overrides, "USERPROFILE": PROFILE}), PROFILE + r"\AppData\Local\forge-ledger"
            )
            self.assertIsNone(default_state_root(overrides))

    def test_nt_migrations_ignore_state_dir_var(self) -> None:
        env = {"FORGE_LEDGER_STATE_DIR": "C:/explicit", "LOCALAPPDATA": LOCAL}
        with nt_rules():
            self.assertEqual(migrations_dir(env), LOCAL + r"\forge-ledger\migrations")
            self.assertEqual(migrations_dir({**env, "XDG_STATE_HOME": "C:/xdg"}), r"C:/xdg\forge-ledger\migrations")
            self.assertEqual(manifest_path("demo", env), Path(LOCAL + r"\forge-ledger\migrations") / "demo.json")

    def test_nt_migrations_without_localappdata_is_config_error(self) -> None:
        # USERPROFILE만 있어도 대체하지 않는다(설계 6.3 표)
        message = "^이전 매니페스트 폴더를 정할 수 없음: XDG_STATE_HOME·LOCALAPPDATA 없음$"
        with nt_rules(), self.assertRaisesRegex(ValueError, message):
            migrations_dir({"USERPROFILE": PROFILE})

    def test_nt_ignores_msys_home(self) -> None:  # Review Focus 2
        env = {"HOME": "/d/profiles/u", "USERPROFILE": PROFILE, "LOCALAPPDATA": LOCAL}
        without = {k: v for k, v in env.items() if k != "HOME"}
        with nt_rules():
            self.assertEqual(state_dir(env), state_dir(without))
            self.assertEqual(profiles_file(env), profiles_file(without))
            self.assertEqual(migrations_dir(env), migrations_dir(without))
            self.assertEqual(home(env), PROFILE)

    def test_nt_tilde_uses_userprofile(self) -> None:
        with nt_rules():
            env = {"HOME": "/d/profiles/u", "USERPROFILE": PROFILE}
            self.assertEqual(resolve_source_dir(_manifest("~/docs/p"), env), Path(PROFILE) / "docs/p")
            self.assertEqual(resolve_source_dir(_manifest("~"), env), Path(PROFILE))

    def test_nt_missing_or_relative_userprofile_is_config_error(self) -> None:
        rules = ProfileFile({}, (Match("", "~/x", "work"),), (), ())
        cases = (
            ({"HOME": "/d/profiles/u"}, "^USERPROFILE 설정 없음$"),
            ({"USERPROFILE": "/d/profiles/u"}, r"^USERPROFILE must be absolute \(예: C:/Users/<사용자>\)$"),
        )
        with tempfile.TemporaryDirectory() as tmp, nt_rules():
            repo = Repo.at(Path(tmp))
            for env, message in cases:
                with self.subTest(env=env):
                    with self.assertRaisesRegex(ValueError, message):
                        select_profile(repo, rules, env)
                    with self.assertRaisesRegex(ValueError, message):
                        resolve_source_dir(_manifest("~/x"), env)


class NativePathTests(unittest.TestCase):
    def test_native_path_uses_cygpath(self) -> None:
        with nt_rules():
            self.assertEqual(native_path("/tmp/x", cygpath=lambda v: r"C:\msys\tmp\x"), r"C:\msys\tmp\x")

    def test_native_path_without_cygpath(self) -> None:
        with nt_rules():
            self.assertEqual(native_path("/d/work/r", cygpath=lambda v: None), r"D:\work\r")
            with self.assertRaisesRegex(ValueError, "cygpath가 필요"):
                native_path("/tmp/x", cygpath=lambda v: None)

    def test_native_path_unc_without_cygpath(self) -> None:
        with nt_rules():
            self.assertEqual(native_path("//s/h/x", cygpath=lambda v: None), "//s/h/x")
            self.assertEqual(native_path("//s/h/x", cygpath=lambda v: r"\\s\h\x"), r"\\s\h\x")

    def test_native_path_looks_up_cygpath_at_call_time(self) -> None:
        with nt_rules(), patch("ledger.locations.run_cygpath", return_value=r"C:\y") as cygpath:
            self.assertEqual(native_path("/c/y"), r"C:\y")
            for value in ("C:/work/x", r"C:\work\x", "relative/x", ""):
                self.assertEqual(native_path(value), value)
        cygpath.assert_called_once_with("/c/y")

    def test_run_cygpath(self) -> None:
        def done(code: int, out: str) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess([], code, out, "")

        with patch("ledger.locations.subprocess.run", return_value=done(0, "C:\\x y\n")) as run:
            self.assertEqual(run_cygpath("/c/x y"), r"C:\x y")
        self.assertEqual(run.call_args.args[0], ["cygpath", "-w", "/c/x y"])
        for failure in (done(1, "C:\\x\n"), done(0, "\n")):
            with patch("ledger.locations.subprocess.run", return_value=failure):
                self.assertIsNone(run_cygpath("/c/x"))
        for error in (FileNotFoundError("cygpath"), subprocess.TimeoutExpired("cygpath", 1)):
            with patch("ledger.locations.subprocess.run", side_effect=error):
                self.assertIsNone(run_cygpath("/c/x"))

    @posix_only
    def test_native_path_posix_identity(self) -> None:
        self.assertEqual(native_path("/tmp/x"), "/tmp/x")

    def test_registry_match_ignores_case_on_nt(self) -> None:
        with nt_rules():
            self.assertEqual(path_key(r"C:\Work\Repo"), path_key("c:/work/repo"))

    @posix_only
    def test_path_key_posix_identity(self) -> None:
        self.assertEqual(path_key("/Work/Repo"), "/Work/Repo")

    def test_drive_letter_remote_is_local_on_nt(self) -> None:
        with nt_rules():
            self.assertTrue(is_local_path_remote("C:/repos/x.git"))
            self.assertTrue(is_local_path_remote(r"C:\repos\x"))
            self.assertFalse(is_local_path_remote("git@h:o/n"))
            self.assertFalse(is_local_path_remote("h:o/n"))

    @posix_only
    def test_drive_letter_remote_unchanged_on_posix(self) -> None:
        self.assertFalse(is_local_path_remote("C:/repos/x.git"))
        self.assertEqual(normalize_remote("C:/repos/x.git"), "c//repos/x")


@posix_only
class PosixRuleTests(unittest.TestCase):
    def test_posix_order_unchanged(self) -> None:
        env = {"FORGE_LEDGER_PROFILES_FILE": "/explicit", "XDG_CONFIG_HOME": "/xdg", "HOME": "/home"}
        windows = {"APPDATA": "/appdata", "LOCALAPPDATA": "/local", "USERPROFILE": "relative"}
        self.assertEqual(profiles_file({**windows, **env}), "/explicit")
        del env["FORGE_LEDGER_PROFILES_FILE"]
        self.assertEqual(profiles_file({**windows, **env}), "/xdg/forge-ledger/profiles.yml")
        del env["XDG_CONFIG_HOME"]
        self.assertEqual(profiles_file({**windows, **env}), "/home/.config/forge-ledger/profiles.yml")
        self.assertIsNone(profiles_file(windows))

        state = {"FORGE_LEDGER_STATE_DIR": "/a/explicit", "XDG_STATE_HOME": "/b/xdg", "HOME": "/c/home", **windows}
        self.assertEqual(state_dir(state), "/a/explicit")
        self.assertEqual(migrations_dir(state), "/b/xdg/forge-ledger/migrations")
        del state["FORGE_LEDGER_STATE_DIR"]
        self.assertEqual(state_dir(state), "/b/xdg/forge-ledger")
        del state["XDG_STATE_HOME"]
        self.assertEqual(state_dir(state), "/c/home/.local/state/forge-ledger")
        self.assertEqual(migrations_dir(state), "/c/home/.local/state/forge-ledger/migrations")
        self.assertEqual(state_dir(windows), os.path.expanduser("~/.local/state/forge-ledger"))
        self.assertEqual(migrations_dir(windows), os.path.expanduser("~") + "/.local/state/forge-ledger/migrations")
        self.assertIsNone(default_state_root(state))

    def test_posix_absolute_and_home_errors_unchanged(self) -> None:
        self.assertTrue(is_absolute("/c/x"))
        self.assertFalse(is_absolute("C:/x"))
        self.assertEqual(home({"HOME": "/h", "USERPROFILE": "relative"}), "/h")
        self.assertIsNone(home({}))
        for env, message in (
            ({"HOME": "relative"}, "^HOME must be absolute$"),
            ({"FORGE_LEDGER_PROFILES_FILE": "relative"}, "^profile file path must be absolute$"),
            ({"XDG_CONFIG_HOME": "relative"}, "^XDG_CONFIG_HOME must be absolute$"),
        ):
            with self.subTest(env=env), self.assertRaisesRegex(ValueError, message):
                profiles_file(env)
        with self.assertRaisesRegex(ValueError, "^invalid selector path$"):
            _match({"path": "C:/work/x", "profile": "p"}, {"p": None})  # type: ignore[dict-item]


@windows_only
class WindowsLocationTests(unittest.TestCase):
    def test_real_appdata_defaults(self) -> None:
        env = {name: os.environ[name] for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE")}
        local = Path(env["LOCALAPPDATA"]) / "forge-ledger"
        self.assertEqual(profiles_path(env), Path(env["APPDATA"]) / "forge-ledger" / "profiles.yml")
        self.assertEqual(default_state_dir(env), local)
        self.assertEqual(manifest_path("demo", env), local / "migrations" / "demo.json")

    def test_profile_yaml_windows_paths(self) -> None:
        for written in ("C:/work/x", '"C:\\\\work\\\\x"'):
            with self.subTest(written=written), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "profiles.yml"
                path.write_bytes(
                    (
                        "profiles:\n"
                        "  work:\n"
                        "    storage: repo-ledger\n"
                        "    worklog: off\n"
                        "    tracker:\n"
                        "      kind: plane\n"
                        "    forge:\n"
                        "      kind: gitea\n"
                        "rules:\n"
                        f"  - path: {written}\n"
                        "    profile: work\n"
                    ).encode("utf-8")
                )
                env = {"FORGE_LEDGER_PROFILES_FILE": str(path)}
                selected = select_profile(Repo(Path("C:/work/x"), "x"), load_profiles(env), env)
                self.assertEqual((selected.name, selected.reason), ("work", "rule"))


if __name__ == "__main__":
    unittest.main()
