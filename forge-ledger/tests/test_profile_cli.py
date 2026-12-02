import io
import secrets
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ledger import cli


class ProfileCliTests(unittest.TestCase):
    def test_named_linear_init_and_commands_reject_without_side_effects(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            profiles = root / "profiles.yml"
            profiles.write_text(
                f"profiles:\n  future:\n    storage: repo-ledger\n    worklog: off\n"
                f"    tracker:\n      kind: linear\n      workspace: sample\n"
                f"    forge:\n      kind: gitlab\nrules:\n  - path: {repo}\n    profile: future\n",
                encoding="utf-8",
            )
            env = {"FORGE_LEDGER_PROFILES_FILE": str(profiles), "FORGE_LEDGER_STATE_DIR": str(root / "state")}

            def snapshot():
                return sorted(
                    (str(p.relative_to(root)), p.read_bytes() if p.is_file() else None) for p in root.rglob("*")
                )

            before = snapshot()
            for args in (["init"], ["next"], ["plan", "check"]):
                with self.subTest(args=args):
                    out, err = io.StringIO(), io.StringIO()
                    with (
                        patch("ledger.cli.make_tracker") as client,
                        patch("urllib.request.urlopen") as requests,
                        patch("fcntl.flock") as lock,
                        redirect_stdout(out),
                        redirect_stderr(err),
                    ):
                        rc = cli.main(args + ["--repo", str(repo)], env)
                    self.assertEqual((rc, out.getvalue(), snapshot()), (5, "", before))
                    self.assertIn("지원하지 않음: Linear", err.getvalue())
                    client.assert_not_called()
                    requests.assert_not_called()
                    lock.assert_not_called()

    def test_plane_decide_accepts_gitlab_forge(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            config = repo / ".ledger" / "ledger.yml"
            config.parent.mkdir(parents=True)
            config.write_text(
                "method_version: 1\nforge: gitlab\nplane:\n  workspace: example\n"
                "  projects:\n    - key: APP\n      title: App\n      default: true\n",
                encoding="utf-8",
            )
            body = root / "body.html"
            body.write_text("body", encoding="utf-8")
            env = {"FORGE_LEDGER_STATE_DIR": str(root / "state")}
            bundle = SimpleNamespace(documents=object())
            result = SimpleNamespace(ref_id="D1", projects="APP")
            out, err = io.StringIO(), io.StringIO()
            with (
                patch("ledger.cli.make_tracker", return_value=bundle) as client,
                patch("ledger.cli.flows.decide", return_value=result) as decide,
                patch("urllib.request.urlopen") as requests,
                redirect_stdout(out),
                redirect_stderr(err),
            ):
                rc = cli.main(
                    ["decide", "title", "--project", "APP", "--body-file", str(body), "--repo", str(repo)], env
                )
            self.assertEqual((rc, err.getvalue()), (0, ""))
            self.assertIn("결정 기록 완료", out.getvalue())
            self.assertEqual(client.call_args.args[0].forge, "gitlab")
            decide.assert_called_once()
            requests.assert_not_called()

    def test_linear_profile_show_and_fact_remain_available(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            config = repo / ".ledger" / "ledger.yml"
            config.parent.mkdir(parents=True)
            config.write_text(
                "method_version: 1\ntracker: linear\nlinear:\n  workspace: example\n"
                "  team: APP\n  projects:\n    - key: id\n      title: App\n",
                encoding="utf-8",
            )
            env = {"FORGE_LEDGER_STATE_DIR": str(root / "state")}
            for args in (["profile", "show"], ["fact", "add", "fact"]):
                out, err = io.StringIO(), io.StringIO()
                with patch("urllib.request.urlopen") as requests, redirect_stdout(out), redirect_stderr(err):
                    rc = cli.main(args + ["--repo", str(repo)], env)
                self.assertEqual((rc, err.getvalue()), (0, ""))
                self.assertTrue(out.getvalue())
                requests.assert_not_called()

    def test_unknown_kinds_are_errors_for_work_and_named_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            config = repo / ".ledger" / "ledger.yml"
            config.parent.mkdir(parents=True)
            profiles = root / "profiles.yml"
            env = {"FORGE_LEDGER_PROFILES_FILE": str(profiles), "FORGE_LEDGER_STATE_DIR": str(root / "state")}

            def snapshot():
                return sorted(
                    (str(p.relative_to(root)), p.read_bytes() if p.is_file() else None) for p in root.rglob("*")
                )

            for key in ("tracker", "forge"):
                config.write_text(f"method_version: 1\n{key}: unknown\nplane:\n  workspace: sample\n", encoding="utf-8")
                for named in (False, True):
                    profiles.write_text(
                        f"profiles:\n  sample:\n    storage: repo-ledger\n    worklog: off\n"
                        f"    tracker:\n      kind: plane\n    forge:\n      kind: gitea\n"
                        f"rules:\n  - path: {repo if named else root / 'other'}\n    profile: sample\n",
                        encoding="utf-8",
                    )
                    args = ["next"] if named else ["work", "note", "APP-1", "--did", "a", "--next", "b"]
                    before = snapshot()
                    out, err = io.StringIO(), io.StringIO()
                    with (
                        patch("ledger.cli.make_tracker") as client,
                        patch("urllib.request.urlopen") as requests,
                        patch("fcntl.flock") as lock,
                        redirect_stdout(out),
                        redirect_stderr(err),
                    ):
                        rc = cli.main(args + ["--repo", str(repo)], env)
                    self.assertEqual((rc, out.getvalue(), snapshot()), (1, "", before))
                    self.assertIn("알 수 없는 값", err.getvalue())
                    client.assert_not_called()
                    requests.assert_not_called()
                    lock.assert_not_called()

            config.write_text("method_version: 1\nplane:\n  workspace: sample\n", encoding="utf-8")
            profiles.write_text(
                f"profiles:\n  sample:\n    storage: repo-ledger\n    worklog: off\n"
                f"    tracker:\n      kind: unknown\n    forge:\n      kind: gitea\n"
                f"rules:\n  - path: {repo}\n    profile: sample\n",
                encoding="utf-8",
            )
            before = snapshot()
            out, err = io.StringIO(), io.StringIO()
            with (
                patch("ledger.cli.make_tracker") as client,
                patch("urllib.request.urlopen") as requests,
                patch("fcntl.flock") as lock,
                redirect_stdout(out),
                redirect_stderr(err),
            ):
                rc = cli.main(["next", "--repo", str(repo)], env)
            self.assertEqual((rc, out.getvalue(), snapshot()), (1, "", before))
            client.assert_not_called()
            requests.assert_not_called()
            lock.assert_not_called()

    def test_linear_commands_reject_before_inputs_or_connections(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            config = repo / ".ledger" / "ledger.yml"
            config.parent.mkdir(parents=True)
            config.write_text(
                "method_version: 1\ntracker: linear\nlinear:\n  workspace: future\n"
                "  team: APP\n  projects:\n    - key: id\n      title: App\n",
                encoding="utf-8",
            )
            env = {"FORGE_LEDGER_STATE_DIR": str(root / "state")}

            def snapshot():
                return sorted(
                    (str(p.relative_to(root)), p.read_bytes() if p.is_file() else None) for p in root.rglob("*")
                )

            before = snapshot()
            commands = [
                ["plan", "new", "title", "--key", "APP"],
                ["plan", "check"],
                ["plan", "get", "APP", "D"],
                ["plan", "put", "APP", "D", "--from", "missing"],
                ["decide", "title", "--project", "*", "--body-file", "missing"],
                ["migrate", "preview", "missing"],
                ["migrate", "apply", "missing"],
                ["next"],
            ]
            for args in commands:
                out, err = io.StringIO(), io.StringIO()
                with (
                    patch("ledger.cli.make_tracker") as client,
                    patch("urllib.request.urlopen") as requests,
                    patch("fcntl.flock") as lock,
                ):
                    with redirect_stdout(out), redirect_stderr(err):
                        rc = cli.main(args + ["--repo", str(repo)], env)
                self.assertEqual((rc, out.getvalue(), snapshot()), (5, "", before))
                self.assertIn("지원하지 않음: Linear", err.getvalue())
                client.assert_not_called()
                requests.assert_not_called()
                lock.assert_not_called()

    def test_guard_precedes_credentials_input_and_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            config = root / "profiles.yml"
            config.write_text(
                f"""profiles:
  memory:
    storage: agent-memory
    worklog: off
    tracker:
      kind: plane
    forge:
      kind: gitea
    instructions:
      record: [save]
      search: find
rules:
  - path: {repo}
    profile: memory
""",
                encoding="utf-8",
            )
            env = {"FORGE_LEDGER_PROFILES_FILE": str(config), "FORGE_LEDGER_STATE_DIR": str(root / "state")}

            def snapshot():
                return sorted(
                    (str(p.relative_to(root)), p.read_bytes() if p.is_file() else None) for p in root.rglob("*")
                )

            before = snapshot()
            commands = [
                ["plan", "new", "title", "--key", "APP"],
                ["plan", "check"],
                ["plan", "get", "APP", "D"],
                ["plan", "put", "APP", "D", "--from", "missing"],
                ["migrate", "preview", "missing"],
                ["migrate", "apply", "missing"],
            ]
            for args in commands:
                out, err = io.StringIO(), io.StringIO()
                with (
                    patch("ledger.cli.make_tracker") as client,
                    patch("fcntl.flock") as lock,
                    patch("urllib.request.urlopen") as requests,
                    redirect_stdout(out),
                    redirect_stderr(err),
                ):
                    rc = cli.main(args + ["--repo", str(repo)], env)
                self.assertEqual((rc, out.getvalue()), (5, ""))
                self.assertIn("지원하지 않음: agent-memory 저장 방식에서는", err.getvalue())
                client.assert_not_called()
                lock.assert_not_called()
                requests.assert_not_called()
            for args in (
                ["fact", "add", "fact"],
                ["decide", "title", "--project", "*", "--body-file", "missing"],
                ["next"],
            ):
                out, err = io.StringIO(), io.StringIO()
                with patch("ledger.cli.make_tracker") as client, redirect_stdout(out), redirect_stderr(err):
                    rc = cli.main(args + ["--repo", str(repo)], env)
                self.assertEqual((rc, out.getvalue()), (5, ""))
                client.assert_not_called()
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = cli.main(["init", "--repo", str(repo)], env)
            self.assertEqual(rc, 1)
            self.assertIn("ledger init --profile", err.getvalue())
            self.assertEqual(snapshot(), before)

    def test_profile_show_reports_selection_without_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            url = "https://example.invalid/tracker"
            remote = "https://example.invalid/group/project.git"
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", remote], check=True)
            other = root / "other"
            other.mkdir()
            config = root / "profiles.yml"
            state_dir = root / "state"
            (token,) = (secrets.token_hex(16),)
            env = {
                "FORGE_LEDGER_PROFILES_FILE": str(config),
                "FORGE_LEDGER_STATE_DIR": str(state_dir),
                "SAMPLE_TOKEN": token,
            }
            profile = f"""profiles:
  future:
    storage: repo-ledger
    worklog: off
    tracker:
      kind: linear
      workspace: sample
      url: {url}
      token_env: SAMPLE_TOKEN
    forge:
      kind: gitlab
      token_env: SAMPLE_TOKEN
    instructions:
      record: [private-instruction]
      search: private-search
    hooks:
      session_summary: off
      auto_sync: on
      stop_worklog: off
    secret_check_mcp: [example-memory]
  extra:
    storage: repo-ledger
    worklog: plane
    tracker:
      kind: plane
    forge:
      kind: gitea
    secret_check_mcp: [example-extra]
rules:
  - path: {repo}
    profile: future
  - remote: example.invalid/group/*
    profile: future
"""
            config.write_text(profile, encoding="utf-8")
            requests = []

            def run(args, supplied_env=env):
                stdout, stderr = io.StringIO(), io.StringIO()
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    rc = cli.main(args, supplied_env)
                return rc, stdout.getvalue(), stderr.getvalue()

            with patch("urllib.request.urlopen", side_effect=lambda *a, **kw: requests.append(a)):
                rc, out, err = run(["profile", "show", "--repo", str(repo)])
                future_out = out
                self.assertEqual(rc, 0)
                self.assertEqual(err, "")
                self.assertIn("linear", future_out)
                self.assertIn("gitlab", out)
                self.assertIn("future", out)
                self.assertIn("규칙", out)
                for expected in (
                    "repo-ledger",
                    "example-memory",
                    "example-extra",
                    str(config),
                    str(state_dir),
                ):
                    self.assertIn(expected, out)
                for line in ("일지 대상: off", "session_summary: off", "auto_sync: on", "stop_worklog: off"):
                    self.assertIn(line, out.splitlines())
                self.assertNotIn(token, out)
                self.assertNotIn(url, out)
                self.assertNotIn(remote, out)
                self.assertNotIn("private-instruction", out)
                self.assertNotIn("private-search", out)
                rc, out, _ = run(["--repo", str(other), "profile", "show"])
                self.assertEqual(rc, 0)
                self.assertIn("default", out)
                self.assertIn("기본", out)
                rc, out, _ = run(["profile", "--repo", str(repo), "show"])
                self.assertEqual(rc, 0)
                self.assertIn("future", out)
                config.write_text(profile + f"  - path: {repo}\n    profile: extra\n", encoding="utf-8")
                conflict_rc, _, _ = run(["profile", "show", "--repo", str(repo)])
                config.write_text("profiles: [", encoding="utf-8")
                invalid_rc, _, _ = run(["profile", "show", "--repo", str(repo)])
                self.assertEqual((conflict_rc, invalid_rc, requests), (1, 1, []))
                config.write_text(profile + f"repos:\n  - path: {repo}\n    profile: future\n", encoding="utf-8")
                rc, out, _ = run(["profile", "show", "--repo", str(repo)])
                self.assertEqual(rc, 0)
                self.assertIn("저장소 항목", out)
                rc, out, _ = run(["profile", "show", "--repo", str(repo)], {"FORGE_LEDGER_STATE_DIR": str(state_dir)})
                self.assertEqual(rc, 0)
                self.assertIn("미지정", out)


if __name__ == "__main__":
    unittest.main()
