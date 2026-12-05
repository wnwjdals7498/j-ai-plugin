from __future__ import annotations

import contextlib
import io
import re
import sys
import unittest
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType
from typing import Optional

from ledger.secrets import find_secrets

ROOT = Path(__file__).resolve().parent.parent
_CI_DIR = str(ROOT / "ci")
if _CI_DIR not in sys.path:
    sys.path.insert(0, _CI_DIR)

from windows_tests import EXCLUDED, main  # noqa: E402

WORKFLOW_PATH = ROOT.parent / ".gitea" / "workflows" / "pr-check.yml"
WINDOWS_WORKFLOW_PATH = ROOT.parent / ".github" / "workflows" / "forge-ledger-windows.yml"
GITATTRIBUTES_PATH = ROOT.parent / ".gitattributes"
WINDOWS_ACTIONS = {
    "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
    "actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065",
}
TAG_PATH = ROOT / "ci" / "image" / "TAG"
EXPECTED_JOBS = {"lint", "test", "secrets", "sast", "deps", "matrix", "install"}
PY39_JOBS = {"lint", "test"}
PY3X_JOBS = {"sast", "deps"}
UV_JOBS = PY39_JOBS | PY3X_JOBS
NO_CACHE_JOBS = {"secrets", "matrix", "install"}
CACHE_ACTION = "actions/cache@caa296126883cff596d87d8935842f9db880ef25"
EXPECTED_ACTIONS = {
    "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
    CACHE_ACTION,
}


def _read_workflow() -> str:
    return WORKFLOW_PATH.read_text(encoding="utf-8")


def _extract_job_blocks(text: str) -> dict[str, str]:
    jobs_match = re.search(r"^jobs:\s*\n(.*)\Z", text, re.MULTILINE | re.DOTALL)
    if jobs_match is None:
        return {}
    jobs_body = jobs_match.group(1)
    headers = list(re.finditer(r"^  ([a-zA-Z0-9_-]+):\s*$", jobs_body, re.MULTILINE))
    blocks: dict[str, str] = {}
    for idx, match in enumerate(headers):
        start = match.end()
        end = headers[idx + 1].start() if idx + 1 < len(headers) else len(jobs_body)
        blocks[match.group(1)] = jobs_body[start:end]
    return blocks


class TestWorkflow(unittest.TestCase):
    def test_name_and_trigger(self) -> None:
        text = _read_workflow()
        self.assertRegex(text, r"(?m)^name:\s*pr-check\s*$")
        self.assertRegex(text, r"(?m)^on:\s*$")
        self.assertRegex(text, r"(?m)^  pull_request:\s*$")
        self.assertRegex(text, r"(?m)^    types:\s*\[opened,\s*synchronize,\s*reopened\]\s*$")
        self.assertRegex(text, r"(?m)^    branches:\s*\[master\]\s*$")

    def test_permissions_read_only(self) -> None:
        text = _read_workflow()
        self.assertRegex(text, r"(?m)^permissions:\s*\n  contents:\s*read\s*$")
        self.assertNotIn("write", text.lower())

    def test_run_steps_use_subfolder(self) -> None:
        text = _read_workflow()
        self.assertRegex(text, r"(?m)^defaults:\n  run:\n    working-directory: forge-ledger$")
        self.assertEqual(text.count("working-directory:"), 1)

    def test_seven_jobs(self) -> None:
        text = _read_workflow()
        blocks = _extract_job_blocks(text)
        self.assertEqual(set(blocks.keys()), EXPECTED_JOBS)

    def test_container_tag_matches_tag_file(self) -> None:
        text = _read_workflow()
        tag = TAG_PATH.read_text(encoding="utf-8").strip()
        expected_image = f"forge-ledger-ci:{tag}"
        containers = re.findall(r"(?m)^\s+container:\s*(\S+)\s*$", text)
        self.assertEqual(len(containers), len(EXPECTED_JOBS))
        for image in containers:
            self.assertEqual(image, expected_image)

    def test_runs_on_label(self) -> None:
        text = _read_workflow()
        labels = re.findall(r"(?m)^\s+runs-on:\s*(\S+)\s*$", text)
        self.assertEqual(labels, ["forge-ci"] * len(EXPECTED_JOBS))

    def test_actions_pinned_by_sha(self) -> None:
        text = _read_workflow()
        uses = re.findall(r"(?m)^\s+(?:-\s+)?uses:\s*(\S+)\s*$", text)
        self.assertEqual(set(uses), EXPECTED_ACTIONS)
        self.assertEqual(len(uses), len(EXPECTED_JOBS) + len(UV_JOBS))

    def test_cache_keys_per_job(self) -> None:
        text = _read_workflow()
        blocks = _extract_job_blocks(text)
        for job_id in PY39_JOBS:
            block = blocks[job_id]
            with self.subTest(job=job_id):
                self.assertIn(CACHE_ACTION, block)
                self.assertRegex(block, r"(?m)^\s+path:\s*/root/\.cache/uv\s*$")
                self.assertIn(
                    "key: uv-py39-${{ hashFiles('forge-ledger/ci/requirements-py39.txt') }}",
                    block,
                )
        for job_id in PY3X_JOBS:
            block = blocks[job_id]
            with self.subTest(job=job_id):
                self.assertIn(CACHE_ACTION, block)
                self.assertRegex(block, r"(?m)^\s+path:\s*/root/\.cache/uv\s*$")
                self.assertIn(
                    "key: uv-py3x-${{ hashFiles('forge-ledger/ci/requirements-py3x.txt') }}",
                    block,
                )
        for job_id in NO_CACHE_JOBS:
            with self.subTest(job=job_id):
                self.assertIn(job_id, blocks)
                block = blocks[job_id]
                self.assertNotIn("actions/cache", block)
                self.assertNotIn("UV_CACHE_DIR", block)

    def test_each_job_runs_its_check(self) -> None:
        text = _read_workflow()
        blocks = _extract_job_blocks(text)
        self.assertEqual(set(blocks.keys()), EXPECTED_JOBS)
        for job_id in EXPECTED_JOBS:
            block = blocks[job_id]
            with self.subTest(job=job_id):
                self.assertRegex(block, rf"ci/run-checks\.sh\s+{re.escape(job_id)}\b")
                self.assertRegex(block, r"(?m)^\s+fetch-depth:\s*0\s*$")
                if job_id in UV_JOBS:
                    self.assertRegex(block, r"(?m)^\s+UV_CACHE_DIR:\s*/root/\.cache/uv\s*$")
        secrets_block = blocks["secrets"]
        self.assertIn("BASE_SHA: ${{ github.event.pull_request.base.sha }}", secrets_block)
        self.assertIn("HEAD_SHA: ${{ github.event.pull_request.head.sha }}", secrets_block)

    def test_no_secret_literals(self) -> None:
        text = _read_workflow()
        self.assertEqual(find_secrets(text), [])


def _windows_block() -> str:
    return _extract_job_blocks(WINDOWS_WORKFLOW_PATH.read_text(encoding="utf-8"))["windows"]


def _fail() -> None:
    raise AssertionError("가짜 실패")


class _FakeLoader(unittest.TestLoader):
    def __init__(self, suite: Optional[unittest.TestSuite] = None) -> None:
        super().__init__()
        self.loaded: list[str] = []
        self._suite = suite if suite is not None else unittest.TestSuite()

    def loadTestsFromNames(self, names: Sequence[str], module: Optional[ModuleType] = None) -> unittest.TestSuite:
        self.loaded.extend(names)
        return self._suite


def _run_main(loader: unittest.TestLoader) -> int:
    with contextlib.redirect_stderr(io.StringIO()):
        return main([], loader=loader)


def _modules(suite: unittest.TestSuite) -> set[str]:
    found: set[str] = set()
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            found |= _modules(test)
        else:
            found.add(type(test).__module__)
    return found


class TestWindowsWorkflow(unittest.TestCase):
    def test_windows_workflow_matrix(self) -> None:
        block = _windows_block()
        self.assertRegex(block, r"(?m)^    runs-on: windows-latest$")
        self.assertRegex(block, r'(?m)^        python: \["3\.9", "3\.10", "3\.11", "3\.12", "3\.13"\]$')
        self.assertRegex(block, r"(?m)^        shell: bash$")
        self.assertRegex(block, r"(?m)^        working-directory: forge-ledger$")

    def test_windows_workflow_runs_only_on_github(self) -> None:
        self.assertRegex(_windows_block(), r"(?m)^    if: github\.server_url == 'https://github\.com'$")

    def test_windows_workflow_actions_pinned_by_sha(self) -> None:
        text = WINDOWS_WORKFLOW_PATH.read_text(encoding="utf-8")
        uses = re.findall(r"(?m)^\s+(?:-\s+)?uses:\s*(\S+)", text)
        self.assertEqual(set(uses), WINDOWS_ACTIONS)
        self.assertEqual(len(uses), len(WINDOWS_ACTIONS))
        for action in uses:
            self.assertRegex(action, r"@[0-9a-f]{40}$")

    def test_windows_workflow_paths(self) -> None:
        text = WINDOWS_WORKFLOW_PATH.read_text(encoding="utf-8")
        paths = (
            "    paths:\n"
            '      - "forge-ledger/**"\n'
            '      - ".github/workflows/forge-ledger-windows.yml"\n'
            '      - ".gitattributes"\n'
        )
        for event in ("push", "pull_request"):
            with self.subTest(event=event):
                self.assertRegex(text, rf"(?m)^  {event}:\n{re.escape(paths)}")

    def test_windows_workflow_permissions_read_only(self) -> None:
        text = WINDOWS_WORKFLOW_PATH.read_text(encoding="utf-8")
        self.assertRegex(text, r"(?m)^permissions:\n  contents: read$")
        self.assertNotIn("write", text.lower())

    def test_windows_workflow_runs_tests_then_smoke(self) -> None:
        block = _windows_block()
        runs = re.findall(r"(?m)^\s+run: (.+)$", block)
        self.assertEqual(
            runs[-2:],
            ["python ci/windows_tests.py", "python ci/install_smoke.py --root plugins/forge-ledger --python python"],
        )

    def test_windows_workflow_crlf_check_uses_if_exit_form(self) -> None:
        block = _windows_block()
        # if … exit 1: 정상(0건)이면 통과, CRLF면 run 블록 안 위치와 관계없이 실패(`!` 반전은 set -e가 무시)
        # grep -q는 첫 일치에서 끝나 git이 SIGPIPE(141)를 받을 수 있고, pipefail이면 if가 거짓이 되어 CRLF를 놓친다
        self.assertIn(
            'if git ls-files --eol . | grep "w/crlf" >/dev/null; then echo "CRLF 체크아웃 발견" >&2; exit 1; fi', block
        )
        self.assertNotIn("grep -c", block)
        self.assertNotIn("grep -q", block)
        self.assertNotIn("! git ls-files", block)

    def test_gitattributes_forces_lf_for_forge_ledger(self) -> None:
        attributes = GITATTRIBUTES_PATH.read_text(encoding="utf-8").splitlines()
        self.assertIn("forge-ledger/** text=auto eol=lf", attributes)


class TestWindowsTests(unittest.TestCase):
    def test_excluded_modules_have_reasons(self) -> None:
        self.assertIn("tests.test_baseline", EXCLUDED)
        self.assertIn("tests.test_unmatched_baseline", EXCLUDED)
        self.assertTrue(all(reason.strip() for reason in EXCLUDED.values()))

    def test_windows_tests_main_skips_excluded(self) -> None:
        fake_loader = _FakeLoader()
        self.assertEqual(_run_main(fake_loader), 0)
        self.assertNotIn("tests.test_baseline", fake_loader.loaded)
        self.assertNotIn("tests.test_unmatched_baseline", fake_loader.loaded)
        self.assertIn("tests.test_ci_workflow", fake_loader.loaded)
        self.assertIn("tests.contract.test_record_store", fake_loader.loaded)
        self.assertEqual(_run_main(_FakeLoader(unittest.TestSuite([unittest.FunctionTestCase(_fail)]))), 1)

    def test_windows_tests_collects_same_modules_as_discover(self) -> None:
        fake_loader = _FakeLoader()
        _run_main(fake_loader)
        discovered = _modules(unittest.TestLoader().discover(str(ROOT / "tests"), top_level_dir=str(ROOT)))
        self.assertEqual(set(fake_loader.loaded) | set(EXCLUDED), discovered)
        self.assertEqual(len(fake_loader.loaded), len(set(fake_loader.loaded)))


if __name__ == "__main__":
    unittest.main()
