from __future__ import annotations

import contextlib
import io
import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Iterator
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Optional
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
REPO_TOP = ROOT.parent
_CI_DIR = str(ROOT / "ci")
if _CI_DIR not in sys.path:
    sys.path.insert(0, _CI_DIR)

import check_pr_trailers  # noqa: E402
from ledger import trailers  # noqa: E402
from ledger.cli import main as cli_main  # noqa: E402
from tests.fakes import FakePlaneServer  # noqa: E402
from tests.platform_support import child_env, home_env, make_executable, nt_rules, posix_only, state_env  # noqa: E402

_DOC_REF = "aB3kX9mP2q@5"
_DOC_REF_2 = "zY9wV8uT7s@12"
_FAKE_CRED = "plane_" + "api_" + "a" * 32
_FAKE_IPV4 = ".".join(("10", "20", "30", "40"))
_SCISSOR = "# ------------------------ >8 ------------------------"
_HOOKS_DIR = REPO_TOP / ".githooks"


def _git(
    repo: Path, *args: str, env: Optional[dict[str, str]] = None, check: bool = True
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        env=env,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if check and proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} 종료 {proc.returncode}: {proc.stderr.strip()}")
    return proc


def _clean_git_env(base_dir: Path, extra: Optional[dict[str, str]] = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and not k.startswith("FORGE_LEDGER_")}
    env.update(
        home_env(base_dir),
        XDG_CONFIG_HOME=str(base_dir / ".config"),
        APPDATA=str(base_dir / "AppData"),
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CEILING_DIRECTORIES=str(base_dir),
        PYTHONIOENCODING="utf-8",
        FORGE_LEDGER_PYTHON=sys.executable,
    )
    if extra:
        env.update(extra)
    return child_env(env)


def _write_profile(path: Path, *, tracker_url: str = "", forge_url: str = "") -> None:
    lines = [
        "profiles:",
        "  team:",
        "    storage: repo-ledger",
        "    worklog: off",
        "    tracker:",
        "      kind: plane",
    ]
    if tracker_url:
        lines.extend([f"      url: {tracker_url}", "      token_env: FORGE_LEDGER_PLANE_TOKEN"])
    lines.extend(["    forge:", "      kind: gitea"])
    if forge_url:
        lines.extend([f"      url: {forge_url}", "      token_env: FORGE_LEDGER_GITEA_TOKEN"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


@contextlib.contextmanager
def _inside(path: Path) -> Iterator[None]:
    before = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(before)


class _GitCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.env = _clean_git_env(self.tmp)
        _git(self.repo, "init", env=self.env)
        _git(self.repo, "config", "user.name", "tester", env=self.env)
        _git(self.repo, "config", "user.email", "tester@example.com", env=self.env)


class ParseTrailersTests(_GitCase):
    def test_valid_work_and_doc_trailers_via_git_parse(self) -> None:
        msg = f"기능 추가\n\n본문 설명\n\nWork: FL-12\nDoc: {_DOC_REF}\nDoc: {_DOC_REF_2}\n"
        parsed = trailers.parse_commit_trailers(msg, cwd=self.repo)
        self.assertEqual(parsed.works, ("FL-12",))
        self.assertEqual(parsed.docs, (_DOC_REF, _DOC_REF_2))
        self.assertEqual(parsed.errors, ())
        self.assertTrue(parsed.has_work_line)

    def test_ignores_prose_titles_middle_body_and_lowercase_keys(self) -> None:
        for msg in (
            "doc: update readme\n",
            "Doc: add usage section\n",
            "Work: refactor loop\n",
            "제목\n\nWork: in progress on parser\n\n다음 문단\n",
            f"제목\n\nwork: FL-12\ndoc: {_DOC_REF}\n",
        ):
            with self.subTest(msg=msg):
                parsed = trailers.parse_commit_trailers(msg, cwd=self.repo)
                self.assertEqual(parsed.works, ())
                self.assertEqual(parsed.docs, ())
                self.assertEqual(parsed.errors, ())

    def test_rejects_invalid_work_and_doc_in_last_paragraph_without_echoing_values(self) -> None:
        bad_url = "https://secret.example.invalid/doc/abc"
        msg = f"제목\n\nWork: fl-12\nWork: FL-0\nDoc: DOC-7@5\nDoc: {bad_url}\n"
        parsed = trailers.parse_commit_trailers(msg, cwd=self.repo)
        self.assertEqual(parsed.works, ())
        self.assertEqual(parsed.docs, ())
        self.assertEqual(len(parsed.errors), 4)
        for err in parsed.errors:
            self.assertNotIn("secret.example.invalid", err.reason)
            self.assertNotIn("DOC-7", err.reason)

    def test_comment_string_takes_precedence_over_comment_char_and_auto(self) -> None:
        self.assertEqual(trailers.git_comment_prefix(self.repo), "#")
        _git(self.repo, "config", "core.commentChar", "auto", env=self.env)
        self.assertEqual(trailers.git_comment_prefix(self.repo), "#")
        _git(self.repo, "config", "core.commentChar", ";", env=self.env)
        self.assertEqual(trailers.git_comment_prefix(self.repo), ";")
        _git(self.repo, "config", "core.commentString", "//", env=self.env)
        self.assertEqual(trailers.git_comment_prefix(self.repo), "//")


class ActiveWorkTests(_GitCase):
    def test_save_load_and_clear_only_when_code_matches(self) -> None:
        saved = trailers.save_active_work(self.repo, "FL-12", [_DOC_REF, _DOC_REF, _DOC_REF_2])
        self.assertTrue(saved.is_file())
        raw = json.loads(saved.read_text(encoding="utf-8"))
        self.assertEqual(set(raw.keys()), {"version", "code", "docs"})
        self.assertEqual(raw["code"], "FL-12")
        self.assertEqual(raw["docs"], [_DOC_REF, _DOC_REF_2])

        loaded = trailers.load_active_work(self.repo)
        self.assertEqual(loaded, trailers.ActiveWork("FL-12", (_DOC_REF, _DOC_REF_2)))

        self.assertFalse(trailers.clear_active_work(self.repo, "FL-99"))
        self.assertTrue(saved.is_file())

        self.assertTrue(trailers.clear_active_work(self.repo, "FL-12"))
        self.assertFalse(saved.exists())

    def test_normalizes_leading_zeros_and_allows_digit_starting_project_keys(self) -> None:
        trailers.save_active_work(self.repo, "FL-012", [_DOC_REF])
        self.assertEqual(trailers.load_active_work(self.repo), trailers.ActiveWork("FL-12", (_DOC_REF,)))
        self.assertTrue(trailers.clear_active_work(self.repo, "FL-0012"))
        self.assertIsNone(trailers.load_active_work(self.repo))

        trailers.save_active_work(self.repo, "2024-12")
        self.assertEqual(trailers.load_active_work(self.repo), trailers.ActiveWork("2024-12", ()))
        self.assertTrue(trailers.clear_active_work(self.repo, "2024-012"))
        self.assertIsNone(trailers.load_active_work(self.repo))

    def test_separate_active_work_per_git_worktree(self) -> None:
        (self.repo / "a.txt").write_text("init\n", encoding="utf-8")
        _git(self.repo, "add", "a.txt", env=self.env)
        _git(self.repo, "commit", "-m", "init", env=self.env)

        wt = self.tmp / "second wt"
        _git(self.repo, "worktree", "add", "-b", "side", str(wt), env=self.env)

        p1 = trailers.save_active_work(self.repo, "FL-1")
        p2 = trailers.save_active_work(wt, "FL-2", [_DOC_REF])
        self.assertNotEqual(p1.resolve(), p2.resolve())
        self.assertEqual(trailers.load_active_work(self.repo), trailers.ActiveWork("FL-1", ()))
        self.assertEqual(trailers.load_active_work(wt), trailers.ActiveWork("FL-2", (_DOC_REF,)))

    def test_rejects_invalid_code_or_doc_ref_and_non_git_dir(self) -> None:
        with self.assertRaises(trailers.ActiveWorkError):
            trailers.save_active_work(self.repo, "bad-code")
        with self.assertRaises(trailers.ActiveWorkError):
            trailers.save_active_work(self.repo, "FL-0")
        with self.assertRaises(trailers.ActiveWorkError):
            trailers.save_active_work(self.repo, "FL-1", ["https://host.example.invalid/doc"])

        outside = self.tmp / "not-a-repo"
        outside.mkdir()
        with mock.patch.dict(os.environ, self.env, clear=True):
            self.assertIsNone(trailers.active_work_path(outside))
            with self.assertRaises(trailers.ActiveWorkError):
                trailers.save_active_work(outside, "FL-1")
            with self.assertRaises(trailers.ActiveWorkError):
                trailers.clear_active_work(outside, "FL-1")

    def test_corrupt_active_work_returns_none(self) -> None:
        path = trailers.active_work_path(self.repo)
        assert path is not None
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not valid json", encoding="utf-8")
        self.assertIsNone(trailers.load_active_work(self.repo))


class WorkCliActiveWorkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = FakePlaneServer()
        self.addCleanup(self.server.close)
        self.server.projects["p1"] = {"id": "p1", "identifier": "FL", "name": "sample"}
        self.server.projects["p2"] = {"id": "p2", "identifier": "2024", "name": "numkey"}
        for pid in ("p1", "p2"):
            self.server.states[pid] = [
                {"id": f"state-{group}", "group": group}
                for group in ("backlog", "unstarted", "started", "completed", "cancelled")
            ]
        self.server.items["p1"] = {
            "i1": {"id": "i1", "sequence_id": 1, "assignees": [], "labels": [], "updated_at": "2026-11-23T00:00:00Z"},
            "i2": {"id": "i2", "sequence_id": 2, "assignees": [], "labels": [], "updated_at": "2026-11-23T00:00:00Z"},
            "i12": {
                "id": "i12",
                "sequence_id": 12,
                "assignees": [],
                "labels": [],
                "updated_at": "2026-11-23T00:00:00Z",
            },
        }
        self.server.items["p2"] = {
            "n12": {
                "id": "n12",
                "sequence_id": 12,
                "assignees": [],
                "labels": [],
                "updated_at": "2026-11-23T00:00:00Z",
            },
        }
        host = mock.patch("ledger.work.socket.gethostname", return_value="alpha.example.invalid")
        host.start()
        self.addCleanup(host.stop)

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "sample-app"
        self.repo.mkdir()
        self.env = {
            **state_env(self.tmp),
            "FORGE_LEDGER_PLANE_URL": self.server.base_url,
            "FORGE_LEDGER_PLANE_WORKSPACE": "forge",
            "FORGE_LEDGER_PLANE_TOKEN": _FAKE_CRED,
            "GIT_CEILING_DIRECTORIES": str(self.tmp),
            "GIT_CONFIG_NOSYSTEM": "1",
        }

    def _run_cli(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=False), redirect_stdout(out), redirect_stderr(err):
            rc = cli_main(["work", *args, "--repo", str(self.repo)], env=self.env)
        return rc, out.getvalue(), err.getvalue()

    def _init_git(self) -> None:
        _git(self.repo, "init", env=self.env)
        _git(self.repo, "config", "user.name", "tester", env=self.env)
        _git(self.repo, "config", "user.email", "tester@example.com", env=self.env)
        (self.repo / "f.txt").write_text("hi\n", encoding="utf-8")
        _git(self.repo, "add", "f.txt", env=self.env)
        _git(self.repo, "commit", "-m", "init", env=self.env)

    def test_start_saves_and_end_pause_clears(self) -> None:
        self._init_git()
        rc, out, err = self._run_cli("start", "FL-1")
        self.assertEqual(rc, 0, err)
        self.assertIn("착수: FL-1", out)
        self.assertEqual(trailers.load_active_work(self.repo), trailers.ActiveWork("FL-1", ()))

        rc, _, err = self._run_cli("end", "FL-1", "--pause")
        self.assertEqual(rc, 0, err)
        self.assertIsNone(trailers.load_active_work(self.repo))

    def test_start_normalizes_leading_zeros_and_digit_key(self) -> None:
        self._init_git()
        rc, _, err = self._run_cli("start", "FL-012")
        self.assertEqual(rc, 0, err)
        self.assertEqual(trailers.load_active_work(self.repo), trailers.ActiveWork("FL-12", ()))

        rc, _, err = self._run_cli("start", "2024-12")
        self.assertEqual(rc, 0, err)
        self.assertEqual(trailers.load_active_work(self.repo), trailers.ActiveWork("2024-12", ()))

    def test_end_done_clears_only_matching_active_work(self) -> None:
        self._init_git()
        rc, _, err = self._run_cli("start", "FL-1")
        self.assertEqual(rc, 0, err)
        trailers.save_active_work(self.repo, "FL-2", [_DOC_REF])
        rc, _, err = self._run_cli("end", "FL-1", "--done", "--result", "완료", "--unverified", "시험")
        self.assertEqual(rc, 0, err)
        self.assertEqual(trailers.load_active_work(self.repo), trailers.ActiveWork("FL-2", (_DOC_REF,)))

        rc, _, err = self._run_cli("start", "FL-2")
        self.assertEqual(rc, 0, err)
        rc, _, err = self._run_cli("end", "FL-2", "--done", "--result", "완료", "--unverified", "시험")
        self.assertEqual(rc, 0, err)
        self.assertIsNone(trailers.load_active_work(self.repo))

    def test_non_git_dir_warns_without_changing_work_result_or_exit_code(self) -> None:
        rc, out, err = self._run_cli("start", "FL-1")
        self.assertEqual(rc, 0, err)
        self.assertIn("착수: FL-1", out)
        self.assertIn("경고", err)

        rc, out, err = self._run_cli("end", "FL-1", "--pause")
        self.assertEqual(rc, 0, err)
        self.assertIn("종료", out)
        self.assertIn("경고", err)

    def test_save_failure_clears_previous_active_work_or_warns_if_removal_fails(self) -> None:
        self._init_git()
        trailers.save_active_work(self.repo, "FL-2")
        with mock.patch("ledger.trailers.save_active_work", side_effect=trailers.ActiveWorkError("디스크 오류")):
            rc, out, err = self._run_cli("start", "FL-1")
        self.assertEqual(rc, 0)
        self.assertIn("착수: FL-1", out)
        self.assertIn("경고", err)
        self.assertIsNone(trailers.load_active_work(self.repo))

        # 이전 작업 삭제도 실패하면 이전 작업이 남아 있을 수 있다고 경고한다.
        trailers.save_active_work(self.repo, "FL-2")
        with (
            mock.patch("ledger.trailers.save_active_work", side_effect=trailers.ActiveWorkError("디스크 오류")),
            mock.patch("ledger.trailers.remove_active_work", side_effect=trailers.ActiveWorkError("삭제 실패")),
        ):
            rc, out, err = self._run_cli("start", "FL-1")
        self.assertEqual(rc, 0)
        self.assertIn("이전 작업이 남아", err)
        self.assertEqual(trailers.load_active_work(self.repo), trailers.ActiveWork("FL-2", ()))


class PrepareCommitMsgTests(_GitCase):
    def test_inserts_work_and_docs_and_skips_when_work_exists(self) -> None:
        trailers.save_active_work(self.repo, "FL-12", [_DOC_REF])
        msg_file = self.repo / "MSG"
        msg_file.write_bytes("한글 제목\n".encode("utf-8"))

        added = trailers.prepare_commit_message(msg_file, "message", cwd=self.repo, env=self.env)
        self.assertEqual(added, "FL-12")
        self.assertEqual(msg_file.read_text(encoding="utf-8"), f"한글 제목\n\nWork: FL-12\nDoc: {_DOC_REF}\n")

        msg_file.write_bytes("제목\n\nWork: FL-99\n".encode("utf-8"))
        added2 = trailers.prepare_commit_message(msg_file, "message", cwd=self.repo, env=self.env)
        self.assertIsNone(added2)
        content = msg_file.read_text(encoding="utf-8")
        self.assertIn("Work: FL-99", content)
        self.assertNotIn("Work: FL-12", content)
        # N3: 다른 작업의 Work:가 이미 있으면 이 작업의 문서도 붙이지 않는다.
        self.assertNotIn(f"Doc: {_DOC_REF}", content)

        # 같은 작업의 Work:가 이미 있으면 빠진 Doc:만 더한다.
        msg_file.write_bytes("제목\n\nWork: FL-12\n".encode("utf-8"))
        self.assertIsNone(trailers.prepare_commit_message(msg_file, "message", cwd=self.repo, env=self.env))
        self.assertEqual(msg_file.read_text(encoding="utf-8"), f"제목\n\nWork: FL-12\nDoc: {_DOC_REF}\n")

    def test_hash_title_and_divider_keep_user_title_first_and_append_at_end(self) -> None:
        trailers.save_active_work(self.repo, "PROJ-7", [_DOC_REF])
        msg_file = self.repo / "MSG"
        env_m = {**self.env, "GIT_EDITOR": ":"}
        # N4: 비어 있지 않은 줄이 모두 주석 문자로 시작하면(--cleanup=strip이면 전부 지워진다) 넣지 않는다.
        msg_file.write_bytes("#12 수정\n".encode("utf-8"))
        self.assertIsNone(trailers.prepare_commit_message(msg_file, "message", cwd=self.repo, env=env_m))
        self.assertEqual(msg_file.read_text(encoding="utf-8"), "#12 수정\n")
        msg_file.write_bytes("#12 수정\n#13 참고\n\n".encode("utf-8"))
        self.assertIsNone(trailers.prepare_commit_message(msg_file, "message", cwd=self.repo, env=env_m))

        # 본문이 있는 `#12` 제목은 제목을 첫 줄로 두고 맨 끝에 넣는다.
        msg_file.write_bytes("#12 수정\n\n본문 설명\n".encode("utf-8"))
        added = trailers.prepare_commit_message(msg_file, "message", cwd=self.repo, env=env_m)
        self.assertEqual(added, "PROJ-7")
        text = msg_file.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("#12 수정\n\n본문 설명\n\nWork: PROJ-7\n"))

        # 본문에 `---` 줄이 있어도 --no-divider로 맨 끝에 붙는다.
        msg_file.write_bytes("제목\n\n앞부분\n---\n뒷부분\n".encode("utf-8"))
        trailers.prepare_commit_message(msg_file, "message", cwd=self.repo, env=env_m)
        div_text = msg_file.read_text(encoding="utf-8")
        self.assertTrue(div_text.endswith(f"뒷부분\n\nWork: PROJ-7\nDoc: {_DOC_REF}\n"))
        parsed = trailers.parse_commit_trailers(div_text, cwd=self.repo)
        self.assertEqual(parsed.works, ("PROJ-7",))

    def test_git_revert_lines_are_skipped_but_prose_is_not(self) -> None:
        trailers.save_active_work(self.repo, "FL-12", [_DOC_REF])
        msg_file = self.repo / "MSG"
        sha40 = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
        sha64 = sha40 + "0123456789abcdef0123456789abcdef"[:24]
        for text in (
            f'Revert "동료 커밋"\n\nThis reverts commit {sha40}.\n',
            f"b4c7382 (동료 커밋, 2026-12-11)\n\nThis reverts commit {sha40}.\n",
            f"Revert merge\n\nThis reverts commit {sha40}, reversing\nchanges made to {sha40}.\n",
            f'Revert "sha256"\n\nThis reverts commit {sha64}.\n',
            '# *** SAY WHY WE ARE REVERTING ON THE TITLE LINE ***\n\nThis reverts commit a4608d1 (Revert "동료", 2026-12-12).\n',
        ):
            with self.subTest(text=text):
                msg_file.write_bytes(text.encode("utf-8"))
                self.assertIsNone(trailers.prepare_commit_message(msg_file, "message", cwd=self.repo, env=self.env))
                self.assertEqual(msg_file.read_text(encoding="utf-8"), text)
        # 평범한 문장이나 sha 형식이 아닌 값은 되돌리기 문구로 보지 않는다.
        for text in (
            "제목\n\nThis reverts commit the earlier approach.\n",
            "제목\n\nThis reverts commit abc1234.\n",
            "제목\n\nThis reverts commit abc1234 (see ticket).\n",
            f"제목\n\nsee: This reverts commit {sha40}.\n",
        ):
            with self.subTest(text=text):
                msg_file.write_bytes(text.encode("utf-8"))
                self.assertEqual(
                    trailers.prepare_commit_message(msg_file, "message", cwd=self.repo, env=self.env), "FL-12"
                )

    def test_interactive_empty_template_and_crlf_and_stderr_notice(self) -> None:
        trailers.save_active_work(self.repo, "FL-5", [_DOC_REF])
        msg_file = self.repo / "COMMIT_EDITMSG"
        msg_file.write_bytes("\r\n# Please enter the commit message\r\n".encode("utf-8"))

        err = io.StringIO()
        with redirect_stderr(err):
            rc = trailers.run_prepare_commit_msg([str(msg_file)], cwd=self.repo, env=self.env)
        self.assertEqual(rc, 0)
        self.assertIn("Work: FL-5 자동 추가", err.getvalue())
        self.assertIn("ledger work start", err.getvalue())
        raw = msg_file.read_bytes()
        self.assertIn(b"\r\n", raw)
        text = raw.decode("utf-8").replace("\r\n", "\n")
        self.assertTrue(text.startswith(f"\n\nWork: FL-5\nDoc: {_DOC_REF}\n\n# Please enter"))

    def test_skips_merge_amend_fixup_and_git_operations(self) -> None:
        trailers.save_active_work(self.repo, "FL-12", [_DOC_REF])
        msg_file = self.repo / "MSG"
        original = "Merge branch 'feat'\n"
        msg_file.write_text(original, encoding="utf-8")
        self.assertIsNone(trailers.prepare_commit_message(msg_file, "merge", cwd=self.repo, env=self.env))
        self.assertIsNone(trailers.prepare_commit_message(msg_file, "commit", cwd=self.repo, env=self.env))

        msg_file.write_text("fixup! old commit\n", encoding="utf-8")
        self.assertIsNone(trailers.prepare_commit_message(msg_file, "message", cwd=self.repo, env=self.env))

        # rebase-merge, rebase-apply, CHERRY_PICK_HEAD, REVERT_HEAD, sequencer 존재 시 건너뛴다.
        for op_name in ("rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD", "REVERT_HEAD", "sequencer"):
            with self.subTest(op_name=op_name):
                marker = self.repo / ".git" / op_name
                marker.write_text("x\n", encoding="utf-8")
                try:
                    msg_file.write_text("옛 커밋\n", encoding="utf-8")
                    self.assertIsNone(trailers.prepare_commit_message(msg_file, "message", cwd=self.repo, env=self.env))
                    self.assertEqual(msg_file.read_text(encoding="utf-8"), "옛 커밋\n")
                finally:
                    marker.unlink(missing_ok=True)

    def test_any_failure_never_blocks_commit(self) -> None:
        bad_file = self.repo / "binary-msg"
        bad_file.write_bytes(b"\xff\xfe\x00")
        trailers.save_active_work(self.repo, "FL-12")
        self.assertEqual(trailers.run_prepare_commit_msg([str(bad_file), "message"], cwd=self.repo, env=self.env), 0)
        self.assertEqual(trailers.run_prepare_commit_msg([str(self.repo / "missing")], cwd=self.repo, env=self.env), 0)
        self.assertEqual(trailers.run_prepare_commit_msg([], cwd=self.repo, env=self.env), 0)


class CommitMsgCheckTests(_GitCase):
    def _run_hook(self, text: str, env: Optional[dict[str, str]] = None) -> tuple[int, str, str]:
        msg_file = self.repo / "COMMIT_MSG"
        msg_file.write_text(text, encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = trailers.run_commit_msg([str(msg_file)], env=self.env if env is None else env, cwd=self.repo)
        return rc, out.getvalue(), err.getvalue()

    def test_missing_work_warns_only_and_allows_commit(self) -> None:
        rc, _, err = self._run_hook("작업 번호 없는 커밋\n")
        self.assertEqual(rc, 0, err)
        self.assertIn("경고", err)

    def test_empty_title_with_only_trailers_blocks(self) -> None:
        msg = f"\n\nWork: PROJ-7\nDoc: {_DOC_REF}\n\n# Please enter the commit message\n"
        rc, _, err = self._run_hook(msg)
        self.assertEqual(rc, 1)
        self.assertIn("제목이 없어 커밋을 취소함", err)

    def test_prose_doc_and_work_sentences_pass_while_bad_last_paragraph_blocks(self) -> None:
        for ok_msg in (
            "doc: update readme\n\nWork: FL-1\n",
            "Doc: add usage section\n\nWork: FL-1\n",
            "Work: refactor loop\n\nWork: FL-1\n",
            "제목\n\nWork: in progress on parser\n\nWork: FL-1\n",
        ):
            with self.subTest(ok_msg=ok_msg):
                rc, _, err = self._run_hook(ok_msg)
                self.assertEqual(rc, 0, err)

        bad_doc = "https://private.example.invalid/doc/123"
        rc, _, err = self._run_hook(f"제목\n\nWork: bad\nDoc: {bad_doc}\n")
        self.assertEqual(rc, 1)
        self.assertIn("Work:", err)
        self.assertIn("Doc:", err)
        self.assertNotIn("private.example.invalid", err)

    def test_m_hash_line_and_below_scissor_block_exposure_and_host(self) -> None:
        profile_path = self.tmp / "profiles.yml"
        _write_profile(profile_path, tracker_url="https://internal-wiki.example.invalid")
        env_m = {**self.env, "FORGE_LEDGER_PROFILES_FILE": str(profile_path), "GIT_EDITOR": ":"}

        for cleanup in ("default", "strip", "whitespace", "verbatim", "scissors"):
            with self.subTest(cleanup=cleanup):
                _git(self.repo, "config", "commit.cleanup", cleanup, env=self.env)
                msg = f"subject\n\n# server {_FAKE_IPV4} at internal-wiki.example.invalid\n\nWork: FL-1\n"
                rc, _, err = self._run_hook(msg, env=env_m)
                self.assertEqual(rc, 1)
                self.assertIn("ipv4", err)
                self.assertIn("설정된 서버 호스트", err)
                self.assertNotIn(_FAKE_IPV4, err)
                self.assertNotIn("internal-wiki.example.invalid", err)

        # GIT_EDITOR=: 에서는 가위선 아래도 최종 메시지에 남으므로 막는다.
        msg_scissor = f"subject\n\nWork: FL-1\n{_SCISSOR}\n{_FAKE_CRED}\n"
        rc_sc, _, err_sc = self._run_hook(msg_scissor, env=env_m)
        self.assertEqual(rc_sc, 1)
        self.assertIn("plane_token", err_sc)
        self.assertNotIn(_FAKE_CRED, err_sc)

    def test_editor_comment_lines_by_cleanup_and_ignore_below_scissor(self) -> None:
        profile_path = self.tmp / "profiles.yml"
        _write_profile(profile_path, tracker_url="https://plane-int.example.invalid")
        env_ed = {**self.env, "FORGE_LEDGER_PROFILES_FILE": str(profile_path), "GIT_EDITOR": "true"}

        # 편집기 + 기본/strip: 주석 줄은 경고만 하고 막지 않으며, 가위선 아래는 검사하지 않는다.
        for cleanup in ("default", "strip"):
            with self.subTest(warn_cleanup=cleanup):
                _git(self.repo, "config", "commit.cleanup", cleanup, env=self.env)
                msg = (
                    "정상 커밋\n\nWork: FL-7\n"
                    f"# {_FAKE_CRED} plane-int.example.invalid\n"
                    f"{_SCISSOR}\n"
                    f"+{_FAKE_IPV4}\n"
                )
                rc, _, err = self._run_hook(msg, env=env_ed)
                self.assertEqual(rc, 0, err)
                self.assertIn("경고: commit-msg:4:", err)
                self.assertNotIn("ipv4", err)
                self.assertNotIn(_FAKE_CRED, err)
                self.assertNotIn("plane-int.example.invalid", err)

        # 편집기 + whitespace/verbatim/scissors: 주석 줄은 막고, 가위선 아래는 검사하지 않는다.
        for cleanup in ("whitespace", "verbatim", "scissors"):
            with self.subTest(block_cleanup=cleanup):
                _git(self.repo, "config", "commit.cleanup", cleanup, env=self.env)
                msg_block = f"정상 커밋\n\nWork: FL-7\n# {_FAKE_IPV4}\n{_SCISSOR}\n+{_FAKE_CRED}\n"
                rc, _, err = self._run_hook(msg_block, env=env_ed)
                self.assertEqual(rc, 1)
                self.assertIn("ipv4", err)
                self.assertNotIn("plane_token", err)

                msg_clean = f"정상 커밋\n\nWork: FL-7\n{_SCISSOR}\n+{_FAKE_CRED}\n"
                rc_ok, _, err_ok = self._run_hook(msg_clean, env=env_ed)
                self.assertEqual(rc_ok, 0, err_ok)

    def test_public_and_localhost_hosts_are_not_blocked_and_skip_warns(self) -> None:
        profile_path = self.tmp / "profiles.yml"
        _write_profile(profile_path, tracker_url="http://localhost:3000", forge_url="https://github.com")
        env = {
            **self.env,
            "FORGE_LEDGER_PROFILES_FILE": str(profile_path),
            "FORGE_LEDGER_GITLAB_URL": "https://gitlab.com",
        }
        rc, _, err = self._run_hook("localhost와 github.com과 gitlab.com 참고\n\nWork: FL-1\n", env=env)
        self.assertEqual(rc, 0, err)
        self.assertIn("서버 주소 검사를 건너뜀", err)

    def test_missing_explicit_profile_or_no_hosts_warns_without_blocking(self) -> None:
        env_missing = {**self.env, "FORGE_LEDGER_PROFILES_FILE": str(self.tmp / "does-not-exist.yml")}
        rc, _, err = self._run_hook("일반 커밋\n\nWork: FL-1\n", env=env_missing)
        self.assertEqual(rc, 0, err)
        self.assertIn("서버 주소 검사를 건너뜀", err)

        rc2, _, err2 = self._run_hook("일반 커밋\n\nWork: FL-1\n", env=self.env)
        self.assertEqual(rc2, 0, err2)
        self.assertIn("서버 주소 검사를 건너뜀", err2)

    def test_unreadable_or_invalid_profile_and_git_failure_block(self) -> None:
        profile_path = self.tmp / "bad-profiles.yml"
        profile_path.write_text("profiles:\n  broken: [unclosed\n", encoding="utf-8")
        env = {**self.env, "FORGE_LEDGER_PROFILES_FILE": str(profile_path)}
        rc, _, err = self._run_hook("정상 메시지\n\nWork: FL-1\n", env=env)
        self.assertEqual(rc, 1)
        self.assertIn("프로필", err)

        with mock.patch("ledger.trailers._run_git", side_effect=OSError("git not found")):
            rc_git, _, err_git = self._run_hook("정상 메시지\n\nWork: FL-1\n")
        self.assertEqual(rc_git, 1)
        self.assertIn("트레일러 검사 실패", err_git)

    @posix_only
    def test_unreadable_profile_permission_blocks(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root can read files without permission")
        profile_path = self.tmp / "locked-profiles.yml"
        _write_profile(profile_path, tracker_url="https://plane.example.invalid")
        profile_path.chmod(0)
        self.addCleanup(profile_path.chmod, 0o600)
        env = {**self.env, "FORGE_LEDGER_PROFILES_FILE": str(profile_path)}
        rc, _, err = self._run_hook("정상 메시지\n\nWork: FL-1\n", env=env)
        self.assertEqual(rc, 1)
        self.assertIn("프로필", err)


class RealGitHooksIntegrationTests(unittest.TestCase):
    """실제 임시 git 저장소에서 `.githooks/prepare-commit-msg`·`commit-msg`로 커밋한다."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "my repo with spaces"
        self.repo.mkdir()
        hooks = self.tmp / "hooks dir"
        hooks.mkdir()
        for name in ("prepare-commit-msg", "commit-msg"):
            dst = hooks / name
            dst.write_bytes((_HOOKS_DIR / name).read_bytes())
            make_executable(dst)
        self.env = _clean_git_env(self.tmp, {"FORGE_LEDGER_PLUGIN_ROOT": str(ROOT / "plugins" / "forge-ledger")})
        _git(self.repo, "init", env=self.env)
        _git(self.repo, "config", "user.name", "tester", env=self.env)
        _git(self.repo, "config", "user.email", "tester@example.com", env=self.env)
        _git(self.repo, "config", "core.hooksPath", str(hooks), env=self.env)

    def _commit_file(
        self, filename: str, content: str, *commit_args: str, env: Optional[dict[str, str]] = None
    ) -> subprocess.CompletedProcess[str]:
        target = self.repo / filename
        target.write_text(content, encoding="utf-8")
        _git(self.repo, "add", filename, env=self.env if env is None else env)
        return _git(self.repo, "commit", *commit_args, env=self.env if env is None else env, check=False)

    def test_m_korean_hash_title_divider_and_space_path(self) -> None:
        trailers.save_active_work(self.repo, "FL-12", [_DOC_REF])
        proc = self._commit_file("a.txt", "hello\n", "-m", "한글 커밋 메시지 제목")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Work: FL-12 자동 추가", proc.stderr)
        body = _git(self.repo, "log", "-1", "--format=%B", env=self.env).stdout
        self.assertIn("한글 커밋 메시지 제목", body)
        self.assertIn("Work: FL-12", body)
        self.assertIn(f"Doc: {_DOC_REF}", body)

        # N4: `#12 수정` 한 줄짜리 커밋은 제목을 유지하고 번호를 넣지 않는다.
        proc_hash = self._commit_file("hash.txt", "h\n", "-m", "#12 수정")
        self.assertEqual(proc_hash.returncode, 0, proc_hash.stderr)
        subject = _git(self.repo, "log", "-1", "--format=%s", env=self.env).stdout.strip()
        self.assertEqual(subject, "#12 수정")
        self.assertNotIn("Work:", _git(self.repo, "log", "-1", "--format=%B", env=self.env).stdout)

        # N4: 명령줄 --cleanup=strip이면 git이 한 줄을 지워 빈 메시지가 되므로 커밋이 취소된다(Work가 제목이 되지 않는다).
        head_before = _git(self.repo, "rev-parse", "HEAD", env=self.env).stdout.strip()
        proc_strip = self._commit_file("strip.txt", "s\n", "--cleanup=strip", "-m", "#12 수정")
        self.assertNotEqual(proc_strip.returncode, 0)
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD", env=self.env).stdout.strip(), head_before)
        _git(self.repo, "reset", "-q", "HEAD", "strip.txt", env=self.env)

        # N4: 본문이 있는 `#12` 제목은 제목이 첫 줄로 유지되고 트레일러가 맨 끝에 붙는다.
        proc_body = self._commit_file("body.txt", "b\n", "-m", "#12 수정\n\n본문 설명")
        self.assertEqual(proc_body.returncode, 0, proc_body.stderr)
        self.assertEqual(_git(self.repo, "log", "-1", "--format=%s", env=self.env).stdout.strip(), "#12 수정")
        work_body = _git(self.repo, "log", "-1", "--format=%(trailers:key=Work,valueonly)", env=self.env).stdout
        self.assertEqual(work_body.strip(), "FL-12")

        # N3: 다른 작업의 Work:가 있으면 이 작업의 Doc:도 붙지 않는다. 같은 작업이면 빠진 Doc:만 붙는다.
        proc_other = self._commit_file("other.txt", "o\n", "-m", "다른 작업\n\nWork: OTHER-3")
        self.assertEqual(proc_other.returncode, 0, proc_other.stderr)
        other_body = _git(self.repo, "log", "-1", "--format=%B", env=self.env).stdout
        self.assertIn("Work: OTHER-3", other_body)
        self.assertNotIn("Work: FL-12", other_body)
        self.assertNotIn("Doc:", other_body)
        proc_same = self._commit_file("same.txt", "x\n", "-m", "같은 작업\n\nWork: FL-12")
        self.assertEqual(proc_same.returncode, 0, proc_same.stderr)
        self.assertIn(f"Doc: {_DOC_REF}", _git(self.repo, "log", "-1", "--format=%B", env=self.env).stdout)

        # 본문에 `---` 줄이 있어도 트레일러가 맨 끝에 붙어 git이 트레일러로 인정한다.
        proc_div = self._commit_file("div.txt", "d\n", "-m", "분리선 테스트\n\n앞\n---\n뒤")
        self.assertEqual(proc_div.returncode, 0, proc_div.stderr)
        work_trailer = _git(self.repo, "log", "-1", "--format=%(trailers:key=Work,valueonly)", env=self.env).stdout
        self.assertEqual(work_trailer.strip(), "FL-12")

    def test_interactive_normal_commit_and_empty_editor_abort(self) -> None:
        trailers.save_active_work(self.repo, "FL-20", [_DOC_REF])
        editor = self.tmp / "write_subject.py"
        editor.write_text(
            "import sys\n"
            "from pathlib import Path\n"
            "p = Path(sys.argv[1])\n"
            "text = p.read_text(encoding='utf-8')\n"
            "p.write_text('일반 편집기 한글 커밋' + text, encoding='utf-8')\n",
            encoding="utf-8",
        )
        editor_cmd = f'"{Path(sys.executable).as_posix()}" "{editor.as_posix()}"'
        proc = self._commit_file("b.txt", "data\n", env={**self.env, "GIT_EDITOR": editor_cmd})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        body = _git(self.repo, "log", "-1", "--format=%B", env=self.env).stdout
        self.assertIn("일반 편집기 한글 커밋", body)
        self.assertIn("Work: FL-20", body)

        # 편집기를 빈 채로 닫으면 제목 없음으로 커밋이 취소된다.
        proc_empty = self._commit_file("empty.txt", "e\n", env={**self.env, "GIT_EDITOR": "true"})
        self.assertNotEqual(proc_empty.returncode, 0)
        self.assertIn("제목이 없어 커밋을 취소함", proc_empty.stderr)

    def test_merge_amend_rebase_cherry_pick_revert_and_fixup_do_not_inject(self) -> None:
        p1 = self._commit_file("base.txt", "base\n", "-m", "초기 커밋\n\nWork: FL-1")
        self.assertEqual(p1.returncode, 0, p1.stderr)
        default_branch = _git(self.repo, "rev-parse", "--abbrev-ref", "HEAD", env=self.env).stdout.strip()

        _git(self.repo, "checkout", "-b", "topic", env=self.env)
        p_old = self._commit_file("topic.txt", "t\n", "-m", "동료 커밋")
        self.assertEqual(p_old.returncode, 0, p_old.stderr)
        topic_sha = _git(self.repo, "rev-parse", "HEAD", env=self.env).stdout.strip()

        _git(self.repo, "checkout", default_branch, env=self.env)
        _git(self.repo, "checkout", "-b", "rb-topic", env=self.env)
        p_rb = self._commit_file("rb.txt", "r\n", "-m", "리베이스할 동료 커밋")
        self.assertEqual(p_rb.returncode, 0, p_rb.stderr)

        _git(self.repo, "checkout", default_branch, env=self.env)
        p_main = self._commit_file("main.txt", "m\n", "-m", "메인 커밋\n\nWork: FL-2")
        self.assertEqual(p_main.returncode, 0, p_main.stderr)

        # 활성 작업 설정 후 amend, merge, cherry-pick, revert, rebase, --fixup 모두 주입하지 않는다.
        trailers.save_active_work(self.repo, "FL-99", [_DOC_REF])

        amend = _git(self.repo, "commit", "--amend", "--no-edit", env=self.env, check=False)
        self.assertEqual(amend.returncode, 0, amend.stderr)
        self.assertNotIn("Work: FL-99", _git(self.repo, "log", "-1", "--format=%B", env=self.env).stdout)

        cp = _git(self.repo, "cherry-pick", topic_sha, env=self.env, check=False)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertNotIn("Work: FL-99", _git(self.repo, "log", "-1", "--format=%B", env=self.env).stdout)

        rv = _git(self.repo, "revert", "--no-edit", "HEAD", env=self.env, check=False)
        self.assertEqual(rv.returncode, 0, rv.stderr)
        rv_message = _git(self.repo, "log", "-1", "--format=%B", env=self.env).stdout
        self.assertIn("This reverts commit", rv_message)
        self.assertNotIn("Work: FL-99", rv_message)

        # N1: `--reference` 문구의 되돌리기 커밋에도 번호를 넣지 않는다(git이 지원하지 않으면 건너뛴다).
        rv_ref = _git(self.repo, "revert", "--no-edit", "--reference", "HEAD", env=self.env, check=False)
        if "unknown option" not in rv_ref.stderr and "usage:" not in rv_ref.stderr:
            self.assertEqual(rv_ref.returncode, 0, rv_ref.stderr)
            ref_message = _git(self.repo, "log", "-1", "--format=%B", env=self.env).stdout
            self.assertIn("This reverts commit", ref_message)
            self.assertNotIn("Work: FL-99", ref_message)

        fx = self._commit_file("fix.txt", "fx\n", "--fixup=HEAD")
        self.assertEqual(fx.returncode, 0, fx.stderr)
        self.assertNotIn("Work: FL-99", _git(self.repo, "log", "-1", "--format=%B", env=self.env).stdout)

        _git(self.repo, "checkout", "rb-topic", env=self.env)
        rb = _git(self.repo, "rebase", default_branch, env=self.env, check=False)
        self.assertEqual(rb.returncode, 0, rb.stderr)
        self.assertNotIn("Work: FL-99", _git(self.repo, "log", "-1", "--format=%B", env=self.env).stdout)

        _git(self.repo, "checkout", default_branch, env=self.env)
        _git(self.repo, "checkout", "-b", "side2", env=self.env)
        self._commit_file("s2.txt", "s2\n", "-m", "사이드2\n\nWork: FL-3")
        _git(self.repo, "checkout", default_branch, env=self.env)
        self._commit_file("m2.txt", "m2\n", "-m", "메인2\n\nWork: FL-4")
        mg = _git(self.repo, "merge", "--no-ff", "side2", "-m", "Merge side2", env=self.env, check=False)
        self.assertEqual(mg.returncode, 0, mg.stderr)
        self.assertNotIn("Work: FL-99", _git(self.repo, "log", "-1", "--format=%B", env=self.env).stdout)

    def test_m_hash_exposure_host_blocked_and_prose_allowed(self) -> None:
        profile_path = self.tmp / "profiles.yml"
        _write_profile(profile_path, tracker_url="https://secret-plane.example.invalid")
        env = {**self.env, "FORGE_LEDGER_PROFILES_FILE": str(profile_path)}

        proc = self._commit_file(
            "s.txt",
            "x\n",
            "-m",
            f"제목\n\n# {_FAKE_IPV4} secret-plane.example.invalid\n\nWork: FL-1",
            env=env,
        )
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("설정된 서버 호스트", proc.stderr)
        self.assertIn("ipv4", proc.stderr)
        self.assertNotIn("secret-plane.example.invalid", proc.stderr)
        self.assertNotIn(_FAKE_IPV4, proc.stderr)

        # 일반 문장 doc: 제목은 허용되고 마지막 문단의 틀린 Work:는 차단된다.
        ok = self._commit_file("doc.txt", "d\n", "-m", "doc: update readme", env=env)
        self.assertEqual(ok.returncode, 0, ok.stderr)

        bad = self._commit_file("bad.txt", "b\n", "-m", "제목\n\nWork: bad-code", env=env)
        self.assertEqual(bad.returncode, 1, bad.stderr)
        self.assertIn("Work:", bad.stderr)

    def test_prepare_commit_msg_skips_python_when_no_active_work(self) -> None:
        # 활성 작업 파일이 없으면 prepare-commit-msg가 py.sh(파이썬)를 아예 띄우지 않는다.
        fake_plugin = self.tmp / "fake-plugin"
        marker = self.tmp / "py-was-called"
        py_sh = fake_plugin / "scripts" / "py.sh"
        py_sh.parent.mkdir(parents=True)
        py_sh.write_bytes(f'#!/bin/sh\necho ran > "{marker.as_posix()}"\nexit 0\n'.encode("utf-8"))
        make_executable(py_sh)

        hooks_only = self.tmp / "prep-only-hooks"
        hooks_only.mkdir()
        dst = hooks_only / "prepare-commit-msg"
        dst.write_bytes((_HOOKS_DIR / "prepare-commit-msg").read_bytes())
        make_executable(dst)
        _git(self.repo, "config", "core.hooksPath", str(hooks_only), env=self.env)

        env_fake = {**self.env, "FORGE_LEDGER_PLUGIN_ROOT": str(fake_plugin)}
        proc = self._commit_file("fast.txt", "f\n", "-m", "빠른 커밋", env=env_fake)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(marker.exists())

        # 활성 작업 파일이 생기면 py.sh를 호출한다.
        trailers.save_active_work(self.repo, "FL-12")
        proc2 = self._commit_file("fast2.txt", "f2\n", "-m", "활성 작업 커밋", env=env_fake)
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertTrue(marker.exists())


class CheckPrTrailersTests(_GitCase):
    def _run_pr(self, *args: str, stdin: str = "") -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with _inside(self.repo), mock.patch.object(sys, "stdin", io.StringIO(stdin)):
            with redirect_stdout(out), redirect_stderr(err):
                rc = check_pr_trailers.main(list(args))
        return rc, out.getvalue(), err.getvalue()

    def test_body_file_ignores_html_comments_and_code_blocks_and_allows_trailing_sections(self) -> None:
        # HTML 주석 안의 Work: PROJ-12만 있으면 실패한다.
        rc_comment, _, _ = self._run_pr("--stdin", stdin="## 요약\n<!-- Work: PROJ-12 -->\n본문\n")
        self.assertEqual(rc_comment, 1)

        # 실제 Work:와 뒤에 다른 문단이 있어도 통과한다.
        body = self.tmp / "pr.md"
        body.write_text(
            f"## 요약\n<!--\nWork: PROJ-12\nDoc: bad\n-->\n수정함\n\n"
            f"Work: FL-12\nDoc: {_DOC_REF}\n\n## 체크리스트\n- [x] 완료\n",
            encoding="utf-8",
        )
        rc, out, err = self._run_pr("--body-file", str(body))
        self.assertEqual((rc, err), (0, ""), out)
        self.assertIn("Work 1건", out)
        self.assertIn("Doc 1건", out)

        rc2, out2, err2 = self._run_pr("--stdin", stdin="설명\n```text\nWork: bad\n```\nWork: PROJ-9\n")
        self.assertEqual((rc2, err2), (0, ""), out2)
        self.assertIn("Work 1건", out2)

    def test_missing_work_or_bad_doc_returns_1(self) -> None:
        rc, out, _ = self._run_pr("--stdin", stdin="트레일러 없는 본문\n")
        self.assertEqual(rc, 1)
        self.assertIn("Work:", out)

        bad_url = "https://secret.example.invalid/doc/1"
        rc2, out2, _ = self._run_pr("--stdin", stdin=f"Work: FL-12\nDoc: {bad_url}\n")
        self.assertEqual(rc2, 1)
        self.assertIn("Doc:", out2)
        self.assertNotIn("secret.example.invalid", out2)

    def test_commit_range_uses_git_trailer_judgment(self) -> None:
        (self.repo / "a.txt").write_text("1\n", encoding="utf-8")
        _git(self.repo, "add", "a.txt", env=self.env)
        _git(self.repo, "commit", "-m", "base", env=self.env)
        base = _git(self.repo, "rev-parse", "HEAD", env=self.env).stdout.strip()

        # doc: 제목과 본문 중간 Work: 문장은 오탐하지 않고 마지막 문단 Work:/Doc:만 인정한다.
        (self.repo / "b.txt").write_text("2\n", encoding="utf-8")
        _git(self.repo, "add", "b.txt", env=self.env)
        _git(
            self.repo,
            "commit",
            "-m",
            f"doc: update guide\n\nWork: in progress\n\nWork: FL-7\nDoc: {_DOC_REF}",
            env=self.env,
        )
        head = _git(self.repo, "rev-parse", "HEAD", env=self.env).stdout.strip()
        rc, out, err = self._run_pr("--range", f"{base}..{head}", "--repo", str(self.repo))
        self.assertEqual((rc, err), (0, ""), out)

        # 중간 문단에만 Work:가 있고 마지막 문단에 없으면 git 판정대로 실패(1).
        (self.repo / "c.txt").write_text("3\n", encoding="utf-8")
        _git(self.repo, "add", "c.txt", env=self.env)
        _git(self.repo, "commit", "-m", "제목\n\nWork: FL-8\n\n마지막 일반 문단", env=self.env)
        head2 = _git(self.repo, "rev-parse", "HEAD", env=self.env).stdout.strip()
        rc2, _, _ = self._run_pr("--range", f"{head}..{head2}")
        self.assertEqual(rc2, 1)

        # 마지막 문단에 잘못된 Doc:이 있으면 1.
        (self.repo / "d.txt").write_text("4\n", encoding="utf-8")
        _git(self.repo, "add", "d.txt", env=self.env)
        _git(self.repo, "commit", "-m", "잘못된 문서\n\nWork: FL-8\nDoc: invalid", env=self.env)
        head3 = _git(self.repo, "rev-parse", "HEAD", env=self.env).stdout.strip()
        rc3, out3, _ = self._run_pr("--range", f"{head2}..{head3}")
        self.assertEqual(rc3, 1)
        self.assertIn("Doc:", out3)

    def test_usage_errors_return_2(self) -> None:
        for args in (
            (),
            ("--stdin", "--body-file", "x.md"),
            ("--repo", str(self.repo)),
            ("--body-file", str(self.tmp / "missing.md")),
            ("--range", "invalid-range"),
        ):
            with self.subTest(args=args):
                rc, _, err = self._run_pr(*args)
                self.assertEqual(rc, 2)
                self.assertTrue(err)

    def test_nt_entry_prints_korean_on_cp1252_stdout(self) -> None:
        streams = {
            name: io.TextIOWrapper(io.BytesIO(data), encoding="cp1252", errors="strict", newline="\r\n")
            for name, data in (("stdin", b"Work: FL-1\n"), ("stdout", b""), ("stderr", b""))
        }
        argv = [str(ROOT / "ci" / "check_pr_trailers.py"), "--stdin"]
        with nt_rules(), mock.patch.object(sys, "argv", argv), mock.patch.multiple(sys, **streams):
            with self.assertRaises(SystemExit) as caught:
                runpy.run_path(argv[0], run_name="__main__")
        for stream in streams.values():
            stream.flush()
        self.assertEqual(caught.exception.code, 0)
        self.assertEqual(streams["stdout"].buffer.getvalue(), "검사 통과: Work 1건, Doc 0건\n".encode("utf-8"))


if __name__ == "__main__":
    unittest.main()
