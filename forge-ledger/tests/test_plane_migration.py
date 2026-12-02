import hashlib
import json
import unittest

from ledger.plane_documents import plane_doc
from ledger.adapters import Marker, StateRef
from ledger.plane_migration import PlaneDecisionCodec, PlaneMigration, plane_target_item
from tests.fakes import FakePlane
from tests.fixtures_replay import ReplayPlane, require_fixture, require_synthetic_fixture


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
    def fixture_comments(self, snapshot):
        target = PlaneMigration(ReplayPlane(snapshot))
        target.snapshot(snapshot["projects"][0]["id"])
        return [c for item_id in snapshot["comments"] for c in target.list_comments(item_id)]

    def check_markers(self, kind, synthetic=False):
        snapshot, expected = require_synthetic_fixture(kind) if synthetic else require_fixture(self, kind)
        comments = self.fixture_comments(snapshot)
        for comment in comments:
            self.assertEqual(sorted(comment.markers), expected["marker_keys"][comment.id])
        pattern = "data-fl-key" if kind == "attribute_markers" else "<p>fl:"
        matched = [c for c in comments if c.markers and pattern in str(c.handle.get("comment_html", ""))]
        self.assertEqual(len(matched), expected["counts"][kind])
        self.assertGreaterEqual(len(matched), 1)

    def test_real_fixture_attribute_markers(self):
        self.check_markers("attribute_markers")

    def test_synthetic_fixture_visible_markers(self):
        self.check_markers("visible_markers", synthetic=True)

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

    def test_item_write_methods_and_marker_preview(self):
        client = FakePlane()
        project_id = client.create_project("test", "TEST")["id"]
        migration = PlaneMigration(client)
        migration.snapshot(project_id)
        state = migration.resolve_state(project_id, "unstarted")
        desired = migration.desired(
            {"name": "n", "status": "Planned", "labels": ["new"], "description_html": "<p>d</p>"}, state
        )
        raw = client.create_item(project_id, "old", "", [])
        item = plane_target_item(raw)
        marker = Marker("source", "key")
        client.calls.clear()
        preview = migration.with_marker(item, marker)
        self.assertEqual((preview.marker, preview.marked), (marker, True))
        self.assertFalse([c for c in client.calls if c[0] in ("create_item", "update_item", "create_label")])
        attached = migration.attach_marker(item, marker)
        self.assertEqual(
            list([c for c in client.calls if c[0] == "update_item"][-1][3]), ["external_source", "external_id"]
        )
        migration.update_item(attached, desired, None)
        self.assertEqual(
            list([c for c in client.calls if c[0] == "update_item"][-1][3]),
            ["state", "labels", "parent", "description_html"],
        )
        other = Marker("source", "other")
        created = migration.create_item(project_id, desired, None, other)
        self.assertEqual(created.marker, other)

    def test_missing_parent_does_not_match_empty_remote_parent(self):
        client = FakePlane()
        project_id = client.create_project("test", "TEST")["id"]
        migration = PlaneMigration(client)
        migration.snapshot(project_id)
        state = migration.resolve_state(project_id, "unstarted")
        desired = migration.desired(
            {"name": "n", "status": "Planned", "labels": [], "description_html": "", "parent": "parent"}, state
        )
        item = plane_target_item(
            {"id": "i", "name": "n", "description_html": "", "state": state.id, "labels": [], "parent": ""}
        )
        self.assertFalse(migration.matches(item, desired, None))
