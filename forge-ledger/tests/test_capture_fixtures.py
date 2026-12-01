from __future__ import annotations

import copy
import json
import re
import tempfile
import unittest
from pathlib import Path

from ledger.migrate_apply import _marker_keys
from ledger.plane import PlaneClient, PlaneSettings
from tests.e2e.capture_stage1_fixtures import capture, expectations, main, sanitize, write_outputs
from tests.fakes import FakePlaneServer

ROOT = Path(__file__).resolve().parents[1]
RAW = {
    "workspace": "SECRETWORD",
    "projects": [{"id": "p", "identifier": "FL", "name": "SECRETWORD"}],
    "items": {
        "p": [
            {
                "id": "i",
                "sequence_id": 1,
                "name": "SECRETWORD",
                "state": "s",
                "description_html": "<p>차단: pmt:ws/a, pmt:ws/b</p>",
                "external_source": "forge-ledger-pmt",
                "external_id": "pmt:ws/i",
            }
        ]
    },
    "states": {"p": [{"id": "s", "name": "SECRETWORD", "group": "unstarted"}]},
    "labels": {"p": []},
    "comments": {
        "i": [
            {
                "id": "c1",
                "actor": "SECRETWORD",
                "created_at": "2027-03-17T13:37:41Z",
                "comment_html": '<p class="SECRETWORD" data-secretword="SECRETWORD"><secretword href="SECRETWORD">'
                "[착수] SECRETWORD 2027-03-17T13:37:41Z</secretword></p>",
            },
            {"id": "c2", "comment_html": "<p>[종료] done SECRETWORD ref=c1</p>"},
            {"id": "c3", "comment_html": '<p data-fl-key="pmt:ws/a">[검증] SECRETWORD</p>'},
            {"id": "c4", "comment_html": "<p>[검증] SECRETWORD</p><p>fl:pmt:ws/b</p>"},
        ]
    },
    "worklog_comments": [
        {
            "id": "w",
            "external_source": "forge-ledger-worklog",
            "external_id": "entry",
            "comment_html": "<p>[일지] 2027-03-17T13:37:41+00:00 SECRETWORD manual "
            "repo=SECRETWORD item=SECRETWORD</p><p>SECRETWORD</p>",
        }
    ],
}


class CaptureTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.tmp = Path(self.temp.name)
        self.server = FakePlaneServer()
        self.addCleanup(self.server.close)

    def test_sanitize_removes_every_original_word(self):
        text = json.dumps(sanitize(RAW), ensure_ascii=False)
        self.assertNotIn("secretword", text.lower())
        self.assertNotIn("2027-03-17", text)
        self.assertNotIn("13:37:41", text)
        self.assertIn('class="SECRETWORD"', RAW["comments"]["i"][0]["comment_html"])
        classes = set(re.findall(r'class=\\"([^"\\]*)\\"', text))
        self.assertTrue(classes)
        self.assertLessEqual(classes, {"editor"})

    def test_refuses_output_inside_repository(self):
        inside = ROOT / "tests" / "fixtures" / "nope"
        self.assertEqual(
            main(
                [
                    "--project",
                    "FL",
                    "--item",
                    "FL-1",
                    "--worklog-project",
                    "WLOG",
                    "--worklog-month",
                    "2026-11",
                    "--out",
                    str(inside),
                ]
            ),
            2,
        )
        self.assertFalse(inside.exists())

    def test_output_directory_and_files_are_private(self):
        out = self.tmp / "raw"
        write_outputs(out, RAW, sanitize(RAW), expectations(sanitize(RAW)))
        self.assertEqual(out.stat().st_mode & 0o777, 0o700)
        self.assertEqual({p.stat().st_mode & 0o777 for p in out.iterdir()}, {0o600})

    def test_counts_and_missing(self):
        expected = expectations(sanitize(RAW))
        self.assertEqual(expected["missing"], [])
        self.assertTrue(all(count >= 1 for count in expected["counts"].values()), expected["counts"])
        misleading = {
            **RAW,
            "comments": {"i": [{"id": "m", "comment_html": "<p data-fl-key>fl:pmt:ws/a</p><p>다음</p>"}]},
        }
        shapes = expectations(misleading)["counts"]
        self.assertEqual((shapes["attribute_markers"], shapes["visible_markers"]), (0, 0))
        empty = expectations(sanitize({**RAW, "worklog_comments": []}))
        self.assertEqual((empty["counts"]["worklog_comments"], empty["missing"]), (0, ["worklog_comments"]))

    def test_sanitize_keeps_what_the_parsers_read(self):
        before, after = expectations(RAW), expectations(sanitize(RAW))
        self.assertEqual(len(before["first_lines"]), len(after["first_lines"]))
        self.assertEqual(
            [v.split(" ")[0] for v in before["first_lines"].values()],
            [v.split(" ")[0] for v in after["first_lines"].values()],
        )
        self.assertEqual(
            [v is None for v in before["worklog_entries"].values()],
            [v is None for v in after["worklog_entries"].values()],
        )
        self.assertEqual(
            [len(v) for v in before["marker_keys"].values()], [len(v) for v in after["marker_keys"].values()]
        )
        self.assertEqual(len(before["next_text"].splitlines()), len(after["next_text"].splitlines()))

    def test_journal_header_never_leaks_invalid_timestamp(self):
        samples = (
            "<p>[일지] SECRETWORD 팀이 정리 manual</p>",
            "<p>[일지] 2027-03-17T13:37Z hosty manual</p>",
            "<p>[일지] 2027-03-17T13:37:41 hosty auto</p>",
            "<p>[일지] &lt;SECRETWORD@corp&gt; x auto</p>",
        )
        for sample in samples:
            with self.subTest(sample=sample):
                raw = copy.deepcopy(RAW)
                raw["comments"]["i"][0]["comment_html"] = sample
                cleaned = sanitize(raw)
                output = json.dumps([cleaned, expectations(cleaned)], ensure_ascii=False)
                self.assertNotIn("secretword", output.lower())
                self.assertNotIn("2027-03-17", output)

    def test_whitespace_references_and_self_closing_tags(self):
        from tests.e2e.capture_stage1_fixtures import Sanitizer

        value = "<p>fl:pmt:ws/a</p><p>&nbsp;</p>"
        cleaned = Sanitizer(RAW).html(value)
        self.assertEqual(_marker_keys(value), _marker_keys(cleaned))
        self.assertIn("&nbsp;", cleaned)
        self.assertEqual(Sanitizer(RAW).html("<p>x<br/></p>"), "<p>글<br/></p>")
        self.assertEqual(Sanitizer(RAW).html("<p>&#160;&#x20;&copy;</p>"), "<p>&#160;&#x20;글</p>")

    def test_trailing_data_and_invalid_timestamps(self):
        from tests.e2e.capture_stage1_fixtures import Sanitizer

        tail = "<p>x</p>R&D"
        self.assertIn("글", Sanitizer({"value": tail}).html(tail).split("</p>")[1])
        value = "<p>2027-13-17T13:37:41Z</p>"
        cleaned = Sanitizer({"value": value}).html(value)
        self.assertNotIn("2027-13", cleaned)
        self.assertIn("글", cleaned)

    def test_existing_output_directory_is_rejected_without_chmod(self):
        for nonempty in (False, True):
            out = self.tmp / str(nonempty)
            out.mkdir(mode=0o755)
            if nonempty:
                (out / "keep").write_text("keep")
            mode = out.stat().st_mode & 0o777
            with self.subTest(nonempty=nonempty):
                with self.assertRaises((ValueError, FileExistsError)):
                    write_outputs(out, RAW, {}, {})
                self.assertEqual(out.stat().st_mode & 0o777, mode)
                self.assertEqual(
                    main(
                        [
                            "--project",
                            "FL",
                            "--item",
                            "FL-1",
                            "--worklog-project",
                            "WLOG",
                            "--worklog-month",
                            "2026-11",
                            "--out",
                            str(out),
                        ]
                    ),
                    2,
                )

    def test_keys_and_ids_do_not_leak(self):
        raw = copy.deepcopy(RAW)
        item = raw["items"]["p"][0]
        item["id"] = "SECRETWORD-id"
        item["external_id"] = "pmt:SECRETWORD/a"
        item["description_html"] = "<p>차단: pmt:SECRETWORD/a</p>"
        raw["comments"]["SECRETWORD-id"] = raw["comments"].pop("i")
        raw["comments"]["SECRETWORD-id"][0]["id"] = "SECRETWORD-comment"
        raw["comments"]["SECRETWORD-id"][2]["comment_html"] = '<p data-fl-key="pmt:SECRETWORD/a">[검증]</p>'
        raw["comments"]["SECRETWORD-id"][3]["comment_html"] = "<p>fl:pmt:SECRETWORD/a</p>"
        cleaned = sanitize(raw)
        expected = expectations(cleaned)
        out = self.tmp / "keys"
        write_outputs(out, raw, cleaned, expected)
        for name in ("snapshot.json", "expected.json"):
            self.assertNotIn("secretword", (out / name).read_text().lower())

    def test_capture_only_reads(self):
        client = PlaneClient(PlaneSettings(self.server.base_url, "forge", "test"), sleep=lambda _: None)
        self.server.projects = {"p": {"id": "p", "identifier": "FL"}, "w": {"id": "w", "identifier": "WLOG"}}
        self.server.items = {"p": {"i": {"id": "i", "sequence_id": 1}}, "w": {}}
        capture(client, project_key="FL", codes=["FL-1"], worklog_key="WLOG", month="2026-11")
        self.assertEqual({r.method for r in self.server.requests}, {"GET"})
