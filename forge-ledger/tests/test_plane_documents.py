import unittest

from ledger.plane_documents import parse_section, plane_doc
from ledger.documents import Table


class PlaneDocumentsTest(unittest.TestCase):
    def test_headerless_body_is_one_table(self):
        section = parse_section("PRD2", "PRD 2", "<tr><td>a</td><td>b</td><td>c</td></tr>")
        self.assertEqual(section.tables, (Table(None, (("a", "b", "c"),)),))

    def test_header_rows_lists_and_text(self):
        section = parse_section(
            "X",
            "h",
            "<table><tr><th>목표</th><th>확인 방법</th></tr>"
            "<tr><td>a</td><td></td></tr></table><ul><li><b>x</b></li></ul><p>&lt;b&gt;</p>",
        )
        self.assertEqual(section.tables[0].header, ("목표", "확인 방법"))
        self.assertEqual((section.tables[0].rows, section.list_items), ((("a", ""),), ("x",)))
        self.assertIn("<b>", section.text)

    def test_stray_rows_count_only_in_section_rows(self):
        section = parse_section(
            "PRD1", "h", "<table><tr><td>a</td><td>1</td></tr></table><tr><td>b</td><td>2</td></tr>"
        )
        self.assertEqual((len(section.rows), len(section.tables[0].rows)), (2, 1))

    def test_duplicate_heading_keeps_the_last(self):
        doc = plane_doc(
            "p",
            {
                "id": "i",
                "sequence_id": 3,
                "updated_at": "u",
                "description_html": "<h2>PRD 1 머리</h2>first<h2>PRD 1 머리</h2>second",
            },
        )
        self.assertEqual((doc.section("PRD1").source, doc.number, doc.revision), ("second", "3", "u"))
