"""Command and profile selection contracts."""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ledger.flows import Repo
from ledger.profiles import load_profiles, profiles_path
from ledger.settings import select_profile, selected_remote
from tests.platform_support import home_env, posix_only


class SelectionContractTest(unittest.TestCase):
    def test_remote_query_only_when_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()  # Windows 8.3 짧은 이름 대신 Repo.at이 돌려줄 긴 이름
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            url = "https://example.invalid/group/repo.git"
            subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", url], check=True)
            path = root / "profiles.yml"
            env = {**home_env(root), "FORGE_LEDGER_PROFILES_FILE": str(path)}
            self.assertFalse(path.exists())
            self.assertEqual(profiles_path(env), path)
            missing = select_profile(Repo.at(repo), load_profiles(env), env)
            self.assertEqual((missing.name, missing.reason), ("default", "default"))
            for include_remote in (False, True):
                other = root / "other"
                rules = f"  - path: '{other}'\n    profile: other\n"
                if include_remote:
                    rules += '  - remote: "host.invalid/*"\n    profile: other\n'
                path.write_text(
                    "profiles:\n  other:\n    storage: repo-ledger\n    worklog: plane\n"
                    "    tracker:\n      kind: plane\n    forge:\n      kind: gitea\n"
                    "rules:\n" + rules,
                    encoding="utf-8",
                )
                calls = []

                def observe(actual_root):
                    result = selected_remote(actual_root)
                    calls.append((actual_root, result))
                    return result

                with patch("ledger.settings.selected_remote", side_effect=observe):
                    selection = select_profile(Repo.at(repo), load_profiles(env), env)
                self.assertEqual((selection.name, selection.reason), ("default", "default"))
                self.assertEqual(calls, [(repo, url)] if include_remote else [])
            subprocess.run(["git", "-C", str(repo), "remote", "remove", "origin"], check=True)
            calls = []
            with patch("ledger.settings.selected_remote", side_effect=observe):
                selection = select_profile(Repo.at(repo), load_profiles(env), env)
            self.assertEqual((selection.name, selection.reason), ("default", "default"))
            self.assertEqual(calls, [(repo, None)])


class DocumentExampleTest(unittest.TestCase):
    def test_document_yaml_is_executable(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from ledger.cli import main
        from tests.fakes import FakePlaneServer

        document = Path(__file__).resolve().parents[2] / "plugins/forge-ledger/docs/profiles.md"
        yaml = document.read_text(encoding="utf-8").split("```yaml\n", 1)[1].split("\n```", 1)[0]
        with tempfile.TemporaryDirectory() as tmp, FakePlaneServer() as server:
            root = Path(tmp)
            repo = root / "profile-test" / "sample"
            repo.mkdir(parents=True)
            path = root / "profiles.yml"
            path.write_text(yaml, encoding="utf-8")
            env = {
                **home_env(root),
                "FORGE_LEDGER_PROFILES_FILE": str(path),
                "FORGE_LEDGER_STATE_DIR": str(root / "state"),
                "FORGE_LEDGER_PLANE_URL": server.base_url,
                "FORGE_LEDGER_PLANE_WORKSPACE": "forge",
                "FORGE_LEDGER_PLANE_TOKEN": "fixture",
            }
            before = snapshot(repo)
            for args, expected in ((["profile", "show"], "sample"), (["fact", "add", "문서 예시"], "문서 예시")):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    rc = main(["--repo", str(repo), *args], env)
                self.assertEqual(rc, 0, err.getvalue())
                self.assertIn(expected, out.getvalue())
                lines = out.getvalue().splitlines()
                if args[0] == "profile":
                    self.assertIn("프로필: sample (저장소 항목)", lines)
                    self.assertIn("저장 방식: agent-memory", lines)
                else:
                    self.assertEqual(lines[0], "forge-ledger: 파일에 쓰지 않았다. 아직 저장되지 않은 기록이다.")
                self.assertEqual(snapshot(repo), before)


def json_string_fields(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from json_string_fields(item)
    elif isinstance(value, list):
        for item in value:
            yield from json_string_fields(item)


def snapshot(root):
    if not root.exists():
        return {}
    return {
        str(p.relative_to(root)): ("file", p.read_bytes()) if p.is_file() else ("dir", b"")
        for p in root.rglob("*")
        if ".git" not in p.relative_to(root).parts
    }


@posix_only  # 동결 기준값 BaselineTest.setUp을 재사용한다(time.tzset, 좁힌 환경)
class RecordCommandsTest(unittest.TestCase):
    def setUp(self):
        from tests import test_baseline

        test_baseline.BaselineTest.setUp(self)

    from tests.test_baseline import BaselineTest as _helpers

    run_cli = _helpers.run_cli
    init_project = _helpers.init_project
    project_id = _helpers.project_id
    seed_item = _helpers.seed_item
    git = _helpers.git
    make_repo = _helpers.make_repo
    del _helpers

    def test_record_commands_and_pending_queue(self):
        self.run_scenario(False)

    def test_separate_tracker_and_worklog_servers(self):
        self.run_scenario(True)

    def run_scenario(self, split):
        import os
        from tests.fakes import FakePlaneServer
        from datetime import datetime, timezone
        from ledger.worklog import LocalLog, new_entry
        from ledger.worklog_plane import parse_comment

        self.make_repo()
        self.init_project()
        pid = self.project_id("SAMPM")
        self.seed_item(pid, 91, "계약 작업")
        self.assertEqual(self.run_cli("log", "init")[0], 0)
        body = self.tmp / "decision.html"
        body.write_text("<p>결정 본문</p>", encoding="utf-8")
        secret_body = self.tmp / "secret.html"
        secret = "plane_" + "api_" + "a" * 32
        secret_body.write_text("<p>" + secret + "</p>", encoding="utf-8")

        def reject_secrets():
            for args, expected in (
                (("fact", "add", secret), 4),
                (("decide", "결정", "--project", "SAMPM", "--body-file", str(secret_body)), 4),
                (("log", "add", secret), 1),
            ):
                offsets = (len(self.plane.requests), len(standard.requests))
                result = self.run_cli(*args)
                self.assertEqual((result[0], result[1]), (expected, ""), result)
                self.assertIn("기록 거부: plane_token" if args[0] == "log" else "비밀값 감지: plane_token", result[2])
                self.assertEqual((len(self.plane.requests), len(standard.requests)), offsets)

        standard = self.plane
        reject_secrets()
        commands = [
            ("fact", "add", "계약 사실"),
            ("decide", "계약 결정", "--project", "SAMPM", "--body-file", str(body)),
            ("log", "add", "--at", "2026-11-20T09:05:00+00:00", "계약 일지"),
            ("next",),
            ("log", "sync"),
        ]
        results = []
        file_requests = []
        file_snapshots = []
        file_pending = None
        for command in commands:
            offset = len(self.plane.requests)
            results.append(self.run_cli(*command))
            file_requests.append(self.plane.requests[offset:])
            if command[:2] == ("log", "add"):
                file_pending = len(LocalLog(self.state_dir).pending("forge"))
            file_snapshots.append((snapshot(self.repo), snapshot(self.state_dir / "worklog")))
        self.assertEqual([result[0] for result in results], [0, 0, 0, 0, 0], results)
        self.assertIn("F1", results[0][1])
        self.assertIn("계약 사실", (self.repo / ".ledger/facts.md").read_text(encoding="utf-8"))
        self.assertIn("계약 결정", (self.repo / ".ledger/history.md").read_text(encoding="utf-8"))
        self.assertIn("기록:", results[2][1])
        self.assertIn("계약 작업", results[3][1])
        self.assertEqual(file_pending, 0)
        self.assertIn(f"전송 {file_pending}건, 미전송 0건", results[4][1])
        self.assertIn("결정 기록 완료: D-", results[1][1])
        self.assertIn("plane:SAMPM-", (self.repo / ".ledger/history.md").read_text(encoding="utf-8"))
        self.assertEqual(len([r for r in file_requests[1] if r.method == "PATCH"]), 1)
        file_comments = [
            parse_comment(r.json, "forge")
            for r in file_requests[2]
            if r.method == "POST" and isinstance(r.json, dict) and "comment_html" in r.json
        ]
        self.assertEqual(len(file_comments), 1)
        self.assertIsNotNone(file_comments[0])
        self.assertEqual(file_comments[0].text, "계약 일지")
        sync_comments = [
            r for r in file_requests[4] if r.method == "POST" and isinstance(r.json, dict) and "comment_html" in r.json
        ]
        self.assertEqual(len(sync_comments), file_pending)
        self.assertNotEqual(file_snapshots[0][0], file_snapshots[1][0])
        standard = self.plane
        if split:
            standard = FakePlaneServer(stable_ids=True)
            self.addCleanup(standard.close)
            self.env["FORGE_LEDGER_PLANE_URL"] = standard.base_url
            self.env["FORGE_LEDGER_PLANE_TOKEN"] = "personal-fixture"
            self.assertEqual(self.run_cli("log", "init")[0], 0)
            self.env["TRACKER_FIXTURE_TOKEN"] = "tracker-fixture"
        memory = self.tmp / "memory"
        memory.mkdir()
        subprocess.run(["git", "init", "-q", str(memory)], check=True)
        config = self.tmp / "profiles.yml"
        connection = f"      url: {self.plane.base_url}\n      token_env: TRACKER_FIXTURE_TOKEN\n" if split else ""
        config.write_text(
            f"""profiles:
  memory:
    storage: agent-memory
    worklog: agent-memory
    tracker:
      kind: plane
{connection}    forge:
      kind: gitea
    instructions:
      record: ["저장 {{kind}}"]
      search: "찾기 {{repo}}"
repos:
  - path: '{memory}'
    profile: memory
    tracker: plane
    forge: gitea
    plane:
      projects:
        - key: SAMPM
          title: 계약
          default: true
""",
            encoding="utf-8",
        )
        self.env["FORGE_LEDGER_PROFILES_FILE"] = str(config)
        local = LocalLog(self.state_dir)
        personal = new_entry("개인 대기 기록", source="manual", env=self.env, now=datetime.now(timezone.utc))
        local.append(personal)
        before = (snapshot(memory), snapshot(self.state_dir / "worklog"))
        os.chdir(memory)
        reject_secrets()
        self.assertEqual((snapshot(memory), snapshot(self.state_dir / "worklog")), before)
        if split:
            config_bytes = config.read_bytes()
            count = len(standard.requests)
            config.write_text("profiles: [broken", encoding="utf-8")
            rejected = self.run_cli("log", "add", "판정 실패 기록")
            self.assertEqual(rejected[0], 1)
            self.assertEqual(rejected[1], "")
            self.assertIn("작업 일지 명령 실패: ValueError", rejected[2])
            self.assertEqual(len(standard.requests), count)
            self.assertEqual(snapshot(self.state_dir / "worklog"), before[1])
            config.write_bytes(config_bytes)

        start = len(self.plane.requests)
        worklog_pid = next(pid for pid, project in self.plane.projects.items() if project["identifier"] == "WLOG")
        standard_start = len(standard.requests)
        memory_results = []
        for command, expected in zip(commands[:4], ("계약 사실", "계약 결정", "계약 일지", "계약 작업")):
            command_offset = len(self.plane.requests)
            result = self.run_cli(*command)
            memory_results.append(result)
            self.assertEqual(result[0], 0, result)
            self.assertIn(expected, result[1])
            actual_requests = [(r.method, r.path) for r in self.plane.requests[command_offset:]]
            project_list = "/api/v1/workspaces/forge/projects/?per_page=100"
            project_path = f"/api/v1/workspaces/forge/projects/{pid}"
            items = project_path + "/work-items/?per_page=100"
            decision = next(r.path for r in file_requests[1] if r.method == "PATCH")
            allowed_requests = {
                "fact": [],
                "log": [],
                "decide": [
                    ("GET", project_list),
                    ("GET", items),
                    ("GET", decision),
                    ("GET", decision),
                    ("PATCH", decision),
                ],
                "next": [
                    ("GET", project_list),
                    ("GET", items),
                    ("GET", project_path + "/states/?per_page=100"),
                    ("GET", project_path + "/labels/?per_page=100"),
                    ("GET", project_path + "/work-items/item-91/relations/"),  # 3B: 선행 확인용 관계 조회
                ],
            }
            self.assertEqual(actual_requests, allowed_requests[command[0]])
            self.assertEqual((snapshot(memory), snapshot(self.state_dir / "worklog")), before)
            worklog_requests = [
                r
                for r in self.plane.requests[start:]
                if f"/projects/{worklog_pid}/" in r.path or "/users/me/" in r.path
            ]
            self.assertEqual(worklog_requests, [])
            if split:
                self.assertEqual(len(standard.requests), standard_start)
        self.assertEqual([result[0] for result in memory_results], [0, 0, 0, 0], memory_results)
        if split:
            self.assertNotEqual(self.plane.base_url, standard.base_url)
            self.assertEqual(len(standard.requests), standard_start)
            self.assertTrue(self.plane.requests[start:])
            self.assertTrue(all(r.headers.get("X-API-Key") == "tracker-fixture" for r in self.plane.requests[start:]))
        for result, kind, expected in zip(
            memory_results[:3], ("사실", "이력", "작업 일지"), ("계약 사실", "계약 결정", "계약 일지")
        ):
            lines = result[1].splitlines()
            self.assertEqual(lines[0], "forge-ledger: 파일에 쓰지 않았다. 아직 저장되지 않은 기록이다.")
            content = lines[lines.index("----- 기록할 내용 시작 -----") + 1 : lines.index("----- 기록할 내용 끝 -----")]
            self.assertIn(f"종류: {kind}", content)
            self.assertTrue(any(expected in line for line in content))
        decision_lines = memory_results[1][1].splitlines()
        decision_content = decision_lines[
            decision_lines.index("----- 기록할 내용 시작 -----") + 1 : decision_lines.index(
                "----- 기록할 내용 끝 -----"
            )
        ]
        self.assertIn("<p>결정 본문</p>", decision_content)
        self.assertIn("찾기 memory", memory_results[3][1].splitlines())
        requests = self.plane.requests[start:]
        updates = [r for r in requests if r.method == "PATCH"]
        self.assertEqual(len(updates), 1)
        log_files_before = {p.name: p.read_bytes() for p in (self.state_dir / "worklog").glob("*.jsonl")}
        sent_before = dict(local._sent())
        sync_start = len(standard.requests)
        tracker_before_sync = len(self.plane.requests)
        sync = self.run_cli(*commands[4])
        self.assertEqual(sync[0], 0, sync)
        self.assertIn("전송 1건, 미전송 0건", sync[1])
        self.assertEqual(local.pending("forge"), [])
        self.assertEqual(set(local._sent()) - set(sent_before), {personal.id})
        self.assertEqual(
            {p.name: p.read_bytes() for p in (self.state_dir / "worklog").glob("*.jsonl")}, log_files_before
        )
        comments = [
            r.json
            for r in standard.requests[sync_start:]
            if r.method == "POST"
            and isinstance(r.json, dict)
            and "comment_html" in r.json
            and r.json.get("external_source") == "forge-ledger-worklog"
        ]
        self.assertEqual([comment["external_id"] for comment in comments], [personal.id])
        parsed = parse_comment(comments[0], "forge")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.text, personal.text)
        if split:
            self.assertTrue(
                all(r.headers.get("X-API-Key") == "personal-fixture" for r in standard.requests[sync_start:])
            )
        if split:
            self.assertEqual(len(self.plane.requests), tracker_before_sync)
        for request in standard.requests[sync_start:]:
            for text in json_string_fields(request.json):
                self.assertNotIn("계약 일지", text)
        with self.assertRaises(AssertionError):
            for text in json_string_fields({"outer": [{"inner": "before 계약 일지 after"}]}):
                self.assertNotIn("계약 일지", text)
