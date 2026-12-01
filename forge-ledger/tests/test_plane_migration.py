import hashlib
import json
import unittest

from ledger.plane_documents import plane_doc
from ledger.adapters import StateRef
from ledger.plane_migration import PlaneDecisionCodec, PlaneMigration, plane_target_item
from tests.fakes import FakePlane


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


class PlaneMigrationTest(unittest.TestCase):
    def test_fingerprints_keep_the_old_input_bytes(self):
        item = {
            "id": "i",
            "name": "이름",
            "description_html": "<p>a</p>",
            "state": "s",
            "labels": ["b", "a"],
            "parent": "",
        }
        raw = json.dumps(["이름", "<p>a</p>", "s", ["a", "b"], None], ensure_ascii=False).encode()
        self.assertEqual(
            PlaneMigration(FakePlane()).stored_fingerprint(plane_target_item(item)), hashlib.sha256(raw).hexdigest()
        )

    def test_marked_when_only_one_field_is_present(self):
        one = plane_target_item({"id": "i", "external_source": "x", "external_id": None})
        self.assertEqual((one.marker, one.marked), (None, True))

    def test_desired_adds_blocked_line_and_status_labels_in_order(self):
        record = {
            "name": "n",
            "status": "Failed",
            "labels": ["k"],
            "description_html": "<p>d</p>",
            "blocked_by": ["a<", "b"],
        }
        desired = PlaneMigration(FakePlane()).desired(record, StateRef("s", "canceled"))
        self.assertEqual((desired.body, desired.labels), ("<p>차단: a&lt;, b</p><p>d</p>", ("k", "blocked", "failed")))
        raw = json.dumps(["n", desired.body, "Failed", ["blocked", "failed", "k"], ""], ensure_ascii=False).encode()
        self.assertEqual(
            PlaneMigration(FakePlane()).desired_fingerprint(record, desired), hashlib.sha256(raw).hexdigest()
        )

    def test_snapshot_caches_states_and_labels_for_matching(self):
        client = FakePlane()
        project = client.create_project("test", "TEST")
        project_id = project["id"]
        label = client.create_label(project_id, "k", "#123456")
        migration = PlaneMigration(client)
        migration.snapshot(project_id)
        self.assertEqual([call[0] for call in client.calls[-3:]], ["list_items", "list_states", "list_labels"])
        calls = len(client.calls)
        state = migration.resolve_state(project_id, "unstarted")
        self.assertEqual(len(client.calls), calls)
        desired = migration.desired(
            {"name": "n", "status": "Planned", "labels": ["k"], "description_html": "<p>d</p>", "parent": "parent"},
            state,
        )
        item = plane_target_item(
            {
                "id": "i",
                "name": "n",
                "description_html": "<p>d</p>",
                "state": state.id,
                "labels": [label["id"]],
                "parent": "p",
            }
        )
        self.assertTrue(migration.matches(item, desired, "p"))
        self.assertFalse(migration.matches(item, desired, None))
        unknown = migration.desired(
            {"name": "n", "status": "Planned", "labels": ["unknown"], "description_html": "<p>d</p>"}, state
        )
        self.assertFalse(migration.matches(item, unknown, None))
