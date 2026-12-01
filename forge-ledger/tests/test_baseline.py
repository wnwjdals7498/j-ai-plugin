"""Tools and deterministic environment for the behavior baseline."""

from __future__ import annotations

import io
import itertools
import json
import os
import re
import subprocess
import tempfile
import time
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from ledger.cli import main
from tests.fakes import FakePlaneServer
from tests.hub_fakes import FakeGiteaServer

BASELINE_DIR = Path(__file__).resolve().parent / "baseline"
FIXED_TIMESTAMPS = frozenset(("2026-11-20T09:05:00+00:00", "2026-11-20T09:06:00+00:00"))
FIXED_TIMES = frozenset(("09:05", "09:06"))
FIXED_MONTHS = frozenset(("2026-11",))
_HEX_ID = re.compile(r"(?<![0-9a-f])[0-9a-f]{32}(?![0-9a-f])")
_NOW = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00")
_TIME = re.compile(r"(?<![\d:T+-])\d{2}:\d{2}(?![\d:])")
_MONTH = re.compile(r"(?<![\d-])\d{4}-(0[1-9]|1[0-2])(?!-?\d)")


class IdMap:
    """Map each locally created worklog ID to its own stable placeholder."""

    def __init__(self, ids, *, tmp="", plane="", gitea=""):
        self.ids = list(ids)
        self.tmp = tmp
        self.plane = plane
        self.gitea = gitea
        if len(set(self.ids)) != len(self.ids) or len({value[:8] for value in self.ids}) != len(self.ids):
            raise AssertionError("Duplicate worklog ID or eight-character prefix")
        if any(not _HEX_ID.fullmatch(value) for value in self.ids):
            raise AssertionError("Invalid worklog ID")

    @classmethod
    def from_local_log(cls, state_dir):
        ids = []
        for path in sorted((Path(state_dir) / "worklog").glob("*.jsonl")):
            for line in path.read_text(encoding="utf-8").splitlines():
                ids.append(json.loads(line)["id"])
        return cls(
            ids,
            tmp=os.environ.get("FORGE_BASELINE_TMP", ""),
            plane=os.environ.get("FORGE_LEDGER_PLANE_URL", ""),
            gitea=os.environ.get("FORGE_LEDGER_GITEA_URL", ""),
        )


def normalize(text: str, ids: IdMap) -> str:
    for value, replacement in ((ids.plane, "<PLANE>"), (ids.gitea, "<GITEA>"), (ids.tmp, "<TMP>")):
        if value:
            text = text.replace(value, replacement)
    for number, value in enumerate(ids.ids, 1):
        text = text.replace(value, f"<ID{number}>")
    for number, value in enumerate(ids.ids, 1):
        text = re.sub(rf"(?<![0-9a-f]){value[:8]}(?![0-9a-f])", f"<ID{number}:8>", text)
    if _HEX_ID.search(text):
        raise AssertionError("Unmapped 32-character hexadecimal ID")
    text = _NOW.sub(lambda match: match.group() if match.group() in FIXED_TIMESTAMPS else "<NOW>", text)
    today = date.today()
    text = text.replace("D-" + today.strftime("%y%m%d"), "D-<YMD>")
    text = text.replace(today.isoformat(), "<TODAY>")
    text = _TIME.sub(lambda match: match.group() if match.group() in FIXED_TIMES else "<HM>", text)
    text = _MONTH.sub(lambda match: match.group() if match.group() in FIXED_MONTHS else "<YM>", text)
    text = re.sub(r"head=[0-9a-f]{7}", "head=<HEAD>", text)
    return re.sub(r"\d+분 전", "<N>분 전", text)


def normalize_hub(text: str, ids: IdMap) -> str:
    text = normalize(text, ids)
    text = re.sub(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z", "<TS>", text)
    text = re.sub(r'("duration_ms":\s*)\d+', r"\g<1>0", text)
    text = re.sub(r"\d+일", "<N>일", text)
    return re.sub(r'("(?:gate_days|oldest_days)":\s*)-?\d+', r"\g<1><N>", text)


def assert_golden(name: str, text: str) -> None:
    path = BASELINE_DIR / f"{name}.txt"
    if os.environ.get("FORGE_BASELINE_UPDATE") == "1":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return
    try:
        expected = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise AssertionError(f"Missing baseline: {path}") from exc
    unittest.TestCase().assertMultiLineEqual(expected, text)


def _request_line(request, ids: IdMap) -> str:
    if isinstance(request, tuple):
        method, path = request[:2]
        body = None  # Gitea's fake records headers, not a request body.
    else:
        method, path, body = request.method, request.path, request.json
    payload = "-" if body is None else json.dumps(body, ensure_ascii=False)
    return normalize(f"{method} {path} {payload}", ids)


def assert_requests(name: str, requests, ids: IdMap) -> None:
    lines = [_request_line(request, ids) for request in requests]
    path = BASELINE_DIR / f"{name}.txt"
    if os.environ.get("FORGE_BASELINE_UPDATE") == "1":
        assert_golden(name, "".join(line + "\n" for line in lines))
        return
    try:
        expected = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError as exc:
        raise AssertionError(f"Missing baseline: {path}") from exc
    test = unittest.TestCase()
    test.assertEqual(
        [line for line in expected if not line.startswith("GET ")],
        [line for line in lines if not line.startswith("GET ")],
    )
    remaining = iter(expected)
    for line in lines:
        if not any(candidate == line for candidate in remaining):
            raise AssertionError(f"Request missing or out of order: {line}")


class BaselineTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name).resolve()
        self.repo = self.tmp / "sample-app"
        self.repo.mkdir()
        self.state_dir = self.tmp / "state"
        self.empty_state_dir = self.tmp / "empty-state"
        self.empty_state_dir.mkdir()
        self.plane = FakePlaneServer(stable_ids=True)
        self.addCleanup(self.plane.close)
        self.gitea = FakeGiteaServer()
        self.addCleanup(self.gitea.close)
        self.server = self.plane
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("FORGE_LEDGER_", "XDG_", "GIT_CONFIG_"))
        }
        env.update(
            {
                "TZ": "UTC",
                "HOME": str(self.tmp / "home"),
                "XDG_CONFIG_HOME": str(self.tmp / "config"),
                "XDG_CACHE_HOME": str(self.tmp / "cache"),
                "XDG_DATA_HOME": str(self.tmp / "data"),
                "XDG_STATE_HOME": str(self.tmp / "xdg-state"),
                "XDG_RUNTIME_DIR": str(self.tmp / "runtime"),
                "XDG_CONFIG_DIRS": str(self.tmp / "config-dirs"),
                "XDG_DATA_DIRS": str(self.tmp / "data-dirs"),
                "FORGE_BASELINE_TMP": str(self.tmp),
                "FORGE_LEDGER_STATE_DIR": str(self.state_dir),
                "FORGE_LEDGER_WORKLOG_HOST": "basehost",
                "FORGE_LEDGER_PLANE_URL": self.plane.base_url,
                "FORGE_LEDGER_GITEA_URL": self.gitea.base_url,
                "FORGE_LEDGER_PLANE_WORKSPACE": "forge",
                "GIT_CONFIG_NOSYSTEM": "1",
            }
        )
        old_tz = os.environ.get("TZ")

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        decision_ids = itertools.count(0xABCD)
        for patcher in (
            patch.dict(os.environ, env, clear=True),
            patch("socket.gethostname", return_value="basehost"),
            patch("secrets.token_hex", side_effect=lambda size: f"{next(decision_ids):04x}"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        time.tzset()
        previous = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, previous)
        self.env = os.environ

    def run_cli(self, *args, env=None):
        # Each command uses a fresh test-only rate window.
        for path in self.state_dir.glob("plane-rate-*.json"):
            path.unlink()
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(args), env=self.env if env is None else env)
        return code, out.getvalue(), err.getvalue()

    @contextmanager
    def hook_popen(self):
        with patch("subprocess.Popen") as popen:
            yield popen

    def assert_golden(self, name, text):
        assert_golden(name, text)

    def assert_requests(self, name, requests, ids):
        assert_requests(name, requests, ids)

    def init_project(self, *, app=False):
        self.env["FORGE_LEDGER_PLANE_TOKEN"] = "fixture"
        result = self.run_cli("init")
        self.assertEqual(result[0], 0, result)
        if app:
            created = self.run_cli("plan", "new", "앱 첫 출시", "--key", "APP")
            self.assertEqual(created[0], 0, created)
        for project_id in self.plane.projects:
            self.plane.states[project_id] = [
                {"id": f"st-{group}", "group": group}
                for group in ("backlog", "unstarted", "started", "completed", "cancelled")
            ]
        return result

    def project_id(self, key):
        return next(pid for pid, project in self.plane.projects.items() if project["identifier"] == key)

    def snapshot(self, name, results):
        ids = IdMap.from_local_log(self.state_dir)
        text = json.dumps(results, ensure_ascii=False, indent=2) + "\n"
        self.assert_golden(name, normalize(text, ids))
        self.assert_requests(name + "_requests", self.plane.requests, ids)

    def seed_item(self, pid, number, name, *, state="unstarted", labels=None, **extra):
        item_id = f"item-{number}"
        item = {
            "id": item_id,
            "sequence_id": number,
            "name": name,
            "state": f"st-{state}",
            "labels": labels or [],
            "assignees": [],
            "description_html": "<p>작업</p>",
            "updated_at": "2026-11-23T00:00:00Z",
        }
        item.update(extra)
        self.plane.items.setdefault(pid, {})[item_id] = item
        return item_id

    def test_init_plan_decide(self):
        results = [["init", self.init_project()]]
        commands = [
            ("plan", "new", "앱 첫 출시", "--key", "APP"),
            ("plan", "get", "APP", "PRD1"),
        ]
        for command in commands:
            result = self.run_cli(*command)
            self.assertEqual(result[0], 0, result)
            results.append([command, result])
        pid = self.project_id("APP")
        self.plane.states[pid] = [
            {"id": f"st-{group}", "group": group}
            for group in ("backlog", "unstarted", "started", "completed", "cancelled")
        ]
        body = self.tmp / "body.html"
        body.write_text("<p>첫 출시 내용</p>", encoding="utf-8")
        commands = [
            ("plan", "put", "APP", "PRD1", "--from", str(body)),
            ("plan", "check", "--project", "APP"),
            ("plan", "check", "--project", "APP", "--json"),
            ("decide", "첫 결정", "--project", "APP", "--body-file", str(body)),
        ]
        for index, command in enumerate(commands):
            result = self.run_cli(*command)
            self.assertEqual(result[0], 1 if index in (1, 2) else 0, result)
            results.append([command, result])
        for filename in ("ledger.yml", "history.md"):
            results.append([filename, (self.repo / ".ledger" / filename).read_text(encoding="utf-8")])
        self.snapshot("init_plan_decide", results)

    def test_plan_check_corpus(self):
        self.init_project(app=True)
        pid = self.project_id("APP")
        containers = {
            "PRD": "[계획서] PRD",
            "IMPL7": "[계획서] 구현 7 단계별 범위",
        }
        items = {
            name: next(item for item in self.plane.items[pid].values() if item["name"] == title)
            for name, title in containers.items()
        }
        originals = {name: item["description_html"] for name, item in items.items()}
        cases = json.loads((BASELINE_DIR / "input" / "check_corpus.json").read_text(encoding="utf-8"))
        results = []
        for case in cases:
            for name, item in items.items():
                item["description_html"] = originals[name]
            html = case["html"].replace("SECRET_PATTERN_PLACEHOLDER", "plane_" + "api_" + "a" * 32)
            items[case["container"]]["description_html"] = html
            result = self.run_cli("plan", "check", "--project", "APP", "--json")
            self.assertIn(result[0], (1, 4), result)
            self.assertTrue(result[1], result)
            results.append([case["name"], result])
        self.snapshot("plan_check_corpus", results)

    def test_work_cycle(self):
        subprocess.run(["git", "init", "--quiet"], cwd=self.repo, check=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=fixture",
                "-c",
                "user.email=fixture",
                "commit",
                "--quiet",
                "--allow-empty",
                "-m",
                "init",
            ],
            cwd=self.repo,
            check=True,
        )
        self.init_project()
        pid = self.project_id("SAMPM")
        self.plane.labels[pid].append({"id": "label-other", "name": "일반"})
        self.seed_item(pid, 2, "작업 하나", labels=["label-other"])
        self.seed_item(pid, 3, "작업 둘")
        self.seed_item(pid, 4, "작업 셋")
        busy = self.seed_item(pid, 5, "점유 작업", assignees=["other"])
        self.seed_item(pid, 6, "착수 없는 작업")
        recent = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(timespec="seconds")
        self.plane.comments[busy] = [
            {
                "id": "busy-comment",
                "actor": "other",
                "created_at": recent,
                "comment_html": "<p>[착수] other " + recent + "</p>",
            }
        ]
        commands = [
            ("start", "SAMPM-2"),
            ("note", "SAMPM-2", "--did", "따옴표 \" ' < &", "--next", "다음"),
            ("verify", "SAMPM-2", "--cmd", "true", "--exit", "0", "--limits", "x"),
            ("end", "SAMPM-2", "--pause"),
            ("start", "SAMPM-2"),
            ("end", "SAMPM-2", "--done", "--result", "완료", "--unverified", "y"),
            ("start", "SAMPM-3"),
            ("end", "SAMPM-3", "--fail", "--cause", "a", "--fix", "b"),
            ("start", "SAMPM-4"),
            ("end", "SAMPM-4", "--skip", "--reason", "c"),
            ("start", "SAMPM-5"),
            ("end", "SAMPM-6", "--pause"),
        ]
        results = []
        for index, command in enumerate(commands):
            result = self.run_cli("work", *command)
            self.assertEqual(result[0], 1 if index >= 10 else 0, (command, result))
            results.append([command, result])
        self.snapshot("work_cycle", results)

    def test_next(self):
        self.init_project()
        pid = self.project_id("SAMPM")
        self.plane.labels[pid].extend(
            [
                {"id": "label-paused", "name": "paused"},
                {"id": "label-blocked", "name": "blocked"},
            ]
        )
        active = self.seed_item(pid, 2, "진행 중", state="started", assignees=["user-1"])
        self.plane.comments[active] = [
            {
                "id": "note-1",
                "actor": "user-1",
                "created_at": "2026-11-20T09:05:00Z",
                "comment_html": "<p>[인계] did: 첫째 / next: 둘째</p>",
            },
            {
                "id": "note-2",
                "actor": "user-1",
                "created_at": "2026-11-20T09:06:00Z",
                "comment_html": "<p>[인계] did: 둘째 / next: 셋째</p>",
            },
        ]
        for number in range(3, 6):
            self.seed_item(pid, number, f"착수 가능 {number}")
        self.seed_item(pid, 6, "중지", labels=["label-paused"])
        self.seed_item(pid, 7, "차단", labels=["label-blocked"])
        parent = self.seed_item(pid, 8, "부모")
        self.seed_item(pid, 9, "자식", parent=parent)
        self.seed_item(pid, 10, "미해결 차단", description_html="<p>차단: pmt:x, pmt:y</p>")
        self.seed_item(pid, 11, "해결 차단", description_html="<p>차단: pmt:x</p>")
        self.seed_item(pid, 12, "완료", state="completed", external_source="forge-ledger-pmt", external_id="pmt:x")
        history = self.repo / ".ledger" / "history.md"
        with history.open("a", encoding="utf-8") as stream:
            for n in range(1, 5):
                stream.write(f"2026-11-20 | decision | D{n} | SAMPM | 결정 {n} | 근거\n")
        facts = self.repo / ".ledger" / "facts.md"
        facts.write_text(
            "# 사실\n\n| ID | 상태 | 생성 | 내용 | 출처 |\n| --- | --- | --- | --- | --- |\n"
            + "".join(f"| F{n} | Active | 2026-11-20 | 사실 {n} | 근거 |\n" for n in range(1, 5)),
            encoding="utf-8",
        )
        result = self.run_cli("next")
        self.assertEqual(result[0], 0, result)
        self.snapshot("next", [["next", result]])

    def test_normalize_keeps_offsets_and_fixed_times(self):
        ids = IdMap.from_local_log(self.empty_state_dir)
        for sample, expected in (
            ("x +09:00", "x +09:00"),  # 양수 시간대
            ("x -05:00", "x -05:00"),  # 음수 시간대
            ("2026-01-01T09:30:00+09:00", "2026-01-01T09:30:00+09:00"),
            ("2026-01-01T09:30:00-05:00", "2026-01-01T09:30:00-05:00"),
            ("at 09:05 done", "at 09:05 done"),  # 고정 HH:MM
            ("at 09:30 done", "at <HM> done"),  # 일반 HH:MM
        ):
            with self.subTest(sample=sample):
                self.assertEqual(normalize(sample, ids), expected)
