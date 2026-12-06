import io
import os
import secrets
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ledger import cli, flows
from ledger.errors import UnavailableError
from ledger.plane_documents import PlaneDocuments
from tests.fakes import FakePlane, FakePlaneServer
from tests.platform_support import home_env, posix_only


class ProfileCliTests(unittest.TestCase):
    def test_init_forge_writes_only_one_extra_line(self):
        from ledger.config import load_settings_config_text
        from tests.gitlab_fake import FakeGitLab

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gitlab = FakeGitLab()
            self.addCleanup(gitlab.close)
            outputs = []
            for kind in ("gitea", "gitlab"):
                repo = root / kind / "sample"
                repo.mkdir(parents=True)
                plane = FakePlane()
                docs = PlaneDocuments(plane, cli._TEMPLATES_DIR)
                writes = []
                copy_templates = flows._copy_ledger_templates
                ensure_history = flows.RepoLedgerStore.ensure_history
                save_config = flows.save_config

                def record_write(name, function):
                    def run(*args, **kwargs):
                        writes.append(name)
                        return function(*args, **kwargs)

                    return run

                env = {
                    **home_env(root),
                    "FORGE_LEDGER_PROFILES_FILE": str(root / "absent"),
                    "FORGE_LEDGER_PLANE_WORKSPACE": "sample",
                    "FORGE_LEDGER_GITLAB_URL": gitlab.base_url,
                }
                out, err = io.StringIO(), io.StringIO()
                args = ["init", "--repo", str(repo)] + (["--forge", "gitlab"] if kind == "gitlab" else [])
                with (
                    patch("ledger.cli.make_tracker", return_value=SimpleNamespace(documents=docs)),
                    patch.object(flows, "_copy_ledger_templates", record_write("templates", copy_templates)),
                    patch.object(flows.RepoLedgerStore, "ensure_history", record_write("history", ensure_history)),
                    patch.object(flows, "save_config", record_write("config", save_config)),
                    redirect_stdout(out),
                    redirect_stderr(err),
                ):
                    rc = cli.main(args, env)
                self.assertEqual(rc, 0, err.getvalue())
                data = (repo / ".ledger/ledger.yml").read_bytes()
                self.assertEqual(flows.Repo.at(repo).require_config().forge, kind)
                self.assertEqual(load_settings_config_text(data.decode()).forge, kind)
                outputs.append((data, plane.calls, writes))
            (gitea_yml, original_plane_request_shapes, original_writes), (gitlab_yml, plane_request_shapes, writes) = (
                outputs
            )
            gitlab_requests = gitlab.paths
            self.assertEqual(gitlab_yml.splitlines(True).count(b"forge: gitlab\n"), 1)
            self.assertEqual(gitlab_yml.replace(b"forge: gitlab\n", b""), gitea_yml)
            self.assertEqual((gitlab_requests, plane_request_shapes), ([], original_plane_request_shapes))
            self.assertEqual(writes, original_writes)

    @posix_only
    def test_relative_home_fails_in_two_workdirs(self):
        with tempfile.TemporaryDirectory() as tmp, FakePlaneServer() as fake:
            root = Path(tmp)
            profile = root / "profiles.yml"
            profile.write_text(
                "profiles:\n  sample:\n    storage: repo-ledger\n    worklog: off\n"
                "    tracker:\n      kind: plane\n    forge:\n      kind: gitea\n"
                'rules:\n  - path: "~/repo"\n    profile: sample\n',
                encoding="utf-8",
            )
            dirs = [root / "one", root / "two"]
            for directory in dirs:
                directory.mkdir()
            sample_value = secrets.token_hex(16)
            env = {
                "HOME": "relative",
                "FORGE_LEDGER_STATE_DIR": str(root / "state"),
                "FORGE_LEDGER_PLANE_URL": fake.base_url,
                "FORGE_LEDGER_PLANE_WORKSPACE": "sample",
                "FORGE_LEDGER_PLANE_TOKEN": sample_value,
            }

            def snapshot():
                return sorted(
                    (str(p.relative_to(root)), p.read_bytes() if p.is_file() else None) for p in root.rglob("*")
                )

            previous = Path.cwd()
            try:
                for explicit in (False, True):
                    test_env = dict(env)
                    if explicit:
                        test_env["FORGE_LEDGER_PROFILES_FILE"] = str(profile)
                    for directory in dirs:
                        os.chdir(directory)
                        for args in (["profile", "show"], ["log", "add", "작업"]):
                            with self.subTest(explicit=explicit, directory=directory.name, args=args):
                                before = snapshot()
                                fake.requests.clear()
                                out, err = io.StringIO(), io.StringIO()
                                with redirect_stdout(out), redirect_stderr(err):
                                    rc = cli.main(args, test_env)
                                self.assertEqual((rc, fake.requests, snapshot()), (1, [], before))
            finally:
                os.chdir(previous)

    def test_memory_fact_add_does_not_contact_tracker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            profiles = root / "profiles.yml"
            profiles.write_text(
                f"profiles:\n  memory:\n    storage: agent-memory\n    worklog: off\n"
                f"    tracker:\n      kind: linear\n      workspace: sample\n    forge:\n      kind: gitlab\n"
                f"    instructions:\n      record: [save]\n      search: find\n"
                f"rules:\n  - path: {repo}\n    profile: memory\n",
                encoding="utf-8",
            )
            env = {"FORGE_LEDGER_PROFILES_FILE": str(profiles), "FORGE_LEDGER_STATE_DIR": str(root / "state")}
            out, err = io.StringIO(), io.StringIO()
            with patch("ledger.cli.make_tracker") as tracker, redirect_stdout(out), redirect_stderr(err):
                rc = cli.main(["fact", "add", "본문", "--repo", str(repo)], env)
            self.assertEqual(rc, 0)
            self.assertIn("본문", out.getvalue())
            tracker.assert_not_called()

    def test_memory_invalid_fact_field_is_not_disclosed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            profiles = root / "profiles.yml"
            profiles.write_text(
                f"profiles:\n  memory:\n    storage: agent-memory\n    worklog: off\n"
                f"    tracker:\n      kind: plane\n    forge:\n      kind: gitea\n"
                f"    instructions:\n      record: [save]\n      search: find\n"
                f"rules:\n  - path: {repo}\n    profile: memory\n",
                encoding="utf-8",
            )
            env = {"FORGE_LEDGER_PROFILES_FILE": str(profiles), "FORGE_LEDGER_STATE_DIR": str(root / "state")}
            for field in ("private\nvalue", "----- 기록할 내용 시작 -----"):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    rc = cli.main(["fact", "add", "fact", "--ref", field, "--repo", str(repo)], env)
                self.assertEqual((rc, out.getvalue(), list(repo.iterdir())), (1, "", []))
                self.assertNotIn(field, err.getvalue())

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
                        patch("ledger.filelock.locked") as lock,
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
            out, err = io.StringIO(), io.StringIO()
            with (
                patch("ledger.cli.make_tracker", return_value=bundle) as client,
                patch("ledger.cli.flows.decide_for_settings", return_value="결정 기록 완료: D1 (APP)") as decide,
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
                        patch("ledger.filelock.locked") as lock,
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
                patch("ledger.filelock.locked") as lock,
                redirect_stdout(out),
                redirect_stderr(err),
            ):
                rc = cli.main(["next", "--repo", str(repo)], env)
            self.assertEqual((rc, out.getvalue(), snapshot()), (1, "", before))
            client.assert_not_called()
            requests.assert_not_called()
            lock.assert_not_called()

    def test_lock_patch_is_effective(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {
                "FORGE_LEDGER_PROFILES_FILE": str(root / "absent.yml"),
                "FORGE_LEDGER_STATE_DIR": str(root / "state"),
                "FORGE_LEDGER_WORKLOG_HOST": "machine",
            }
            out, err = io.StringIO(), io.StringIO()
            with (
                patch("urllib.request.urlopen") as requests,
                patch("ledger.filelock.locked") as lock,
                redirect_stdout(out),
                redirect_stderr(err),
            ):
                rc = cli.main(["log", "add", "작업"], env)
            self.assertEqual(rc, 0, err.getvalue())
            self.assertIn("미전송", out.getvalue())
            requests.assert_not_called()
            self.assertGreaterEqual(lock.call_count, 1)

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
                    patch("ledger.filelock.locked") as lock,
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
                    patch("ledger.filelock.locked") as lock,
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
            for args in (["next"],):
                out, err = io.StringIO(), io.StringIO()
                with patch("ledger.cli.make_tracker") as client, redirect_stdout(out), redirect_stderr(err):
                    rc = cli.main(args + ["--repo", str(repo)], env)
                self.assertEqual((rc, out.getvalue()), (1, ""))
                self.assertIn("docs/profiles.md", err.getvalue())
                client.assert_not_called()
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = cli.main(["init", "--repo", str(repo)], env)
            self.assertEqual(rc, 1)
            self.assertIn("docs/profiles.md", err.getvalue())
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

    @posix_only
    def test_profile_show_finds_default_posix_location(self):
        # 위치 변수 없이 HOME/.config/forge-ledger/profiles.yml을 끝에서 끝까지 찾는다.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            config = root / ".config" / "forge-ledger" / "profiles.yml"
            config.parent.mkdir(parents=True)
            config.write_text(
                "profiles:\n  sample:\n    storage: repo-ledger\n    worklog: off\n"
                "    tracker:\n      kind: plane\n    forge:\n      kind: gitea\n"
                f"rules:\n  - path: {repo}\n    profile: sample\n",
                encoding="utf-8",
            )
            env = {"HOME": tmp, "FORGE_LEDGER_STATE_DIR": str(root / "state")}
            stdout, stderr = io.StringIO(), io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                rc = cli.main(["profile", "show", "--repo", str(repo)], env)
            self.assertEqual((rc, stderr.getvalue()), (0, ""))
            lines = stdout.getvalue().splitlines()
            self.assertIn("프로필: sample (규칙)", lines)
            self.assertIn(f"설정 파일: {config}", lines)


class RecordRoutingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.state = self.root / "state"
        self.profile = self.root / "profiles.yml"
        self.body = self.root / "body.html"
        self.body.write_text("<p>본문</p>", encoding="utf-8")
        self.env = {"FORGE_LEDGER_PROFILES_FILE": str(self.profile), "FORGE_LEDGER_STATE_DIR": str(self.state)}
        self.plane = FakePlane()
        self.docs = PlaneDocuments(self.plane, cli._TEMPLATES_DIR)
        seed = self.root / "seed"
        seed.mkdir()
        cfg = flows.init_repo(flows.Repo.at(seed), self.docs, "sample", cli._TEMPLATES_DIR, date(2026, 11, 23))
        self.key = cfg.default_project().key
        self.plane.calls.clear()
        self.memory_profile()

    def tearDown(self):
        self.temp.cleanup()

    def memory_profile(self, *, tracker="plane", entry=True, default=True):
        repos = (
            (
                f"repos:\n  - path: {self.repo}\n    profile: memory\n    tracker: plane\n    forge: gitea\n"
                f"    plane:\n      projects:\n        - key: {self.key}\n          title: App\n"
                f"          default: {'true' if default else 'false'}\n"
            )
            if entry
            else ""
        )
        self.profile.write_text(
            f"profiles:\n  memory:\n    storage: agent-memory\n    worklog: off\n"
            f"    tracker:\n      kind: {tracker}\n      workspace: sample\n    forge:\n      kind: gitlab\n"
            f"    instructions:\n      record: [save]\n      search: find\n"
            f"rules:\n  - path: {self.repo}\n    profile: memory\n" + repos.replace("forge: gitea", "forge: gitlab"),
            encoding="utf-8",
        )

    def file_config(self, *, tracker="plane"):
        self.profile.unlink(missing_ok=True)
        config = self.repo / ".ledger" / "ledger.yml"
        config.parent.mkdir(exist_ok=True)
        if tracker == "linear":
            config.write_text(
                "method_version: 1\ntracker: linear\nforge: gitlab\nlinear:\n  workspace: sample\n"
                "  team: APP\n  projects:\n    - key: id\n      title: App\n",
                encoding="utf-8",
            )
        else:
            config.write_text(
                f"method_version: 1\nplane:\n  workspace: sample\n  projects:\n"
                f"    - key: {self.key}\n      title: App\n      default: true\n",
                encoding="utf-8",
            )

    def snapshot(self):
        result = []
        for folder in (self.repo, self.state):
            result.append((str(folder), "dir" if folder.is_dir() else "absent"))
            if folder.exists():
                result.extend(
                    (str(p.relative_to(folder)), "dir" if p.is_dir() else p.read_bytes())
                    for p in sorted(folder.rglob("*"))
                )
        return result

    def run_cli(self, args):
        out, err = io.StringIO(), io.StringIO()
        with (
            patch("ledger.cli.make_tracker", return_value=SimpleNamespace(documents=self.docs)) as tracker,
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            rc = cli.main([*args, "--repo", str(self.repo)], self.env)
        return rc, out.getvalue(), err.getvalue(), tracker

    def test_mixed_file_commands_use_resolved_plane_projects(self):
        from ledger.plane_tracker import PlaneTracker

        self.file_config()
        config = self.repo / ".ledger" / "ledger.yml"
        config.write_text(config.read_text(encoding="utf-8") + "forge: gitlab\n", encoding="utf-8")
        bundle = SimpleNamespace(tracker=PlaneTracker(self.plane), documents=self.docs)
        for args in (["next"], ["plan", "check", "--json"], ["plan", "new", "새 계획", "--key", "NEW"]):
            with self.subTest(args=args), patch("ledger.cli.make_tracker", return_value=bundle):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    rc = cli.main([*args, "--repo", str(self.repo)], self.env)
                self.assertNotIn("아직 지원하지 않음", err.getvalue())
                if args[:2] == ["plan", "check"]:
                    self.assertIn("results", out.getvalue())
                else:
                    self.assertEqual(rc, 0, err.getvalue())
        self.assertIn("forge: gitlab", config.read_text(encoding="utf-8"))

    def test_named_gitlab_file_init_creates_project(self):
        self.memory_profile(entry=False)
        self.profile.write_text(
            self.profile.read_text(encoding="utf-8").replace("storage: agent-memory", "storage: repo-ledger"),
            encoding="utf-8",
        )
        rc, out, err, factory = self.run_cli(["init"])
        self.assertEqual(rc, 0, err)
        self.assertIn("초기화 완료", out)
        self.assertEqual(flows.Repo.at(self.repo).require_config().forge, "gitlab")
        self.assertTrue(self.plane.calls)
        factory.assert_called_once()

    def test_named_init_forge_conflict_has_no_side_effects(self):
        self.memory_profile(entry=False)
        self.profile.write_text(
            self.profile.read_text(encoding="utf-8").replace("storage: agent-memory", "storage: repo-ledger"),
            encoding="utf-8",
        )
        before = self.snapshot()
        rc, out, _, factory = self.run_cli(["init", "--forge", "gitea"])
        self.assertEqual((rc, out, self.snapshot(), self.plane.calls), (1, "", before, []))
        factory.assert_not_called()

    def test_named_init_tracker_conflict_has_no_side_effects(self):
        self.memory_profile(entry=False)
        self.profile.write_text(
            self.profile.read_text(encoding="utf-8").replace("storage: agent-memory", "storage: repo-ledger"),
            encoding="utf-8",
        )
        config = self.repo / ".ledger" / "ledger.yml"
        config.parent.mkdir()
        config.write_text(
            "method_version: 1\ntracker: linear\nforge: gitlab\nlinear:\n"
            "  workspace: sample\n  team: APP\n  projects:\n    - key: id\n      title: App\n",
            encoding="utf-8",
        )
        before = self.snapshot()
        rc, out, _, factory = self.run_cli(["init"])
        self.assertEqual((rc, out, self.snapshot(), self.plane.calls), (1, "", before, []))
        factory.assert_not_called()

    def test_init_existing_config_and_invalid_forge_do_not_write(self):
        self.file_config()
        before = self.snapshot()
        for args in (["init", "--forge", "gitlab"], ["init", "--forge", "unknown"]):
            with self.subTest(args=args):
                rc, out, _, _ = self.run_cli(args)
                self.assertEqual((rc, out, self.snapshot(), self.plane.calls), (1, "", before, []))

    def test_memory_init_guides_without_side_effects(self):
        before = self.snapshot()
        rc, out, err, factory = self.run_cli(["init"])
        self.assertEqual((rc, out, self.snapshot(), self.plane.calls), (1, "", before, []))
        self.assertIn("repos 항목을 직접 작성", err)
        factory.assert_not_called()

    def test_unknown_file_kinds_precede_auth_and_writes(self):
        self.file_config()
        config = self.repo / ".ledger" / "ledger.yml"
        initial = config.read_text(encoding="utf-8")
        for field in ("tracker", "forge"):
            config.write_text(initial + f"{field}: unknown\n", encoding="utf-8")
            for args in (["next"], ["fact", "add", "내용"]):
                with (
                    self.subTest(field=field, args=args),
                    redirect_stdout(io.StringIO()),
                    redirect_stderr(io.StringIO()),
                ):
                    self.assertEqual(cli.main([*args, "--repo", str(self.repo)], self.env), 1)
                    self.assertFalse((config.parent / "facts.md").exists())

    def test_unresolvable_repository_path_is_not_disclosed(self):
        loop = self.root / secrets.token_hex(12)
        loop.symlink_to(loop)
        err = io.StringIO()
        with redirect_stderr(err):
            rc = cli.main(["profile", "show", "--repo", str(loop)], self.env)
        self.assertEqual(rc, 1)
        self.assertNotIn(loop.name, err.getvalue())

    def test_early_diagnostics_omit_input_and_unrecognized_config_key(self):
        marker = secrets.token_hex(12)
        self.file_config()
        config = self.repo / ".ledger" / "ledger.yml"
        config.write_text(config.read_text(encoding="utf-8") + f"{marker}: ignored\n", encoding="utf-8")
        for args in ([marker], ["profile", "show"], ["work", "start", "APP-1"]):
            with self.subTest(args=args):
                rc, _, err, _ = self.run_cli(args)
                self.assertEqual(rc, 1)
                self.assertNotIn(marker, err)

    def test_memory_next_configured_and_unsupported(self):
        from ledger.plane_tracker import PlaneTracker
        from ledger.settings import resolve_settings

        search_line = resolve_settings(self.repo, self.env).search_line
        out, err = io.StringIO(), io.StringIO()
        with patch("ledger.cli.make_tracker", return_value=SimpleNamespace(tracker=PlaneTracker(self.plane))):
            with redirect_stdout(out), redirect_stderr(err):
                configured_plane_rc = cli.main(["next", "--repo", str(self.repo)], self.env)
        self.assertEqual(out.getvalue().splitlines().count(search_line), 1)
        self.assertEqual(err.getvalue(), "")
        self.memory_profile(tracker="linear", entry=False)
        out, err = io.StringIO(), io.StringIO()
        with patch("ledger.cli.make_tracker") as tracker_factory, redirect_stdout(out), redirect_stderr(err):
            valid_linear_rc = cli.main(["next", "--repo", str(self.repo)], self.env)
        tracker_factory.assert_not_called()
        self.assertEqual((configured_plane_rc, valid_linear_rc), (0, 5))

    def test_memory_decision_updates_only_the_plane_document(self):
        content = "<p>본문 | # --- `표시`</p>\n<p>둘째 줄</p>"
        self.body.write_text(content, encoding="utf-8")
        before = self.snapshot()
        rc, out, err, _ = self.run_cli(["decide", "제목", "--project", "*", "--body-file", str(self.body)])
        after = self.snapshot()
        decision_updates = [call for call in self.plane.calls if call[0] == "update_item_description"]
        worklog_requests = [call for call in self.plane.calls if "comment" in call[0]]
        self.assertEqual((rc, after), (0, before), err)
        self.assertEqual(len(decision_updates), 1)
        self.assertEqual(worklog_requests, [])
        self.assertIn("본문:\n" + content + "\n----- 기록할 내용 끝 -----", out)
        self.assertNotIn("결정 기록 완료", out)
        self.assertEqual(err, "")

    def test_future_fact_on_both_stores_never_contacts_tracker(self):
        self.memory_profile(tracker="linear", entry=False)
        future_fact_rc, out, err, tracker = self.run_cli(["fact", "add", "사실", "--ref", "근거"])
        future_tracker_calls = self.plane.calls
        self.assertEqual((future_fact_rc, future_tracker_calls), (0, []), err)
        self.assertIn("아직 저장되지 않은", out)
        self.assertIn("근거: 근거", out)
        tracker.assert_not_called()
        self.file_config(tracker="linear")
        rc, out, err, tracker = self.run_cli(["fact", "add", "첫\n사실", "--ref", "근거"])
        self.assertEqual((rc, err), (0, ""))
        self.assertIn("F1", out)
        self.assertIn("첫 사실", (self.repo / ".ledger/facts.md").read_text(encoding="utf-8"))
        tracker.assert_not_called()
        self.assertEqual(self.plane.calls, [])

    def test_secret_body_and_name_on_file_and_memory(self):
        secret = ".".join(("10", "20", "30", "40"))
        self.body.write_text("<p>" + secret + "</p>", encoding="utf-8")
        memory_secret_rc, memory_out, _, _ = self.run_cli(
            ["decide", "제목", "--project", self.key, "--body-file", str(self.body)]
        )
        self.file_config()
        file_secret_rc, file_out, _, _ = self.run_cli(
            ["decide", "제목", "--project", "*", "--body-file", str(self.body)]
        )
        secret_updates = [call for call in self.plane.calls if call[0] == "update_item_description"]
        self.assertEqual((file_secret_rc, memory_secret_rc, secret_updates), (4, 4, []))
        self.assertNotIn(secret, file_out + memory_out)
        self.body.write_text("<p>깨끗한 본문</p>", encoding="utf-8")
        exposed_repo = self.root / secret
        self.repo.rename(exposed_repo)
        self.repo = exposed_repo
        file_repo_name_rc, _, _, _ = self.run_cli(["decide", "제목", "--project", "*", "--body-file", str(self.body)])
        (self.repo / ".ledger/ledger.yml").unlink()
        self.memory_profile()
        self.plane.calls.clear()
        memory_repo_name_rc, _, _, _ = self.run_cli(["decide", "제목", "--project", "*", "--body-file", str(self.body)])
        memory_name_requests = self.plane.calls
        self.assertEqual((file_repo_name_rc, memory_repo_name_rc, memory_name_requests), (0, 4, []))

    def test_invalid_fact_fields_do_not_write_or_disclose(self):
        for text, ref in (
            ("비공개\n내용", "근거"),
            ("사실", "비공개\n근거"),
            ("----- 기록할 내용 시작 -----", ""),
            ("사실", "----- 기록할 내용 끝 -----"),
        ):
            before = self.snapshot()
            invalid_fact_rc, invalid_fact_out, invalid_fact_err, tracker = self.run_cli(
                ["fact", "add", text, "--ref", ref]
            )
            invalid_fact_writes = [call for call in self.plane.calls if call[0].startswith(("create", "update"))]
            self.assertEqual((invalid_fact_rc, invalid_fact_out, invalid_fact_writes), (1, "", []))
            invalid_raw_field = text if "\n" in text or text.startswith("-----") else ref
            self.assertNotIn(invalid_raw_field, invalid_fact_err)
            self.assertEqual(self.snapshot(), before)
            tracker.assert_not_called()

    def test_exposure_checks_title_and_fact_reference_before_writes(self):
        secret = ".".join(("10", "20", "30", "40"))
        for args in (
            ["fact", "add", "사실", "--ref", secret],
            ["fact", "add", secret],
            ["decide", secret, "--project", "*", "--body-file", str(self.body)],
        ):
            before = self.snapshot()
            rc, out, _, _ = self.run_cli(args)
            self.assertEqual((rc, out, self.snapshot()), (4, "", before))
            self.assertEqual(self.plane.calls, [])
        self.file_config()
        for args in (
            ["fact", "add", "사실", "--ref", secret],
            ["decide", secret, "--project", "*", "--body-file", str(self.body)],
        ):
            before = self.snapshot()
            rc, out, _, _ = self.run_cli(args)
            self.assertEqual((rc, out, self.snapshot()), (4, "", before))
            self.assertEqual(self.plane.calls, [])

    def test_decision_identifier_collision_reuses_loaded_document(self):
        collision = "D-" + date.today().strftime("%y%m%d") + "-aaaa"
        doc = self.docs.require_container(self.key, "DECISION")
        self.docs.append_section(doc, collision + " 기존", "<p>이전</p>")
        self.plane.calls.clear()
        with (
            patch("secrets.token_hex", side_effect=["aaaa", "bbbb"]) as random_hex,
            patch.object(self.docs, "require_container", wraps=self.docs.require_container) as read_doc,
        ):
            rc, out, err, _ = self.run_cli(["decide", "제목", "--project", self.key, "--body-file", str(self.body)])
        self.assertEqual((rc, err, random_hex.call_count), (0, "", 2))
        self.assertIn("D-" + date.today().strftime("%y%m%d") + "-bbbb", out)
        read_doc.assert_called_once_with(self.key, "DECISION")

    def test_missing_default_and_bad_title_have_no_remote_writes(self):
        self.memory_profile(default=False)
        rc, out, _, _ = self.run_cli(["decide", "제목", "--project", "*", "--body-file", str(self.body)])
        self.assertEqual((rc, out, self.plane.calls), (1, "", []))
        self.memory_profile()
        for bad_project in ("비공개\n대상", "----- 기록할 내용 끝 -----"):
            rc, out, err, _ = self.run_cli(["decide", "제목", "--project", bad_project, "--body-file", str(self.body)])
            self.assertEqual((rc, out, self.plane.calls), (1, "", []))
            self.assertNotIn(bad_project, err)
        for title in ("제목\n비공개", "----- 기록할 내용 시작 -----"):
            rc, out, err, _ = self.run_cli(["decide", title, "--project", self.key, "--body-file", str(self.body)])
            self.assertEqual((rc, out), (1, ""))
            self.assertNotIn(title, err)
            self.assertFalse(any(call[0] == "update_item_description" for call in self.plane.calls))

    def test_decision_guards_and_remote_failure(self):
        before = self.snapshot()
        for body in (
            "첫 줄\n----- 기록할 내용 시작 -----\n끝",
            "----- 기록할 내용 끝 -----",
            "앞\n  ----- 기록할 내용 시작 -----  \n뒤",
            "\t----- 기록할 내용 끝 ----- ",
        ):
            self.body.write_text(body, encoding="utf-8")
            rc, out, err, _ = self.run_cli(["decide", "제목", "--project", "*", "--body-file", str(self.body)])
            self.assertEqual((rc, out, self.snapshot()), (1, "", before))
            self.assertNotIn(body, err)
            self.assertEqual(self.plane.calls, [])
        self.body.write_text("<p>본문</p>", encoding="utf-8")
        rc, out, _, _ = self.run_cli(["decide", "제목", "--project", "UNKNOWN", "--body-file", str(self.body)])
        self.assertEqual((rc, out, self.plane.calls), (1, "", []))
        self.memory_profile(entry=False)
        rc, _, err, _ = self.run_cli(["decide", "제목", "--project", "*", "--body-file", str(self.body)])
        self.assertEqual(rc, 1)
        self.assertIn("repos", err)
        self.memory_profile()
        self.plane.fail_on["update_item_description"] = UnavailableError("down")
        rc, out, _, _ = self.run_cli(["decide", "제목", "--project", "*", "--body-file", str(self.body)])
        self.assertEqual((rc, out), (2, ""))
        self.plane.fail_on.clear()
        self.plane.calls.clear()
        plane_decide_rc, _, _, _ = self.run_cli(["decide", "제목", "--project", "*", "--body-file", str(self.body)])
        self.memory_profile(tracker="linear", entry=False)
        self.plane.calls.clear()
        linear_decide_rc, _, _, _ = self.run_cli(["decide", "제목", "--project", "*", "--body-file", str(self.body)])
        self.assertEqual((plane_decide_rc, linear_decide_rc), (0, 5))
        self.assertEqual(self.plane.calls, [])


if __name__ == "__main__":
    unittest.main()
