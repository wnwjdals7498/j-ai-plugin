from __future__ import annotations

import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ledger.check import SourceUnavailable, run_check
from ledger.config import load_config
from ledger.flows import (
    FlowError,
    Repo,
    SecretFound,
    decide,
    init_repo,
    maintenance_key,
    plan_get,
    plan_new,
    plan_put,
    record_decision,
)
from ledger.history import HistoryEntry, parse_history
from ledger.plane import PlaneAuthError, PlaneConflict, PlaneError, PlaneUnavailable
from ledger.plane_documents import PlaneDocuments, plane_project_name
from ledger.sections import split_html_sections
from ledger.spec import UNIT_ITEMS
from tests.fakes import FakePlane
from tests.platform_support import state_env

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "plugins" / "forge-ledger" / "skills" / "ledger-plan" / "templates"


class FlowsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        repo_dir = Path(self._tmp.name) / "sample-app"
        repo_dir.mkdir()
        self.repo = Repo(root=repo_dir, name=repo_dir.name)
        self.plane = FakePlane()
        self.docs = PlaneDocuments(self.plane, TEMPLATES)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_missing_create_reference_rolls_back(self) -> None:
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        history = self.repo.root / ".ledger/history.md"
        before = history.read_bytes()
        create = self.plane.create_item

        def incomplete(*args, **kwargs):
            result = create(*args, **kwargs)
            result.pop("sequence_id", None)
            result.pop("updated_at", None)
            return result

        with patch.object(self.plane, "create_item", side_effect=incomplete):
            with self.assertRaises(PlaneError):
                plan_new(self.repo, self.docs, "앱", "APP", TEMPLATES, date(2026, 11, 23))
        self.assertEqual(history.read_bytes(), before)
        self.assertNotIn("APP", [p.key for p in load_config(self.repo.root / ".ledger/ledger.yml").projects])
        self.assertNotIn("APP", [p["identifier"] for p in self.plane.list_projects()])

    def test_missing_update_revision_rejects_decide_and_put(self) -> None:
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        plan_new(self.repo, self.docs, "앱", "APP", TEMPLATES, date(2026, 11, 23))
        history = self.repo.root / ".ledger/history.md"
        before = history.read_bytes()
        update = self.plane.update_item_description

        def incomplete(*args, **kwargs):
            result = update(*args, **kwargs)
            result.pop("updated_at", None)
            return result

        with patch.object(self.plane, "update_item_description", side_effect=incomplete):
            with self.assertRaises(PlaneError):
                decide(self.repo, self.docs, "결정", "APP", "<p>본문</p>", date(2026, 11, 24))
            with self.assertRaises(PlaneError):
                plan_put(self.repo, self.docs, "APP", "PRD9", "<p>본문</p>")
        self.assertEqual(history.read_bytes(), before)

    def test_missing_update_revision_cli_exits_two(self) -> None:
        from ledger.cli import main

        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        plan_new(self.repo, self.docs, "앱", "APP", TEMPLATES, date(2026, 11, 23))
        body = self.repo.root / "body.html"
        body.write_text("<p>본문</p>", encoding="utf-8")
        update = self.plane.update_item_description

        def incomplete(*args, **kwargs):
            result = update(*args, **kwargs)
            result.pop("updated_at", None)
            return result

        output, errors = io.StringIO(), io.StringIO()
        with patch("ledger.cli.make_tracker", return_value=SimpleNamespace(documents=self.docs)):
            with patch.object(self.plane, "update_item_description", side_effect=incomplete):
                with redirect_stdout(output), redirect_stderr(errors):
                    code = main(
                        ["plan", "put", "APP", "PRD9", "--from", str(body), "--repo", str(self.repo.root)],
                        env=state_env(self.repo.root.parent),
                    )
        self.assertEqual(code, 2, errors.getvalue())
        self.assertEqual(output.getvalue(), "")

    def test_missing_create_reference_cli_rolls_back_with_exit_two(self) -> None:
        from ledger.cli import main

        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        history = self.repo.root / ".ledger/history.md"
        config = self.repo.root / ".ledger/ledger.yml"
        before = (history.read_bytes(), config.read_bytes())
        create = self.plane.create_item

        for field in ("sequence_id", "updated_at"):
            with self.subTest(field=field):

                def incomplete(*args, **kwargs):
                    result = create(*args, **kwargs)
                    result.pop(field, None)
                    return result

                output, errors = io.StringIO(), io.StringIO()
                with patch("ledger.cli.make_tracker", return_value=SimpleNamespace(documents=self.docs)):
                    with patch.object(self.plane, "create_item", side_effect=incomplete):
                        with redirect_stdout(output), redirect_stderr(errors):
                            code = main(
                                ["plan", "new", "앱", "--key", "APP", "--repo", str(self.repo.root)],
                                env=state_env(self.repo.root.parent),
                            )
                self.assertEqual(code, 2, errors.getvalue())
                self.assertEqual(output.getvalue(), "")
                self.assertEqual((history.read_bytes(), config.read_bytes()), before)
                self.assertNotIn("APP", [p["identifier"] for p in self.plane.list_projects()])

    def test_missing_decide_revision_cli_preserves_history_with_exit_two(self) -> None:
        from ledger.cli import main

        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        history = self.repo.root / ".ledger/history.md"
        before = history.read_bytes()
        body = self.repo.root / "body.html"
        body.write_text("<p>본문</p>", encoding="utf-8")
        update = self.plane.update_item_description

        def incomplete(*args, **kwargs):
            result = update(*args, **kwargs)
            result.pop("updated_at", None)
            return result

        output, errors = io.StringIO(), io.StringIO()
        with patch("ledger.cli.make_tracker", return_value=SimpleNamespace(documents=self.docs)):
            with patch.object(self.plane, "update_item_description", side_effect=incomplete):
                with redirect_stdout(output), redirect_stderr(errors):
                    code = main(
                        ["decide", "결정", "--project", "*", "--body-file", str(body), "--repo", str(self.repo.root)],
                        env=state_env(self.repo.root.parent),
                    )
        self.assertEqual(code, 2, errors.getvalue())
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(history.read_bytes(), before)

    def test_design_find_project_documents_optional_result(self) -> None:
        design = ROOT / "docs/superpowers/specs/2026-12-01-linear-gitlab-adapters-design.md"
        text = design.read_text(encoding="utf-8")
        signatures = [line.strip() for line in text.splitlines() if "def find_project(" in line]
        self.assertEqual(signatures, ["def find_project(self, key: str) -> Optional[ProjectInfo]"])

    def test_missing_template_creates_nothing_remote(self) -> None:
        with self.assertRaises(OSError):
            init_repo(
                self.repo,
                PlaneDocuments(self.plane, Path(self._tmp.name) / "no-templates"),
                "forge",
                TEMPLATES,
                date(2026, 11, 23),
            )
        self.assertEqual(self.plane.list_projects(), [])
        self.assertFalse(any(call[0] == "create_project" for call in self.plane.calls))

    def test_require_container_messages(self) -> None:
        with self.assertRaisesRegex(FlowError, "Plane 프로젝트 없음: NOPE"):
            self.docs.require_container("NOPE", "PRD")

    def test_maintenance_key(self) -> None:
        self.assertEqual(maintenance_key("sample-app", set()), "SAMPM")
        self.assertEqual(maintenance_key("sample-app", {"SAMPM"}), "SAMPM2")

    def test_maintenance_key_fallback(self) -> None:
        self.assertEqual(maintenance_key("한글저장소", set()), "REPOM")

    def test_repo_discover_fallback_and_git(self) -> None:
        non_git = Path(self._tmp.name) / "plain-dir"
        non_git.mkdir()
        discovered = Repo.discover(non_git)
        self.assertEqual(discovered.root, non_git.resolve())
        self.assertEqual(discovered.name, "plain-dir")

        git_root = Path(self._tmp.name) / "git-repo"
        nested = git_root / "a" / "b"
        nested.mkdir(parents=True)
        subprocess.run(["git", "init"], cwd=git_root, check=True, capture_output=True)
        discovered_git = Repo.discover(nested)
        self.assertEqual(discovered_git.root, git_root.resolve())
        self.assertEqual(discovered_git.name, "git-repo")

    def test_repo_discover_prefers_nearest_ledger_folder(self) -> None:
        top = Path(self._tmp.name).resolve() / "mono"
        sub = top / "sub"
        nested = sub / "a" / "b"
        nested.mkdir(parents=True)
        subprocess.run(["git", "init"], cwd=top, check=True, capture_output=True)

        # `.ledger/` 폴더만 있고 ledger.yml이 없으면 루트로 보지 않는다.
        (sub / ".ledger").mkdir()
        self.assertEqual(Repo.discover(nested), Repo(root=top, name="mono"))

        (sub / ".ledger" / "ledger.yml").write_text("", encoding="utf-8")
        self.assertEqual(Repo.discover(nested), Repo(root=sub, name="sub"))
        self.assertEqual(Repo.discover(sub), Repo(root=sub, name="sub"))
        self.assertEqual(Repo.discover(top), Repo(root=top, name="mono"))

        (top / ".ledger").mkdir()
        (top / ".ledger" / "ledger.yml").write_text("", encoding="utf-8")
        self.assertEqual(Repo.discover(nested), Repo(root=sub, name="sub"))

    def test_repo_discover_does_not_search_above_git_or_without_git(self) -> None:
        outer = Path(self._tmp.name).resolve() / "outer"
        (outer / ".ledger").mkdir(parents=True)
        (outer / ".ledger" / "ledger.yml").write_text("", encoding="utf-8")
        plain = outer / "plain"
        plain.mkdir()
        self.assertEqual(Repo.discover(plain), Repo(root=plain, name="plain"))

        inner = outer / "inner"
        (inner / "a").mkdir(parents=True)
        subprocess.run(["git", "init"], cwd=inner, check=True, capture_output=True)
        self.assertEqual(Repo.discover(inner / "a"), Repo(root=inner, name="inner"))

    def test_init_creates_skeleton_and_maintenance_project(self) -> None:
        cfg = init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        self.assertTrue((self.repo.root / ".ledger/design/security.md").exists())
        self.assertEqual([(p.key, p.title, p.default) for p in cfg.projects], [("SAMPM", "sample app 유지보수", True)])
        self.assertEqual(self.plane.item_names("SAMPM"), ["[계획서] 결정"])
        self.assertEqual(self.plane.labels("SAMPM"), ["계획서"])
        label_calls = [c for c in self.plane.calls if c[0] == "create_label"]
        self.assertEqual([(c[2], c[3]) for c in label_calls], [("계획서", "#6b7280")])

    def test_init_does_not_overwrite(self) -> None:
        (self.repo.root / ".ledger").mkdir()
        (self.repo.root / ".ledger/design").mkdir()
        (self.repo.root / ".ledger/design/data.md").write_text("사람이 쓴 내용", encoding="utf-8")
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        self.assertEqual((self.repo.root / ".ledger/design/data.md").read_text(encoding="utf-8"), "사람이 쓴 내용")

    def test_init_writes_nothing_on_plane_error(self) -> None:
        self.plane.fail_on["create_item"] = PlaneUnavailable("down")
        with self.assertRaises(PlaneUnavailable):
            init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        self.assertFalse((self.repo.root / ".ledger").exists())

    def test_plan_new_twice(self) -> None:
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        plan_new(self.repo, self.docs, "앱 첫 출시", "APP", TEMPLATES, date(2026, 11, 23))
        plan_new(self.repo, self.docs, "알림 기능", "NOTI", TEMPLATES, date(2026, 11, 24))
        cfg = load_config(self.repo.root / ".ledger/ledger.yml")
        self.assertEqual([p.key for p in cfg.projects], ["SAMPM", "APP", "NOTI"])
        self.assertEqual(sorted(self.plane.item_names("APP")), sorted(UNIT_ITEMS.values()))
        self.assertEqual(self.plane.module_members("APP", "계획서"), self.plane.item_ids("APP"))
        self.assertEqual(self.plane.cycles("APP"), ["프로토타입"])
        label_calls = [c for c in self.plane.calls if c[0] == "create_label"]
        self.assertEqual([(c[2], c[3]) for c in label_calls], [("계획서", "#6b7280")] * 3)
        entries = parse_history((self.repo.root / ".ledger/history.md").read_text(encoding="utf-8"))
        self.assertEqual(
            [(e.kind, e.projects, e.title) for e in entries],
            [("decision", "APP", "단위 프로젝트 APP 시작"), ("decision", "NOTI", "단위 프로젝트 NOTI 시작")],
        )
        self.assertRegex(entries[0].detail, r"^plane:APP-\d+@")

    def test_init_uses_plane_safe_name(self) -> None:
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        create_calls = [c for c in self.plane.calls if c[0] == "create_project"]
        self.assertEqual([(c[1], c[2]) for c in create_calls], [("sample app 유지보수", "SAMPM")])
        cfg = load_config(self.repo.root / ".ledger/ledger.yml")
        self.assertEqual(cfg.projects[0].title, "sample app 유지보수")

    def test_plan_new_sanitizes_title(self) -> None:
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        plan_new(self.repo, self.docs, "결제 v2.0 (시험)", "PAY", TEMPLATES, date(2026, 11, 23))
        create_calls = [c for c in self.plane.calls if c[0] == "create_project"]
        self.assertEqual(create_calls[-1][1], "결제 v2 0 시험")
        cfg = load_config(self.repo.root / ".ledger/ledger.yml")
        self.assertEqual(cfg.projects[-1].title, "결제 v2 0 시험")

    def test_plan_new_rejects_title_without_usable_chars(self) -> None:
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        calls = len(self.plane.calls)
        with self.assertRaisesRegex(FlowError, "제목에 Plane 프로젝트 이름으로 쓸 수 있는 글자가 없습니다"):
            plan_new(self.repo, self.docs, "---", "PAY", TEMPLATES, date(2026, 11, 23))
        self.assertEqual(len(self.plane.calls), calls)

    def test_plane_project_name(self) -> None:
        for ch in "&+,:;$^}{*=?@#|'<>.()%!-":
            self.assertEqual(plane_project_name(f"a{ch}b"), "a b", ch)
        self.assertEqual(plane_project_name("  결제_v2   시험  "), "결제_v2 시험")
        self.assertEqual(plane_project_name("---"), "")

    def test_plan_new_rejects_existing_key(self) -> None:
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        plan_new(self.repo, self.docs, "앱 첫 출시", "APP", TEMPLATES, date(2026, 11, 23))
        calls = len(self.plane.calls)
        with self.assertRaisesRegex(FlowError, "이미 붙은 키: APP"):
            plan_new(self.repo, self.docs, "다시", "APP", TEMPLATES, date(2026, 11, 23))
        self.assertEqual(len(self.plane.calls), calls)

    def test_plan_new_rejects_invalid_key_before_plane_calls(self) -> None:
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        calls = len(self.plane.calls)
        for bad_key in ("", "app", "APP-1", "ABCDEFGHIJKLM"):
            with self.assertRaises(FlowError):
                plan_new(self.repo, self.docs, "잘못된 키", bad_key, TEMPLATES, date(2026, 11, 23))
        self.assertEqual(len(self.plane.calls), calls)

    def test_put_get_and_secret(self) -> None:
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        plan_new(self.repo, self.docs, "앱 첫 출시", "APP", TEMPLATES, date(2026, 11, 23))
        updated_at = plan_put(self.repo, self.docs, "APP", "PRD9", "<ul><li>모바일 앱</li></ul>")
        self.assertTrue(updated_at)
        self.assertIn("모바일 앱", plan_get(self.repo, self.docs, "APP", "PRD9"))
        with self.assertRaises(SecretFound):
            plan_put(self.repo, self.docs, "APP", "PRD3", "<p>10.1.2.3</p>")
        with self.assertRaisesRegex(FlowError, "저장소 문서"):
            plan_put(self.repo, self.docs, "APP", "IMPL1", "<p>x</p>")

    def test_put_conflict_when_changed_between_read_and_write(self) -> None:
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        plan_new(self.repo, self.docs, "앱 첫 출시", "APP", TEMPLATES, date(2026, 11, 23))
        self.plane.touch_on_next_get("APP", "[계획서] PRD")
        with self.assertRaises(PlaneConflict):
            plan_put(self.repo, self.docs, "APP", "PRD9", "<ul><li>x</li></ul>")

    def test_decide_star_goes_to_default_project(self) -> None:
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        e = decide(self.repo, self.docs, "로그 보관 180일", "*", "<p>근거</p>", date(2026, 12, 8))
        self.assertRegex(e.ref_id, r"^D-261208-[0-9a-f]{4}$")
        self.assertEqual(e.projects, "*")
        self.assertRegex(e.detail, r"^plane:SAMPM-\d+@")
        self.assertIn(e.ref_id, split_html_sections(self.plane.item_html("SAMPM", "[계획서] 결정")))

    def test_decide_for_specific_project_and_secret_rejection(self) -> None:
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        plan_new(self.repo, self.docs, "앱 첫 출시", "APP", TEMPLATES, date(2026, 11, 23))
        e = decide(self.repo, self.docs, "모듈 분리", "APP", "<p>선택 이유</p>", date(2026, 12, 9))
        self.assertEqual(e.projects, "APP")
        self.assertRegex(e.detail, r"^plane:APP-\d+@")
        self.assertIn(e.ref_id, split_html_sections(self.plane.item_html("APP", "[계획서] 결정")))

        with self.assertRaises(SecretFound):
            decide(self.repo, self.docs, "토큰", "APP", "<p>10.20.30.40</p>", date(2026, 12, 9))

    def test_record_decision_writes_given_entry_and_appends_plane_reference(self) -> None:
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        history = self.repo.root / ".ledger" / "history.md"
        for ref_id, detail in (("D-261101-0001", "원래 메모"), ("D-261102-0002", "")):
            entry = HistoryEntry("2026-11-01", "decision", ref_id, "*", "옮긴 결정", detail)
            recorded = record_decision(self.repo, self.docs, entry, "<p>본문</p>")
            expected = r"^원래 메모 · plane:SAMPM-\d+@\S+$" if detail else r"^plane:SAMPM-\d+@\S+$"
            self.assertRegex(recorded.detail, expected)
            self.assertEqual((recorded.ref_id, recorded.date, recorded.title), (ref_id, "2026-11-01", "옮긴 결정"))
            self.assertEqual(parse_history(history.read_text(encoding="utf-8"))[-1], recorded)
            sections = split_html_sections(self.plane.item_html("SAMPM", "[계획서] 결정"))
            self.assertEqual(sections[ref_id], "<p>본문</p>")

    def test_record_decision_rejects_bad_input_before_writing(self) -> None:
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        history = self.repo.root / ".ledger" / "history.md"
        before = history.read_text(encoding="utf-8")
        good = HistoryEntry("2026-11-01", "decision", "D-261101-0001", "*", "제목", "메모")
        home = "/home/" + "alice"
        cases: tuple[tuple[HistoryEntry, str, type[Exception]], ...] = (
            (HistoryEntry("2026-11-01", "decision", "D-261101-0001", "*", "a|b", ""), "<p>x</p>", ValueError),
            (HistoryEntry("2026-11-01", "decision", "D-261101-0001", "*", "제목", "줄\n둘"), "<p>x</p>", ValueError),
            (good, f"<p>{home}</p>", SecretFound),
            (HistoryEntry("2026-11-01", "decision", "D-261101-0001", "*", "제목", home), "<p>x</p>", SecretFound),
            (HistoryEntry("2026-11-01", "decision", "D-261101-0001", "NOPE", "제목", ""), "<p>x</p>", FlowError),
        )
        calls_before = len(self.plane.calls)
        for entry, body, error in cases:
            with self.subTest(entry=entry.title, error=error.__name__):
                with self.assertRaises(error):
                    record_decision(self.repo, self.docs, entry, body)
        self.assertEqual(len(self.plane.calls), calls_before)
        self.assertEqual(history.read_text(encoding="utf-8"), before)

    def test_plane_doc_source_and_unavailable_conversion(self) -> None:
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        plan_new(self.repo, self.docs, "앱 첫 출시", "APP", TEMPLATES, date(2026, 11, 23))
        src = PlaneDocuments(self.plane)

        document = src.get_container("APP", "PRD")
        self.assertIsNotNone(document)
        self.assertIn("PRD 1 문서 머리", document.raw if document else "")
        self.assertIsNone(src.get_container("NOPE", "PRD"))

        rep = run_check(self.repo.root, ["APP"], src)
        self.assertEqual(rep.exit_code, 1)

        self.plane.fail_on["get_item"] = PlaneUnavailable("timeout")
        with self.assertRaises(SourceUnavailable):
            PlaneDocuments(self.plane).get_container("APP", "PRD")
        self.assertEqual(run_check(self.repo.root, ["APP"], PlaneDocuments(self.plane)).exit_code, 2)

        self.plane.fail_on.clear()
        self.plane.fail_on["list_projects"] = PlaneAuthError("unauthorized")
        with self.assertRaises(SourceUnavailable):
            PlaneDocuments(self.plane).get_container("APP", "PRD")

    def test_init_repo_rejects_already_initialized(self) -> None:
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        ledger_path = self.repo.root / ".ledger/ledger.yml"
        before_text = ledger_path.read_text(encoding="utf-8")
        calls_before = len(self.plane.calls)

        with self.assertRaisesRegex(FlowError, r"이미 초기화된 저장소입니다: \.ledger/ledger\.yml"):
            init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))

        self.assertEqual(len(self.plane.calls), calls_before)
        self.assertEqual(ledger_path.read_text(encoding="utf-8"), before_text)

    def test_create_flows_reject_secrets_before_plane_calls(self) -> None:
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        calls_before = len(self.plane.calls)

        with self.assertRaises(SecretFound):
            plan_new(self.repo, self.docs, "제목 plane_api_" + "a" * 32, "SEC1", TEMPLATES, date(2026, 11, 23))
        with self.assertRaises(SecretFound):
            plan_new(self.repo, self.docs, "서버 10.1.2.3 연동", "SEC2", TEMPLATES, date(2026, 11, 23))
        self.assertEqual(len(self.plane.calls), calls_before)

        ip_dir = Path(self._tmp.name) / "app-10.1.2.3"
        ip_dir.mkdir()
        ip_repo = Repo(root=ip_dir, name=ip_dir.name)
        plane_ip = FakePlane()
        with self.assertRaises(SecretFound):
            init_repo(ip_repo, PlaneDocuments(plane_ip, TEMPLATES), "forge", TEMPLATES, date(2026, 11, 23))
        self.assertEqual(len(plane_ip.calls), 0)

        ws_dir = Path(self._tmp.name) / "clean-ws-app"
        ws_dir.mkdir()
        ws_repo = Repo(root=ws_dir, name=ws_dir.name)
        plane_ws = FakePlane()
        with self.assertRaises(SecretFound):
            init_repo(ws_repo, PlaneDocuments(plane_ws, TEMPLATES), "ws-10.2.3.4", TEMPLATES, date(2026, 11, 23))
        self.assertEqual(len(plane_ws.calls), 0)

    def test_init_repo_rolls_back_project_on_failure(self) -> None:
        self.plane.fail_on["create_label"] = PlaneUnavailable("label fail")
        with self.assertRaises(PlaneUnavailable):
            init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        self.plane.fail_on.clear()
        self.assertEqual(self.plane.list_projects(), [])

        plane_del_fail = FakePlane()
        plane_del_fail.fail_on["create_label"] = PlaneUnavailable("label fail")
        plane_del_fail.fail_on["delete_project"] = PlaneUnavailable("delete fail")
        with self.assertRaises(PlaneUnavailable) as ctx:
            init_repo(self.repo, PlaneDocuments(plane_del_fail, TEMPLATES), "forge", TEMPLATES, date(2026, 11, 23))
        self.assertTrue(
            str(ctx.exception).endswith(" (정리 실패: Plane 프로젝트 SAMPM 수동 삭제 필요)"),
            str(ctx.exception),
        )

    def test_plan_new_rolls_back_only_new_project_on_failure(self) -> None:
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))

        self.plane.fail_on["create_label"] = PlaneAuthError("Plane 토큰 확인 필요")
        with self.assertRaises(PlaneAuthError):
            plan_new(self.repo, self.docs, "앱 첫 출시", "APP", TEMPLATES, date(2026, 11, 23))
        self.plane.fail_on.clear()
        self.assertEqual([p["identifier"] for p in self.plane.list_projects()], ["SAMPM"])

        with patch("ledger.flows.save_config", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                plan_new(self.repo, self.docs, "저장 실패", "DISK", TEMPLATES, date(2026, 11, 23))
        self.assertEqual([p["identifier"] for p in self.plane.list_projects()], ["SAMPM"])

        self.plane.fail_on["create_label"] = PlaneUnavailable("label fail")
        self.plane.fail_on["delete_project"] = PlaneUnavailable("delete fail")
        with self.assertRaises(PlaneUnavailable) as ctx:
            plan_new(self.repo, self.docs, "정리 실패", "APP2", TEMPLATES, date(2026, 11, 23))
        self.assertTrue(
            str(ctx.exception).endswith(" (정리 실패: Plane 프로젝트 APP2 수동 삭제 필요)"),
            str(ctx.exception),
        )

    def test_plan_new_rejects_trailing_newline_key_before_plane_calls(self) -> None:
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        calls_before = len(self.plane.calls)
        with self.assertRaises(FlowError):
            plan_new(self.repo, self.docs, "개행 키", "APP\n", TEMPLATES, date(2026, 11, 23))
        self.assertEqual(len(self.plane.calls), calls_before)

    def test_plane_doc_source_sets_source_unavailable_kind(self) -> None:
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        plan_new(self.repo, self.docs, "앱 첫 출시", "APP", TEMPLATES, date(2026, 11, 23))
        self.plane.fail_on["list_projects"] = PlaneAuthError("unauthorized")
        with self.assertRaises(SourceUnavailable) as auth_ctx:
            PlaneDocuments(self.plane).get_container("APP", "PRD")
        self.assertEqual(auth_ctx.exception.kind, "auth")

        self.plane.fail_on.clear()
        self.plane.fail_on["get_item"] = PlaneUnavailable("timeout")
        with self.assertRaises(SourceUnavailable) as unavail_ctx:
            PlaneDocuments(self.plane).get_container("APP", "PRD")
        self.assertEqual(unavail_ctx.exception.kind, "unavailable")

    def test_plan_new_history_failure_restores_ledger_yml(self) -> None:
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        ledger_path = self.repo.root / ".ledger/ledger.yml"
        history_path = self.repo.root / ".ledger/history.md"
        ledger_before = ledger_path.read_bytes()
        history_before = history_path.read_bytes()

        with patch("ledger.records.RepoLedgerStore.add_history", side_effect=OSError("disk full")) as add_history:
            with self.assertRaises(OSError):
                plan_new(self.repo, self.docs, "앱 첫 출시", "APP", TEMPLATES, date(2026, 11, 23))

        add_history.assert_called_once()
        self.assertEqual(ledger_path.read_bytes(), ledger_before)
        self.assertEqual(history_path.read_bytes(), history_before)
        self.assertEqual([p["identifier"] for p in self.plane.list_projects()], ["SAMPM"])

    def test_plan_new_save_config_partial_write_restores_ledger_yml(self) -> None:
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))
        ledger_path = self.repo.root / ".ledger/ledger.yml"
        ledger_before = ledger_path.read_bytes()

        def truncate_then_fail(cfg: object, path: Path) -> None:
            path.write_text("", encoding="utf-8")
            raise OSError("disk full")

        with patch("ledger.flows.save_config", side_effect=truncate_then_fail):
            with self.assertRaises(OSError):
                plan_new(self.repo, self.docs, "부분 쓰기", "PART", TEMPLATES, date(2026, 11, 23))

        self.assertEqual(ledger_path.read_bytes(), ledger_before)
        self.assertEqual([p["identifier"] for p in self.plane.list_projects()], ["SAMPM"])

    def test_plan_new_reports_when_ledger_restore_fails(self) -> None:
        init_repo(self.repo, self.docs, "forge", TEMPLATES, date(2026, 11, 23))

        with patch("ledger.records.RepoLedgerStore.add_history", side_effect=OSError("disk full")) as add_history:
            with patch.object(Path, "write_bytes", side_effect=OSError("read-only")):
                with self.assertRaises(OSError) as ctx:
                    plan_new(self.repo, self.docs, "앱 첫 출시", "APP", TEMPLATES, date(2026, 11, 23))

        add_history.assert_called_once()
        self.assertIn("ledger.yml 복원 실패", str(ctx.exception))
        self.assertIn("APP", str(ctx.exception))
        self.assertEqual([p["identifier"] for p in self.plane.list_projects()], ["SAMPM"])


if __name__ == "__main__":
    unittest.main()
