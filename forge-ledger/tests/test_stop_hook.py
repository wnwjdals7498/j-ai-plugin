from __future__ import annotations

import io
import builtins
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from hooks import stop
from ledger.worklog import Entry, LocalLog, new_entry
from tests.platform_support import nt_rules, posix_only

NOW = datetime(2026, 11, 26, 12, tzinfo=timezone.utc)


class StopHookTest(unittest.TestCase):
    def setUp(self) -> None:
        # 같은 프로세스에서 부르는 훅 main()이 시험 실행기의 진짜 sys.stdout/stderr를 reconfigure하지 않게 막는다.
        configure = patch("ledger.stdio.configure")
        configure.start()
        self.addCleanup(configure.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        self.log_store = LocalLog(self.path / "state")
        self.transcript = self.path / "transcript.jsonl"
        self.payload = {"session_id": "session-one", "transcript_path": str(self.transcript)}
        self.env = {"CLAUDE_PLUGIN_ROOT": "/plugin"}
        self.write_transcript([])

    def write_transcript(self, rows: list[dict]) -> None:
        self.transcript.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def tool(self, at: datetime) -> dict:
        return {
            "type": "assistant",
            "timestamp": at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "message": {"content": [{"type": "tool_use"}]},
        }

    def add_log(self, at: datetime) -> None:
        self.log_store.append(
            Entry(
                id="entry",
                at=at.astimezone(timezone(timedelta(hours=9))).isoformat(),
                host="host",
                source="auto",
                text="작업",
                workspace="",
                session="session-one",
            )
        )

    def decide(self):
        return stop.decide(self.payload, self.env, NOW, self.log_store)

    def test_no_tool_use(self) -> None:
        self.assertIsNone(self.decide())

    @posix_only  # Windows 안내는 래퍼를 거친다(test_windows_instruction_runs_through_wrapper)
    def test_no_log_and_tool_use_exact_instruction(self) -> None:
        self.write_transcript([self.tool(NOW)])
        self.assertEqual(
            self.decide(),
            '작업 일지를 남긴 뒤 종료하라: python3 "/plugin/scripts/ledger.py" '
            'log add --auto --session session-one "<이번 세션에서 한 일 1~3줄>"',
        )

    def test_windows_instruction_runs_through_wrapper(self) -> None:
        self.write_transcript([self.tool(NOW)])
        with nt_rules():
            instruction = self.decide()
        self.assertEqual(
            instruction,
            '작업 일지를 남긴 뒤 종료하라: sh "/plugin/scripts/py.sh" "/plugin/scripts/ledger.py" '
            'log add --auto --session session-one "<이번 세션에서 한 일 1~3줄>"',
        )

    def test_recent_log_and_boundary(self) -> None:
        for minutes in (60, 10):
            with self.subTest(minutes=minutes):
                self.add_log(NOW - timedelta(minutes=minutes))
                self.write_transcript([self.tool(NOW)])
                self.assertIsNone(self.decide())

    def test_old_log_and_later_tool(self) -> None:
        self.add_log(NOW - timedelta(minutes=61))
        self.write_transcript([self.tool(NOW - timedelta(minutes=1))])
        self.assertIsNotNone(self.decide())

    def test_only_tool_before_or_at_log(self) -> None:
        self.add_log(NOW - timedelta(minutes=61))
        self.write_transcript([self.tool(NOW - timedelta(minutes=62)), self.tool(NOW - timedelta(minutes=61))])
        self.assertIsNone(self.decide())

    def test_tool_milliseconds_in_same_second_as_log(self) -> None:
        logged_at = NOW - timedelta(minutes=61) + timedelta(milliseconds=500)
        entry = new_entry("작업", source="auto", env={}, now=logged_at, session="session-one")
        self.log_store.append(entry)
        tool_row = self.tool(logged_at)
        tool_row["timestamp"] = (
            (logged_at - timedelta(milliseconds=300)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        )
        self.write_transcript([tool_row])
        self.assertIsNone(self.decide())

    def test_active_and_disabled_and_missing_session(self) -> None:
        self.write_transcript([self.tool(NOW)])
        self.payload["stop_hook_active"] = True
        self.assertIsNone(self.decide())
        self.payload["stop_hook_active"] = False
        for key in ("FORGE_LEDGER_WORKLOG_AUTO", "CLAUDE_PLUGIN_OPTION_WORKLOG_AUTO"):
            for value in ("false", "0", "NO", "off"):
                with self.subTest(key=key, value=value):
                    self.env[key] = value
                    self.assertIsNone(self.decide())
                    del self.env[key]
        for session in ("", None):
            self.payload["session_id"] = session
            self.assertIsNone(self.decide())

    def test_main_fail_open_and_no_transcript_output(self) -> None:
        for kind in ("missing", "broken", "state"):
            with self.subTest(kind=kind):
                if kind == "broken":
                    self.transcript.write_text("private broken transcript", encoding="utf-8")
                elif kind == "missing":
                    self.transcript.unlink(missing_ok=True)
                else:
                    self.write_transcript([self.tool(NOW)])
                state = self.path / "state-file" if kind == "state" else self.path / "main-state"
                if kind == "state":
                    state.write_text("file", encoding="utf-8")
                stderr = io.StringIO()
                with (
                    patch("sys.stdin", io.StringIO(json.dumps(self.payload))),
                    patch.dict("os.environ", {"FORGE_LEDGER_STATE_DIR": str(state)}, clear=True),
                    redirect_stderr(stderr),
                ):
                    self.assertEqual(stop.main(), 0)
                self.assertEqual(stderr.getvalue(), "")

    def test_main_blocks_with_instruction(self) -> None:
        self.write_transcript([self.tool(NOW)])
        stderr = io.StringIO()
        env = {**self.env, "FORGE_LEDGER_STATE_DIR": str(self.path / "main-state")}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(self.payload))),
            patch.dict("os.environ", env, clear=True),
            redirect_stderr(stderr),
        ):
            self.assertEqual(stop.main(), 2)
        self.assertIn("log add --auto --session session-one", stderr.getvalue())

    def test_stop_policy_precedes_log_and_transcript(self) -> None:
        self.write_transcript([self.tool(NOW)])
        session = self.path / "session"
        other = self.path / "other"
        for repo in (session, other):
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
        profile = self.path / "profiles.yml"
        env = {
            **self.env,
            "FORGE_LEDGER_PROFILES_FILE": str(profile),
            "FORGE_LEDGER_STATE_DIR": str(self.path / "main-state"),
            "CLAUDE_PROJECT_DIR": str(session),
        }

        def run(values: dict) -> tuple[int, str]:
            stderr = io.StringIO()
            with (
                patch("sys.stdin", io.StringIO(json.dumps(self.payload))),
                patch.dict("os.environ", values, clear=True),
                redirect_stderr(stderr),
            ):
                rc = stop.main()
            return rc, stderr.getvalue()

        def write_profile(worklog: str, stop_policy: str, summary: str = "on", sync: str = "on") -> None:
            profile.write_text(
                f"profiles:\n  sample:\n    storage: repo-ledger\n    worklog: {worklog}\n"
                "    tracker:\n      kind: linear\n      workspace: example\n    forge:\n      kind: gitlab\n"
                "    instructions:\n      record:\n        - save\n      search: find\n"
                f"    hooks:\n      session_summary: {summary}\n      auto_sync: {sync}\n"
                f"      stop_worklog: {stop_policy}\nrules:\n  - path: {session}\n    profile: sample\n",
                encoding="utf-8",
            )

        write_profile("plane", "off")
        with patch.object(stop, "LocalLog") as local_factory:
            rc, err = run(env)
        self.assertEqual(rc, 0)
        local_factory.assert_not_called()
        self.assertEqual(err, "")
        write_profile("plane", "on")
        enabled_rc, _ = run(env)
        self.assertEqual(enabled_rc, 2)
        profile.unlink()
        ledger = session / ".ledger" / "ledger.yml"
        ledger.parent.mkdir()
        ledger.write_text("broken: [", encoding="utf-8")
        broken_ledger_rc, _ = run(env)
        ledger.write_text("tracker: future\n", encoding="utf-8")
        future_ledger_rc, _ = run(env)
        self.assertEqual((broken_ledger_rc, future_ledger_rc), (2, 2))
        write_profile("off", "off")
        with (
            patch("ledger.settings._git") as git,
            patch.object(stop, "LocalLog") as local_factory,
            patch("ledger.factory.make_tracker") as tracker,
            patch("ledger.factory.make_forge") as forge,
        ):
            future_off_rc, _ = run(env)
            self.assertEqual(local_factory.call_count, 0)
            tracker.assert_not_called()
            forge.assert_not_called()
            missing_project_dir_env = {k: v for k, v in env.items() if k != "CLAUDE_PROJECT_DIR"}
            git.reset_mock()
            with patch("ledger.flows.git_toplevel") as top:
                run(missing_project_dir_env)
                missing_project_dir_git_calls = git.call_args_list + top.call_args_list
        self.assertEqual((future_off_rc, missing_project_dir_git_calls), (0, []))
        disabled_direct_decision = stop.decide(self.payload, {"FORGE_LEDGER_WORKLOG_AUTO": "off"}, NOW, self.log_store)
        with patch.object(stop, "LocalLog") as local_factory:
            disabled_main_rc, _ = run({**env, "FORGE_LEDGER_WORKLOG_AUTO": "off"})
            disabled_local_creations = local_factory.call_args_list
        self.assertEqual(disabled_direct_decision, None)
        self.assertEqual((disabled_main_rc, disabled_local_creations), (0, []))

        for worklog in ("off", "agent-memory"):
            write_profile(worklog, "off")
            with patch.object(stop, "LocalLog") as local_factory, patch.object(Path, "open") as opened:
                self.assertEqual(run(env), (0, ""))
                local_factory.assert_not_called()
                opened.assert_not_called()
        profile.write_text("invalid: [", encoding="utf-8")
        with patch.object(stop, "LocalLog") as local_factory:
            self.assertEqual(run(env), (0, ""))
            local_factory.assert_not_called()
        for summary in ("on", "off"):
            for sync in ("on", "off"):
                write_profile("plane", "on", summary, sync)
                previous = Path.cwd()
                try:
                    os.chdir(other)
                    self.assertEqual(run(env)[0], 2)
                    write_profile("plane", "off", summary, sync)
                    self.assertEqual(run(env)[0], 0)
                finally:
                    os.chdir(previous)
        write_profile("plane", "on")
        for key in ("FORGE_LEDGER_WORKLOG_AUTO", "CLAUDE_PLUGIN_OPTION_WORKLOG_AUTO"):
            with patch.object(stop, "LocalLog") as local_factory:
                self.assertEqual(run({**env, key: "off"}), (0, ""))
                local_factory.assert_not_called()

        write_profile("off", "off")
        unmatched_rc, unmatched_err = run({**env, "CLAUDE_PROJECT_DIR": str(other)})
        self.assertEqual(unmatched_rc, 2)
        self.assertIn("log add --auto --session session-one", unmatched_err)

        content = profile.read_text(encoding="utf-8")
        profile.write_text(content.replace("rules:\n", "repos:\n"), encoding="utf-8")
        self.assertEqual(run(env), (0, ""))
        self.assertEqual(run({**env, "CLAUDE_PROJECT_DIR": str(other)})[0], 2)

        stderr = io.StringIO()
        original_import = builtins.__import__

        def fail_flows(name, *args, **kwargs):
            if name == "ledger.flows":
                raise ImportError("unavailable")
            return original_import(name, *args, **kwargs)

        with (
            patch("sys.stdin", io.StringIO(json.dumps(self.payload))),
            patch.dict("os.environ", env, clear=True),
            redirect_stderr(stderr),
            patch("builtins.__import__", side_effect=fail_flows) as importer,
        ):
            self.assertEqual(stop.main(), 0)
            self.assertIn("ledger.flows", [call.args[0] for call in importer.call_args_list])
        self.assertEqual(stderr.getvalue(), "")
