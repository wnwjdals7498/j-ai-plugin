from __future__ import annotations

import io
import os
import stat
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from ledger import _windacl, cli, filelock, hubstore, locations, privacy
from ledger.hubstore import DB_NAME, HubStore
from tests.platform_support import nt_rules, posix_only, windows_only

_WARNING = "경고: 이 폴더는 본인 전용으로 보호되지 않음: {} (docs/windows.md)"


class FakeDacl:
    """`privacy._windacl` 자리에 넣는 가짜. 적용 호출을 기록하고, 실패를 주입할 수 있다."""

    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[str, bool]] = []
        self.private: set[str] = set()
        self.fail = fail
        self.check_fails = False
        self.sticks = True  # False면 적용해도 본인 전용으로 읽히지 않는다(protect가 매번 다시 쓴다)
        self.error: type[Exception] = OSError

    def current_user_sid(self) -> str:
        return "S-1-5-21-1-2-3-1001"

    def set_private(self, path: str, *, is_dir: bool) -> None:
        self.calls.append((path, is_dir))
        if self.fail:
            raise self.error("적용 실패")
        if self.sticks:
            self.private.add(path)

    def is_private(self, path: str) -> bool:
        if self.check_fails:
            raise self.error("확인 실패")
        return path in self.private

    def count(self, path: Path) -> int:
        return sum(called == str(path) for called, _ in self.calls)


class PrivacyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.fake = FakeDacl()
        installed = patch("ledger.privacy._windacl", self.fake)
        installed.start()
        self.addCleanup(installed.stop)

    @posix_only
    def test_posix_calls_no_dacl(self) -> None:
        folder = self.root / "a" / "b"
        privacy.make_dir(folder)
        os.close(privacy.open_file(folder / "f.json", os.O_CREAT | os.O_WRONLY))
        fd, name = privacy.make_temp(folder, ".t-", ".tmp")
        os.close(fd)
        self.assertTrue(privacy.protect(folder, is_dir=True))
        self.assertIsNone(privacy.warning(folder))
        self.assertEqual(self.fake.calls, [])
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((folder / "f.json").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(Path(name).stat().st_mode), 0o600)

    def test_nt_new_dir_and_new_parents_narrowed(self) -> None:
        a = self.root / "a"
        with nt_rules():
            privacy.make_dir(a / "b" / "c", env={})
            self.assertIsNone(privacy.warning(a / "b" / "c"))
        self.assertTrue((a / "b" / "c").is_dir())
        self.assertEqual(self.fake.calls, [(str(a), True), (str(a / "b"), True), (str(a / "b" / "c"), True)])

    def test_nt_default_location_narrowed_even_if_existing(self) -> None:
        local = self.root / "AppData" / "Local"
        default = local / "forge-ledger"
        (default / "worklog").mkdir(parents=True)
        (local / "forge-ledger-other").mkdir()
        env = {"LOCALAPPDATA": str(local)}
        self.fake.sticks = False  # 이미 본인 전용이면 다시 쓰지 않으므로, 기본 위치 판정만 보려고 늘 거짓으로 읽힌다
        with nt_rules():
            privacy.make_dir(default, env=env)
            privacy.make_dir(default / "worklog", env=env)
            privacy.make_dir(local / "forge-ledger-other", env=env)  # 이름만 겹치는 옆 폴더는 기본 위치가 아니다
            # Windows 경로는 대소문자를 가리지 않는다
            privacy.make_dir(default, env={"LOCALAPPDATA": str(local).upper()})
        self.assertEqual(
            self.fake.calls, [(str(default), True), (str(default / "worklog"), True), (str(default), True)]
        )

    def test_nt_existing_specified_dir_untouched_but_warned(self) -> None:
        given = self.root / "given"
        given.mkdir()
        with nt_rules():
            privacy.make_dir(given, env={})
            self.assertEqual(self.fake.calls, [])
            self.assertEqual(privacy.warning(given), _WARNING.format(given))
            self.assertIsNone(privacy.warning(self.root / "absent"))  # 없는 폴더는 만들 때 좁힌다

    def test_nt_relative_userprofile_does_not_block_make_dir(self) -> None:
        given = self.root / "given"
        given.mkdir()
        env = {"USERPROFILE": "relative"}
        with nt_rules():
            privacy.make_dir(given, env=env)
            privacy.make_dir(given / "new", env=env)
            with self.assertRaisesRegex(ValueError, "USERPROFILE must be absolute"):
                locations.state_dir(env)  # 상태 폴더 설정 오류는 그대로 올라간다
        self.assertEqual(self.fake.calls, [(str(given / "new"), True)])

    def test_nt_file_always_narrowed(self) -> None:
        given = self.root / "given"
        given.mkdir()
        with nt_rules():
            os.close(privacy.open_file(given / "f.json", os.O_CREAT | os.O_WRONLY))
            fd, name = privacy.make_temp(given, ".t-", ".tmp")
            os.close(fd)
        self.assertEqual(self.fake.calls, [(str(given / "f.json"), False), (name, False)])

    def test_nt_apply_failure_keeps_writing(self) -> None:
        self.fake.fail = True
        folder = self.root / "new"
        with nt_rules():
            privacy.make_dir(folder, env={})
            fd = privacy.open_file(folder / "f.json", os.O_CREAT | os.O_WRONLY)
            with os.fdopen(fd, "wb") as stream:
                stream.write(b"ok")
            fd, name = privacy.make_temp(folder, ".t-", ".tmp")
            with os.fdopen(fd, "wb") as stream:
                stream.write(b"tmp")
            store = HubStore(folder / "hub")
            store.upsert_repo("o", "n", "/work/repo", "")
            self.assertFalse(privacy.protect(folder, is_dir=True))
            self.assertEqual(privacy.warning(folder), _WARNING.format(folder))
        self.assertEqual((folder / "f.json").read_bytes(), b"ok")
        self.assertEqual(Path(name).read_bytes(), b"tmp")
        self.assertEqual([repo.name for repo in HubStore(folder / "hub").repos()], ["n"])
        self.assertIn((str(folder / "f.json"), False), self.fake.calls)

    def test_nt_unexpected_error_keeps_writing(self) -> None:
        self.fake.fail = self.fake.check_fails = True
        self.fake.error = TypeError  # 실행된 적 없는 ctypes 코드의 인자 오류 같은 것
        folder = self.root / "new"
        with nt_rules():
            privacy.make_dir(folder, env={})
            fd = privacy.open_file(folder / "f.json", os.O_CREAT | os.O_WRONLY)
            with os.fdopen(fd, "wb") as stream:
                stream.write(b"ok")
            fd, name = privacy.make_temp(folder, ".t-", ".tmp")
            os.close(fd)
            with filelock.locked(folder / "x.lock", blocking=True) as acquired:
                self.assertTrue(acquired)
            HubStore(folder / "hub").upsert_repo("o", "n", "/work/repo", "")
            self.assertFalse(privacy.protect(folder, is_dir=True))
            self.assertEqual(privacy.warning(folder), _WARNING.format(folder))
        self.assertEqual((folder / "f.json").read_bytes(), b"ok")
        self.assertTrue(Path(name).is_file())
        self.assertEqual([repo.name for repo in HubStore(folder / "hub").repos()], ["n"])

    def test_nt_protect_skips_write_when_already_private(self) -> None:
        folder = self.root / "f"
        self.fake.private.add(str(folder))
        with nt_rules():
            self.assertTrue(privacy.protect(folder, is_dir=True))
        self.assertEqual(self.fake.count(folder), 0)

    def test_nt_protect_writes_when_not_private_or_check_fails(self) -> None:
        folder = self.root / "f"
        for check_fails, expected in ((False, True), (True, False)):
            with self.subTest(check_fails=check_fails):
                fake = FakeDacl()
                fake.check_fails = check_fails
                fake.error = TypeError  # 읽기 실패는 OSError가 아니어도 적용을 시도한다
                with patch("ledger.privacy._windacl", fake), nt_rules():
                    self.assertEqual(privacy.protect(folder, is_dir=True), expected)
                self.assertEqual(fake.count(folder), 1)

    def test_wal_and_shm_protected_on_each_open_while_not_private(self) -> None:
        state = self.root / "state"
        HubStore(state)  # 스키마를 먼저 만든다. 새 DB의 첫 연결에서는 PRAGMA 직후 -wal·-shm이 아직 없다
        self.fake.calls.clear()  # Windows에서는 준비 단계도 nt라 호출이 남는다
        self.fake.private.clear()
        self.fake.sticks = False  # 본인 전용으로 읽히지 않는 동안은 연결마다 다시 적용한다
        db = state / DB_NAME
        with nt_rules():
            HubStore(state)
            HubStore(state)
        self.assertEqual(self.fake.count(Path(f"{db}-wal")), 2)
        self.assertEqual(self.fake.count(Path(f"{db}-shm")), 2)
        self.assertEqual(self.fake.count(db), 2)
        self.assertEqual(self.fake.count(state), 0)  # 이미 있는 지정 폴더는 바꾸지 않는다

    def test_new_db_first_connection_wal_shm_protected(self) -> None:
        state = self.root / "state"
        with nt_rules():
            HubStore(state)  # 새 DB: -wal·-shm은 PRAGMA 뒤 스키마를 쓸 때 생긴다
        db = state / DB_NAME
        self.assertGreaterEqual(self.fake.count(Path(f"{db}-wal")), 1)
        self.assertGreaterEqual(self.fake.count(Path(f"{db}-shm")), 1)

    def test_existing_db_narrowed_on_open(self) -> None:
        state = self.root / "state"
        HubStore(state)  # 0.3.0 이하가 넓은 권한으로 만든 DB를 흉내 낸다
        self.fake.calls.clear()  # Windows에서는 준비 단계에서 이미 좁혀지므로 기록을 지운다
        self.fake.private.clear()  # 좁혀진 상태도 지워 넓은 DB로 되돌린다
        db = state / DB_NAME
        with nt_rules():
            HubStore(state)
        self.assertGreaterEqual(self.fake.count(db), 1)

    @posix_only
    def test_no_dacl_calls_on_posix_store_open(self) -> None:
        HubStore(self.root / "state").repos()
        self.assertEqual(self.fake.calls, [])

    def _profile_show(self, state: Path) -> tuple[int, str, str]:
        env = {
            "FORGE_LEDGER_PROFILES_FILE": str(self.root / "absent.yml"),
            "FORGE_LEDGER_STATE_DIR": str(state),
        }
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = cli.main(["--repo", str(self.root), "profile", "show"], env)
        return rc, out.getvalue(), err.getvalue()

    @posix_only
    def test_profile_show_unchanged_on_posix(self) -> None:
        state = self.root / "state"
        state.mkdir()
        rc, out, err = self._profile_show(state)
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(out.splitlines()[-1], f"상태 폴더: {state}")
        self.assertNotIn("경고", out)
        self.assertEqual(self.fake.calls, [])

    def test_profile_show_prints_warning_after_state_line(self) -> None:
        state = self.root / "state"
        notice = _WARNING.format(state)
        with patch("ledger.privacy.warning", return_value=notice) as warning:
            rc, out, _ = self._profile_show(state)
        self.assertEqual(rc, 0)
        self.assertEqual(out.splitlines()[-2:], [f"상태 폴더: {state}", notice])
        warning.assert_called_once_with(state)


@posix_only
class WindowsOnlyApiTests(unittest.TestCase):
    def test_windacl_rejects_non_windows(self) -> None:
        for call in (
            _windacl.current_user_sid,
            lambda: _windacl.set_private("x", is_dir=False),
            lambda: _windacl.is_private("x"),
        ):
            with self.assertRaisesRegex(OSError, "^Windows 전용$"):
                call()

    def test_nt_rules_without_fake_take_failure_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "new"
            with nt_rules():
                privacy.make_dir(folder, env={})
                os.close(privacy.open_file(folder / "f.json", os.O_CREAT | os.O_WRONLY))
                self.assertFalse(privacy.protect(folder, is_dir=True))
                self.assertEqual(privacy.warning(folder), _WARNING.format(folder))
            self.assertTrue((folder / "f.json").exists())


@windows_only
class WindowsDaclTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.sid = _windacl.current_user_sid()

    def _wide_dir(self, name: str) -> Path:
        folder = self.root / name
        os.mkdir(folder)  # 모드 없이 만들어 상위 폴더의 ACL을 물려받는다
        self.assertFalse(_windacl.is_private(str(folder)))
        return folder

    def test_dacl_private_after_apply(self) -> None:
        folder = self._wide_dir("d")
        target = folder / "f.txt"
        target.write_bytes(b"x")
        for path, is_dir in ((folder, True), (target, False)):
            _windacl.set_private(str(path), is_dir=is_dir)
            self.assertTrue(_windacl.is_private(str(path)))
            self.assertEqual(_windacl._dacl_state(str(path)), (True, [self.sid]))

    def test_owner_can_read_write_after_apply(self) -> None:
        folder = self.root / "new"
        privacy.make_dir(folder, env={})
        fd = privacy.open_file(folder / "f.json", os.O_CREAT | os.O_WRONLY)
        with os.fdopen(fd, "wb") as stream:
            stream.write(b"one")
        self.assertTrue(_windacl.is_private(str(folder / "f.json")))
        self.assertEqual((folder / "f.json").read_bytes(), b"one")
        (folder / "f.json").write_bytes(b"two")
        self.assertEqual((folder / "f.json").read_bytes(), b"two")
        (folder / "f.json").unlink()

    def test_child_file_inherits(self) -> None:
        folder = self.root / "new"
        privacy.make_dir(folder, env={})
        self.assertTrue(_windacl.is_private(str(folder)))
        child = folder / "child.txt"
        child.write_bytes(b"x")  # 플러그인이 좁히지 않은 새 파일
        self.assertEqual(_windacl._dacl_state(str(child)), (False, [self.sid]))

    def test_existing_specified_dir_unchanged_files_narrowed(self) -> None:
        folder = self._wide_dir("given")
        before = _windacl._dacl_state(str(folder))
        privacy.make_dir(folder, env={})
        self.assertEqual(_windacl._dacl_state(str(folder)), before)
        self.assertEqual(privacy.warning(folder), _WARNING.format(folder))
        os.close(privacy.open_file(folder / "f.json", os.O_CREAT | os.O_WRONLY))
        self.assertTrue(_windacl.is_private(str(folder / "f.json")))

    def test_wal_shm_private_in_wide_specified_dir(self) -> None:
        folder = self._wide_dir("given")
        store = HubStore(folder)
        with hubstore._open(store.path) as conn:
            conn.execute("SELECT 1").fetchone()
            for suffix in ("", "-wal", "-shm"):
                path = f"{store.path}{suffix}"
                self.assertTrue(Path(path).exists(), suffix)
                self.assertTrue(_windacl.is_private(path), suffix)


if __name__ == "__main__":
    unittest.main()
