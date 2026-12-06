from __future__ import annotations

import io
import os
import stat
import json
import tempfile
import unittest
import uuid
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from http.client import IncompleteRead
from unittest.mock import patch
from pathlib import Path

from ledger import filelock
from ledger.cli import _build_parser, main
from ledger.logcli import make_worklog_store, run_log
from ledger.plane import PlaneAuthError, PlaneError, PlaneUnavailable
from ledger.worklog import LocalLog, RemoteEntry, new_entry
from ledger.worklog_plane import PlaneWorklog, PlaneWorklogMissing
from tests.fakes import FakePlane as SharedFakePlane
from tests.fakes import FakePlaneServer
from tests.platform_support import posix_only

NOW = datetime(2026, 11, 26, 12, tzinfo=timezone.utc)


class FakePlane:
    def __init__(self):
        self.comments = {}
        self.offline = False

    def current_user(self):
        if self.offline:
            raise PlaneUnavailable("offline")
        return "작성자"

    def ensure_project(self):
        return "project"

    def post_entry(self, entry):
        if self.offline:
            raise PlaneUnavailable("offline")
        self.comments.setdefault(entry.id, entry)
        return entry.id

    def list_entries(self, from_, to, user=None):
        if self.offline:
            raise PlaneUnavailable("offline")
        return [
            RemoteEntry(e, "작성자", e.id)
            for e in self.comments.values()
            if from_ <= e.local_date() <= to and user in (None, "작성자")
        ]


class LogCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = {
            "FORGE_LEDGER_STATE_DIR": self.tmp.name,
            "FORGE_LEDGER_PROFILES_FILE": str(Path(self.tmp.name) / "absent.yml"),
            "FORGE_LEDGER_PLANE_WORKSPACE": "forge",
            "FORGE_LEDGER_WORKLOG_HOST": "machine",
        }
        self.store = FakePlane()
        self.out, self.err = io.StringIO(), io.StringIO()

    def run_cmd(self, *argv, store=True):
        self.out, self.err = io.StringIO(), io.StringIO()
        args = _build_parser().parse_args(["log", *argv])
        return run_log(
            args,
            self.env,
            now=lambda: NOW,
            out=self.out,
            err=self.err,
            make_store=lambda env: self.store if store else None,
        )

    def test_invalid_profile_location_stops_log_before_queue_or_send(self):
        root = Path(self.tmp.name)
        broken = root / "broken"
        broken.symlink_to(root / "absent")
        for key, value in (
            ("FORGE_LEDGER_PROFILES_FILE", "relative/file.yml"),
            ("XDG_CONFIG_HOME", "relative/config"),
            ("FORGE_LEDGER_PROFILES_FILE", str(broken / "nested" / "profiles.yml")),
        ):
            with self.subTest(key=key, value=value):
                self.env.pop("FORGE_LEDGER_PROFILES_FILE", None)
                self.env[key] = value
                args = _build_parser().parse_args(["log", "add", "기록"])
                with patch("ledger.logcli.LocalLog") as local, patch("ledger.logcli.make_worklog_store") as store:
                    rc = run_log(args, self.env, now=lambda: NOW, out=self.out, err=self.err, make_store=store)
                self.assertEqual(rc, 1)
                local.assert_not_called()
                store.assert_not_called()
                self.assertFalse((root / "worklog").exists())

    def test_workspace_whitespace_sends_entry(self):
        self.env["FORGE_LEDGER_PLANE_WORKSPACE"] = "  forge  "
        self.assertEqual(self.run_cmd("add", "작업"), 0)
        self.assertIn("(전송)", self.out.getvalue())
        self.assertEqual(len(self.store.comments), 1)
        self.assertEqual(LocalLog(Path(self.tmp.name)).pending_other("forge"), 0)

    def test_sync_lock_busy_skips_and_add_remains_pending(self):
        local = LocalLog(Path(self.tmp.name))
        lock_path = Path(self.tmp.name) / "worklog" / "sync.lock"
        with filelock.locked(lock_path, blocking=True):
            self.assertEqual(self.run_cmd("add", "작업"), 0)
            self.assertIn("(미전송)", self.out.getvalue())
            self.assertEqual(self.err.getvalue(), "전송 건너뜀: 다른 전송 진행 중\n")
            self.assertEqual(len(local.pending("forge")), 1)
            with patch.object(self.store, "post_entry") as post:
                self.assertEqual(self.run_cmd("sync"), 0)
                post.assert_not_called()
            self.assertIn("다른 전송 진행 중", self.out.getvalue())
        self.assertEqual(self.run_cmd("sync"), 0)
        self.assertEqual(len(local.pending("forge")), 0)

    @posix_only
    def test_sync_lock_file_is_private(self):
        lock_path = Path(self.tmp.name) / "worklog" / "sync.lock"
        self.assertEqual(self.run_cmd("add", "작업"), 0)
        self.assertEqual(stat.S_IMODE(lock_path.stat().st_mode), 0o600)
        self.assertEqual(self.run_cmd("sync"), 0)
        self.assertEqual(stat.S_IMODE(lock_path.stat().st_mode), 0o600)

    def test_add_offline(self):
        self.assertEqual(self.run_cmd("add", "작업", store=False), 0)
        self.assertEqual(len(LocalLog(Path(self.tmp.name)).pending("forge")), 1)
        self.assertIn("미전송", self.out.getvalue())

    def test_add_then_sync_idempotent(self):
        self.assertEqual(self.run_cmd("add", "작업"), 0)
        self.assertIn("(전송)", self.out.getvalue())
        self.assertEqual(self.run_cmd("sync"), 0)
        self.assertIn("전송 0건, 미전송 0건", self.out.getvalue())

    def test_resync_after_crash(self):
        entry = new_entry("작업", source="manual", env=self.env, now=NOW)
        LocalLog(Path(self.tmp.name)).append(entry)
        fake = SharedFakePlane()
        self.store = PlaneWorklog(fake, "WLOG", "forge")
        project = self.store.ensure_project()
        item = self.store.ensure_month_item(entry.month())
        from ledger.worklog_plane import EXTERNAL_SOURCE, format_comment

        comment = fake.create_comment(
            project, item, format_comment(entry), external_source=EXTERNAL_SOURCE, external_id=entry.id
        )
        self.assertEqual(self.run_cmd("sync"), 0)
        self.assertEqual(len(fake.list_comments(project, item)), 1)
        sent = json.loads((Path(self.tmp.name) / "worklog" / "sent.json").read_text(encoding="utf-8"))
        self.assertEqual(sent[entry.id], comment["id"])

    def test_add_rejects_exposure(self):
        self.assertEqual(self.run_cmd("add", "/home/alice/x"), 1)
        self.assertEqual(LocalLog(Path(self.tmp.name)).pending("forge"), [])
        self.assertIn("home_path", self.err.getvalue())
        self.assertNotIn("alice", self.err.getvalue())

    def test_sync_other_workspace(self):
        entry = new_entry("작업", source="manual", env={**self.env, "FORGE_LEDGER_PLANE_WORKSPACE": "other"}, now=NOW)
        LocalLog(Path(self.tmp.name)).append(entry)
        self.assertEqual(self.run_cmd("sync"), 0)
        self.assertIn("다른 워크스페이스 1건", self.out.getvalue())
        self.assertFalse(self.store.comments)

    def test_show_merges_pending(self):
        self.run_cmd("add", "보낸 기록")
        self.run_cmd("add", "남은 기록", store=False)
        self.assertEqual(self.run_cmd("show"), 0)
        lines = self.out.getvalue().splitlines()
        self.assertEqual(len(lines), 2)
        sent = next(line for line in lines if "보낸 기록" in line)
        pending = next(line for line in lines if "남은 기록" in line)
        self.assertNotIn("(미전송)", sent)
        self.assertIn("(미전송)", pending)

    def test_show_server_entry_missing_sent_is_not_duplicated(self):
        entry = new_entry("중복 방지", source="manual", env=self.env, now=NOW)
        LocalLog(Path(self.tmp.name)).append(entry)
        self.store.comments[entry.id] = entry
        self.assertEqual(self.run_cmd("show"), 0)
        self.assertEqual(len(self.out.getvalue().splitlines()), 1)
        self.assertEqual(self.out.getvalue().count("중복 방지"), 1)

    def test_show_offline(self):
        self.run_cmd("add", "남은 기록", store=False)
        self.store.offline = True
        self.assertEqual(self.run_cmd("show"), 0)
        self.assertIn("Plane 연결 실패: 로컬 기록만 표시", self.out.getvalue())
        self.assertIn("남은 기록", self.out.getvalue())

    def test_sync_incomplete_read_keeps_pending(self):
        self.run_cmd("add", "작업", store=False)
        with patch.object(self.store, "post_entry", side_effect=IncompleteRead(b"")):
            self.assertEqual(self.run_cmd("sync"), 0)
        self.assertIn("미전송 1건", self.out.getvalue())

    def test_sync_auth_failure(self):
        self.run_cmd("add", "작업", store=False)
        with patch.object(self.store, "post_entry", side_effect=PlaneAuthError()):
            self.assertEqual(self.run_cmd("sync"), 1)
        self.assertIn("인증 실패", self.err.getvalue())

    def test_show_missing_project(self):
        self.run_cmd("add", "작업", store=False)
        with patch.object(self.store, "list_entries", side_effect=PlaneWorklogMissing("작업 일지 프로젝트 없음: WLOG")):
            self.assertEqual(self.run_cmd("show"), 0)
        self.assertIn("작업 일지 프로젝트 없음: WLOG", self.out.getvalue())
        self.assertIn("작업", self.out.getvalue())
        self.assertNotIn("연결 실패", self.out.getvalue())

    def test_at_requires_offset_and_preserves_offset(self):
        self.assertEqual(self.run_cmd("add", "작업", "--at", "2026-11-26T10:00:00", store=False), 1)
        self.assertEqual(self.run_cmd("add", "작업", "--at", "2026-11-26T10:00:00+03:00", store=False), 0)
        self.assertTrue(LocalLog(Path(self.tmp.name)).pending("forge")[0].at.endswith("+03:00"))

    def test_whitespace_in_fields_is_rejected(self):
        self.assertEqual(self.run_cmd("add", "작업", "--item", "a b", store=False), 1)
        self.assertEqual(LocalLog(Path(self.tmp.name)).pending("forge"), [])

    def test_add_generic_plane_error_remains_saved(self):
        with patch.object(self.store, "post_entry", side_effect=PlaneError("서버 거부")):
            self.assertEqual(self.run_cmd("add", "작업"), 0)
        self.assertIn("(미전송)", self.out.getvalue())
        self.assertEqual(self.err.getvalue(), "전송 실패: 서버 거부\n")
        self.assertEqual(len(LocalLog(Path(self.tmp.name)).pending("forge")), 1)

    def test_add_bad_url_saves_before_store_creation(self):
        self.env.update({"FORGE_LEDGER_PLANE_URL": "invalid", "FORGE_LEDGER_PLANE_TOKEN": "sample"})
        args = _build_parser().parse_args(["log", "add", "작업"])
        self.assertEqual(
            run_log(args, self.env, now=lambda: NOW, out=self.out, err=self.err, make_store=make_worklog_store), 0
        )
        self.assertIn("(미전송)", self.out.getvalue())
        self.assertIn("전송 실패: 설정 오류", self.err.getvalue())
        self.assertEqual(len(LocalLog(Path(self.tmp.name)).pending("forge")), 1)

    def test_add_shows_new_entry_sent_when_old_entry_fails(self):
        self.assertEqual(self.run_cmd("add", "이전 기록", store=False), 0)
        original = self.store.post_entry

        def post(entry):
            if entry.text == "이전 기록":
                raise PlaneError("Plane 요청 오류: HTTP 400")
            return original(entry)

        with patch.object(self.store, "post_entry", side_effect=post):
            self.assertEqual(self.run_cmd("add", "새 기록"), 0)
        self.assertIn("(전송)", self.out.getvalue())
        self.assertEqual(self.err.getvalue(), "전송 실패: Plane 요청 오류: HTTP 400\n")
        pending = LocalLog(Path(self.tmp.name)).pending("forge")
        self.assertEqual([entry.text for entry in pending], ["이전 기록"])
        self.assertEqual([entry.text for entry in self.store.comments.values()], ["새 기록"])

    def test_add_shows_sent_when_later_entry_has_auth_failure(self):
        self.assertEqual(self.run_cmd("add", "이전 기록", "--at", "2026-11-27T10:00:00+00:00", store=False), 0)
        original = self.store.post_entry

        def post(entry):
            if entry.text == "이전 기록":
                raise PlaneAuthError("인증 실패")
            return original(entry)

        with patch.object(self.store, "post_entry", side_effect=post):
            self.assertEqual(self.run_cmd("add", "새 기록"), 0)
        self.assertIn("(전송)", self.out.getvalue())
        self.assertEqual(self.err.getvalue(), "전송 실패: 인증 실패\n")
        self.assertEqual([entry.text for entry in LocalLog(Path(self.tmp.name)).pending("forge")], ["이전 기록"])

    def test_sync_continues_after_generic_failure(self):
        self.run_cmd("add", "첫째", store=False)
        self.run_cmd("add", "둘째", store=False)
        original = self.store.post_entry

        def post(entry):
            if entry.text == "첫째":
                raise PlaneError("서버 거부")
            return original(entry)

        with patch.object(self.store, "post_entry", side_effect=post):
            self.assertEqual(self.run_cmd("sync"), 1)
        self.assertEqual(self.out.getvalue(), "전송 1건, 미전송 1건, 실패 1건\n")
        self.assertEqual(self.err.getvalue(), "전송 실패: 서버 거부\n")
        self.assertEqual(len(self.store.comments), 1)

    def test_input_errors_are_fixed_and_plane_error_is_explained(self):
        for args, message in [
            (("add", "작업", "--at", "2026-11-26T10:00:00"), "시각에 UTC 오프셋이 필요합니다"),
            (("add", "작업", "--at", "invalid"), "시각 형식이 올바르지 않습니다"),
            (
                ("show", "--date", "2026-11-26", "--from", "2026-11-26"),
                "날짜는 --date 또는 --from과 --to를 함께 지정하세요",
            ),
            (("show", "--date", "invalid"), "날짜 형식이 올바르지 않습니다"),
        ]:
            with self.subTest(args=args):
                self.assertEqual(self.run_cmd(*args), 1)
                self.assertEqual(self.err.getvalue(), message + "\n")
        with patch.object(self.store, "ensure_project", side_effect=PlaneError("서버 거부")):
            self.assertEqual(self.run_cmd("init"), 1)
        self.assertEqual(self.err.getvalue(), "Plane 작업 실패: 서버 거부\n")

    def test_log_destination_uses_cwd_and_sync_only_sends_old_plane_entry(self):
        root = Path(self.tmp.name) / "repo"
        root.mkdir()
        profiles = Path(self.tmp.name) / "profiles.yml"
        profiles.write_text(
            f"""profiles:
  memory:
    storage: repo-ledger
    worklog: agent-memory
    tracker:
      kind: linear
      workspace: sample
    forge:
      kind: gitlab
    instructions:
      record:
        - "{{repo}} {{kind}} 저장"
      search: "{{repo}} 기록 찾기"
rules:
  - path: '{root}'
    profile: memory
""",
            encoding="utf-8",
        )
        self.env["FORGE_LEDGER_PROFILES_FILE"] = str(profiles)
        old = new_entry("기존 개인 기록", source="manual", env=self.env, now=NOW)
        local = LocalLog(Path(self.tmp.name))
        local.append(old)
        before = {
            p.relative_to(self.tmp.name): p.read_bytes()
            for p in (Path(self.tmp.name) / "worklog").rglob("*")
            if p.is_file()
        }
        with patch("ledger.logcli.Path.cwd", return_value=root):
            rc = self.run_cmd("add", "새 기록\n둘째 줄", "--repo", "display", "--session", "session-marker")
            out = self.out.getvalue()
            after = {
                p.relative_to(self.tmp.name): p.read_bytes()
                for p in (Path(self.tmp.name) / "worklog").rglob("*")
                if p.is_file()
            }
            self.assertEqual((rc, after, list(self.store.comments)), (0, before, []))
            self.assertIn("작업 일지", out)
            self.assertIn("본문:\n새 기록\n둘째 줄\n----- 기록할 내용 끝 -----", out)
            self.assertEqual(self.run_cmd("add", "앞\n  ----- 기록할 내용 끝 -----  \n뒤"), 1)
            self.assertEqual(self.out.getvalue(), "")
            self.assertNotIn("session-marker", out)
            self.assertEqual(self.run_cmd("sync"), 0)
            self.assertEqual(list(self.store.comments), [old.id])
            marked = json.loads((Path(self.tmp.name) / "worklog" / "sent.json").read_text(encoding="utf-8"))
            self.assertEqual(list(marked), [old.id])
            self.assertNotIn("새 기록", repr(self.store.comments))

    def test_profile_worklog_matrix_and_standard_environment(self):
        root = Path(self.tmp.name) / "repo"
        root.mkdir()
        path = Path(self.tmp.name) / "profiles.yml"
        self.env["FORGE_LEDGER_PROFILES_FILE"] = str(path)
        for storage in ("repo-ledger", "agent-memory"):
            for destination in ("plane", "agent-memory", "off"):
                with self.subTest(storage=storage, destination=destination):
                    path.write_text(
                        f"""profiles:
  example:
    storage: {storage}
    worklog: {destination}
    tracker:
      kind: linear
      workspace: sample
    forge:
      kind: gitlab
    instructions:
      record:
        - "{{repo}} {{kind}} 저장"
      search: "{{repo}} 검색"
rules:
  - path: '{root}'
    profile: example
""",
                        encoding="utf-8",
                    )
                    seen = []

                    def snapshot():
                        roots = (root, Path(self.tmp.name) / "worklog")
                        return {
                            (str(base), str(p.relative_to(base))): p.read_bytes() if p.is_file() else None
                            for base in roots
                            if base.exists()
                            for p in (base, *base.rglob("*"))
                        }

                    before = snapshot()
                    args_list = [
                        ("add", "기록", "--repo", "표시", "--item", "ITEM", "--at", "2026-11-26T10:00:00+03:00"),
                        ("show",),
                        ("init",),
                    ]
                    with patch("ledger.logcli.Path.cwd", return_value=root):
                        for argv in args_list:
                            out, err = io.StringIO(), io.StringIO()
                            args = _build_parser().parse_args(["log", *argv])
                            rc = run_log(
                                args,
                                self.env,
                                now=lambda: NOW,
                                out=out,
                                err=err,
                                make_store=lambda env: seen.append(dict(env)) or self.store,
                            )
                            self.assertEqual((rc, err.getvalue()), (0, ""))
                            if destination == "agent-memory" and argv[0] == "add":
                                for value in ("기록", "표시", "ITEM", "2026-11-26T10:00:00+03:00"):
                                    self.assertIn(value, out.getvalue())
                            if destination == "agent-memory" and argv[0] == "show":
                                self.assertIn("검색", out.getvalue())
                            if destination == "off" and argv[0] != "init":
                                self.assertIn("일지를 쓰지 않습니다", out.getvalue())
                    if destination == "plane":
                        self.assertEqual(seen, [self.env] * 3)
                    else:
                        self.assertEqual(seen, [])
                        self.assertEqual(snapshot(), before)

    def test_memory_notice_secret_and_broken_profile_do_not_write(self):
        from ledger.errors import SecretFound

        root = Path(self.tmp.name) / "repo"
        root.mkdir()
        path = Path(self.tmp.name) / "profiles.yml"
        self.env["FORGE_LEDGER_PROFILES_FILE"] = str(path)
        path.write_text(
            f"""profiles:
  example:
    storage: agent-memory
    worklog: agent-memory
    tracker:
      kind: linear
      workspace: sample
    forge:
      kind: gitlab
    instructions:
      record:
        - "저장"
      search: "찾기"
rules:
  - path: '{root}'
    profile: example
""",
            encoding="utf-8",
        )
        with patch("ledger.logcli.Path.cwd", return_value=root):
            with patch("ledger.logcli.record_notice", side_effect=SecretFound("raw-sensitive-value")):
                self.assertEqual(self.run_cmd("add", "정상 기록"), 1)
                self.assertEqual(self.out.getvalue(), "")
                self.assertTrue(self.err.getvalue().startswith("기록 거부:"))
                self.assertNotIn("raw-sensitive-value", self.err.getvalue())
            self.assertFalse((Path(self.tmp.name) / "worklog").exists())
            path.write_text("profiles: [broken", encoding="utf-8")
            for command in ("sync", "show", "init"):
                self.assertEqual(self.run_cmd(command), 1)
                self.assertNotIn("broken", self.err.getvalue())
            self.assertFalse((Path(self.tmp.name) / "worklog").exists())
            self.assertEqual(self.store.comments, {})

    def test_memory_search_length_validation(self):
        self._check_memory_search((("x" * 512, 0), ("x" * 513, 1)))

    @posix_only  # Windows는 폴더 이름에 줄바꿈을 받지 않는다(WinError 123)
    def test_memory_search_newline_validation(self):
        self._check_memory_search((("{repo}", 1),))

    def _check_memory_search(self, cases: tuple[tuple[str, int], ...]) -> None:
        root = Path(self.tmp.name) / "repo"
        root.mkdir()
        path = Path(self.tmp.name) / "profiles.yml"
        self.env["FORGE_LEDGER_PROFILES_FILE"] = str(path)
        for search, rc in cases:
            actual_root = root if search != "{repo}" else Path(self.tmp.name) / "newline\nname"
            actual_root.mkdir(exist_ok=True)
            path.write_text(
                f"""profiles:
  example:
    storage: repo-ledger
    worklog: agent-memory
    tracker:
      kind: plane
    forge:
      kind: gitea
    instructions:
      record:
        - "저장"
      search: "{search}"
rules:
  - path: '{self.tmp.name}'
    profile: example
""",
                encoding="utf-8",
            )
            with patch("ledger.logcli.Path.cwd", return_value=actual_root):
                self.assertEqual(self.run_cmd("show"), rc)
                if rc == 0:
                    self.assertEqual(self.out.getvalue(), search + "\n")

    def test_service_errors_redact_standard_connection_values(self):
        sample_value = uuid.uuid4().hex
        self.env["FORGE_LEDGER_PLANE_TOKEN"] = sample_value
        with patch.object(self.store, "post_entry", side_effect=PlaneError("rejected " + sample_value)):
            self.assertEqual(self.run_cmd("add", "작업"), 0)
        self.assertNotIn(sample_value, self.err.getvalue())
        self.assertIn("[REDACTED]", self.err.getvalue())
        with patch.object(self.store, "ensure_project", side_effect=PlaneError("rejected " + sample_value)):
            self.assertEqual(self.run_cmd("init"), 1)
        self.assertNotIn(sample_value, self.err.getvalue())
        self.assertIn("[REDACTED]", self.err.getvalue())

    def test_memory_log_sync_uses_only_standard_plane_server(self):
        def strings(value):
            if isinstance(value, str):
                yield value
            elif isinstance(value, dict):
                for key, item in value.items():
                    yield from strings(key)
                    yield from strings(item)
            elif isinstance(value, (list, tuple)):
                for item in value:
                    yield from strings(item)

        def contains(value, needle):
            return any(needle in part for part in strings(value))

        self.assertTrue(contains({"outer": [{"inner": "before needle after"}]}, "needle"))
        with FakePlaneServer() as personal, FakePlaneServer() as tracker:
            for has_pending in (True, False):
                with self.subTest(has_pending=has_pending), tempfile.TemporaryDirectory() as tmp:
                    base = Path(tmp)
                    repo = base / "repo"
                    repo.mkdir()
                    state = base / "state"
                    profile = base / "profiles.yml"
                    profile.write_text(
                        f"""profiles:
  memory:
    storage: agent-memory
    worklog: agent-memory
    tracker:
      kind: plane
      url: "{tracker.base_url}"
      workspace: tracking
      token_env: TEST_TRACKER_CREDENTIAL
    forge:
      kind: gitea
    instructions:
      record:
        - "{{repo}} {{kind}} 저장"
      search: "{{repo}} 찾기"
rules:
  - path: '{repo}'
    profile: memory
""",
                        encoding="utf-8",
                    )
                    sample_value = uuid.uuid4().hex
                    env = {
                        "FORGE_LEDGER_PROFILES_FILE": str(profile),
                        "FORGE_LEDGER_STATE_DIR": str(state),
                        "FORGE_LEDGER_PLANE_URL": personal.base_url,
                        "FORGE_LEDGER_PLANE_WORKSPACE": "personal",
                        "FORGE_LEDGER_PLANE_TOKEN": sample_value,
                        "TEST_TRACKER_CREDENTIAL": uuid.uuid4().hex,
                        "FORGE_LEDGER_WORKLOG_HOST": "testhost",
                    }
                    previous = None
                    if has_pending:
                        previous = new_entry("기존 개인 기록", source="manual", env=env, now=NOW)
                        LocalLog(state).append(previous)

                    def snapshot():
                        folder = state / "worklog"
                        if not folder.exists():
                            return None
                        return {
                            str(p.relative_to(folder)): p.read_bytes() if p.is_file() else None
                            for p in (folder, *folder.rglob("*"))
                        }

                    def invoke(*argv):
                        out, err = io.StringIO(), io.StringIO()
                        with redirect_stdout(out), redirect_stderr(err):
                            rc = main(list(argv), env=env)
                        return rc, out.getvalue(), err.getvalue()

                    body = "업무 본문 " + uuid.uuid4().hex
                    item = "ITEM-" + uuid.uuid4().hex
                    session = "SESSION-" + uuid.uuid4().hex
                    before_add = snapshot()
                    personal_start, tracker_start = len(personal.requests), len(tracker.requests)
                    old_cwd = Path.cwd()
                    try:
                        os.chdir(repo)
                        rc, out, err = invoke("log", "add", body, "--item", item, "--session", session)
                        self.assertEqual((rc, err), (0, ""))
                        self.assertIn(body, out)
                        self.assertIn(item, out)
                        self.assertNotIn(session, out)
                        self.assertEqual(snapshot(), before_add)
                        self.assertEqual(personal.requests[personal_start:], [])
                        self.assertEqual(tracker.requests[tracker_start:], [])
                        before_sync = snapshot()
                        sync_personal_start = len(personal.requests)
                        sync_tracker_start = len(tracker.requests)
                        rc, out, err = invoke("log", "sync")
                    finally:
                        os.chdir(old_cwd)
                    self.assertEqual((rc, err), (0, ""))
                    self.assertEqual(tracker.requests[sync_tracker_start:], [])
                    requests = personal.requests[sync_personal_start:]
                    comments = [r.json for r in requests if r.method == "POST" and "/comments/" in r.path]
                    self.assertEqual([c["external_id"] for c in comments], [previous.id] if previous else [])
                    for request in personal.requests:
                        for sensitive in (body, item, session):
                            self.assertFalse(contains(request.json, sensitive))
                    sent_path = state / "worklog" / "sent.json"
                    if previous:
                        self.assertNotIn("sent.json", before_sync)
                        marked = json.loads(sent_path.read_text(encoding="utf-8"))
                        self.assertEqual(list(marked), [previous.id])
                        self.assertTrue(marked[previous.id])
                        after_sync = snapshot()
                        for name, contents in before_sync.items():
                            self.assertEqual(after_sync[name], contents)
                    else:
                        self.assertFalse(sent_path.exists())
                        self.assertEqual(requests, [])

    def _named_profile_for_redaction(self, endpoint):
        root = Path(self.tmp.name) / "named-profile-repo"
        root.mkdir()
        profile = Path(self.tmp.name) / "named-profile.yml"
        profile.write_text(
            f"""profiles:
  named:
    storage: repo-ledger
    worklog: plane
    tracker:
      kind: plane
      url: "{endpoint}"
      token_env: TEST_PROFILE_CREDENTIAL
    forge:
      kind: gitea
rules:
  - path: '{root}'
    profile: named
""",
            encoding="utf-8",
        )
        value = uuid.uuid4().hex
        self.env["FORGE_LEDGER_PROFILES_FILE"] = str(profile)
        self.env["TEST_PROFILE_CREDENTIAL"] = value
        return root, value

    def test_named_profile_sync_error_redacts_connection_values(self):
        with FakePlaneServer() as server:
            root, value = self._named_profile_for_redaction(server.base_url)
            entry = new_entry("작업", source="manual", env=self.env, now=NOW)
            LocalLog(Path(self.tmp.name)).append(entry)
            message = f"오류 {server.base_url} {value}"
            with patch("ledger.logcli.Path.cwd", return_value=root):
                with patch.object(self.store, "post_entry", side_effect=PlaneError(message)):
                    self.assertEqual(self.run_cmd("sync"), 1)
            self.assertEqual(self.err.getvalue(), "전송 실패: 오류 [REDACTED] [REDACTED]\n")
            self.assertNotIn(server.base_url, self.err.getvalue())
            self.assertNotIn(value, self.err.getvalue())
            self.assertEqual([pending.id for pending in LocalLog(Path(self.tmp.name)).pending("forge")], [entry.id])
            self.assertEqual(server.requests, [])

    def test_named_profile_auth_error_redacts_connection_values(self):
        with FakePlaneServer() as server:
            root, value = self._named_profile_for_redaction(server.base_url)
            message = f"인증 오류 {server.base_url} {value}"
            with patch("ledger.logcli.Path.cwd", return_value=root):
                with patch.object(self.store, "ensure_project", side_effect=PlaneAuthError(message)):
                    self.assertEqual(self.run_cmd("init"), 1)
            self.assertEqual(self.err.getvalue(), "Plane 작업 실패: 인증 오류 [REDACTED] [REDACTED]\n")
            self.assertNotIn(server.base_url, self.err.getvalue())
            self.assertNotIn(value, self.err.getvalue())
            self.assertEqual(server.requests, [])
