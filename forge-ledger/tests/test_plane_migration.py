import unittest

from ledger.plane_documents import plane_doc
from ledger.plane_migration import PlaneDecisionCodec


class PlaneDecisionCodecTest(unittest.TestCase):
    def test_decision_codec_matches_stored_html_rules(self):
        codec = PlaneDecisionCodec()
        body = codec.decision_body("원래 ID: demo D1 · 상태: 승인", "근거 <b> & 둘\n다음 줄\n\n둘째 문단")
        self.assertEqual(
            body, "<p>원래 ID: demo D1 · 상태: 승인</p><p>근거 &lt;b&gt; &amp; 둘<br>다음 줄</p><p>둘째 문단</p>"
        )
        doc = plane_doc("p", {"id": "i", "description_html": f"<h2>D-261120-abcd  첫  결정</h2>{body}"})
        section = codec.decision_sections(doc)["D-261120-abcd"]
        self.assertEqual(section.lead_text, "원래 ID: demo D1 · 상태: 승인")
        self.assertTrue(section.full_text.startswith("D-261120-abcd 첫 결정 원래 ID: demo D1"))
