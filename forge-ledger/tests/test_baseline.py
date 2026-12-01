"""Tools and deterministic environment for the behavior baseline."""

from __future__ import annotations

import io
import json
import os
import re
import tempfile
import time
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import date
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
        for patcher in (
            patch.dict(os.environ, env, clear=True),
            patch("socket.gethostname", return_value="basehost"),
            patch("secrets.token_hex", return_value="abcd"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        time.tzset()
        previous = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, previous)
        self.env = os.environ

    def run_cli(self, *args, env=None):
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
