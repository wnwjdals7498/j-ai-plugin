import unittest

from ledger.plane_tracker import PlaneTracker, pick_state
from ledger.adapters import Blocker, ItemChange, ItemRef, MIGRATION_SOURCE, ProjectInfo
from ledger.errors import ServiceError
from tests.fakes import FakePlane
from tests.fixtures_replay import ReplayPlane, require_fixture, require_synthetic_fixture


def ref_for(item_id):
    return ItemRef(item_id, "", "", "", "", (), "")


class PlaneTrackerTest(unittest.TestCase):
    def setUp(self):
        self.client = FakePlane()
        p = self.client.create_project("프로젝트", "FL")
        self.pid = p["id"]
        self.project = ProjectInfo(self.pid, "FL", "프로젝트")
        self.tracker = PlaneTracker(self.client)

    def make(self, title, state="started", description="", labels=()):
        label_ids = []
        for name in labels:
            existing = next((x for x in self.client.list_labels(self.pid) if x["name"] == name), None)
            label_ids.append((existing or self.client.create_label(self.pid, name, "#6b7280"))["id"])
        return self.client.create_item(self.pid, title, description, label_ids, state=f"{self.pid}-state-{state}")["id"]

    def store(self, item):
        return self.client._stored_item(self.pid, item)

    def code(self, item):
        return f"FL-{self.store(item)['sequence_id']}"

    def active(self, item):
        return next(a for a in self.tracker.list_active_items(self.project) if a.ref.id == item)

    def updates(self):
        return [call[3] for call in self.client.calls if call[0] == "update_item"]

    def test_find_item_and_missing(self):
        self.make("작업")
        ref = self.tracker.find_item("FL-1")
        self.assertEqual((ref.code, ref.title, ref.assignee_ids), ("FL-1", "작업", ()))
        with self.assertRaisesRegex(ServiceError, "항목 없음: FL-9"):
            self.tracker.find_item("FL-9")
        self.assertEqual(self.tracker.find_project("FL"), self.project)
        self.assertIsNone(self.tracker.find_project("NO"))
        self.assertEqual(self.tracker.current_user_id(), self.client.whoami_id())

    def test_comment_lines_survive_editor_markup(self):
        item = self.make("댓글")
        cases = {
            '<p class="a"></p><p class="editor-paragraph" data-id="1">[착수] h 2026-11-26T00:00:00+00:00</p>': "[착수] h 2026-11-26T00:00:00+00:00",
            "<p>[인계] did: a<br/>next</p>": "[인계] did: a",
            "<p><span>[종료]</span> done ref=c1</p>": "[종료] done ref=c1",
            "<p>[검증] head=abc exit=0 cmd=a &lt;b&gt;</p>": "[검증] head=abc exit=0 cmd=a <b>",
        }
        for markup, first in cases.items():
            self.client.create_comment(self.pid, item, markup)
            lines = self.tracker.list_comments(self.tracker.find_item(self.code(item)))[-1].lines
            self.assertEqual(next(line.strip() for line in lines if line.strip()), first)
        ref = self.tracker.find_item(self.code(item))
        cid = self.tracker.add_comment(ref, ['[착수] h <x> & "y"'])
        comment = self.client.list_comments(self.pid, item)[-1]
        self.assertEqual((cid, comment["comment_html"]), (comment["id"], '<p>[착수] h &lt;x&gt; &amp; "y"</p>'))

    def test_blockers_from_edited_description(self):
        source = self.make("완료", state="completed")
        self.store(source).update(external_source=MIGRATION_SOURCE, external_id="pmt:a")
        item = self.make("후행", description='<p class="x"></p><p data-y="1">차단: pmt:a,&nbsp;pmt:b</p>')
        self.assertEqual(self.active(item).blockers, (Blocker("pmt:a", "completed"), Blocker("pmt:b", None)))
        self.assertIsNone(self.active(self.make("보통", description="<p>본문</p>")).blockers)
        duplicate = self.make("중복", state="completed")
        self.store(duplicate).update(external_source=MIGRATION_SOURCE, external_id="pmt:a", parent=item)
        active = self.active(item)
        self.assertTrue(active.has_children)
        self.assertIsNone(active.blockers[0].state)
        self.client.calls.clear()
        self.tracker.list_active_items(self.project)
        self.assertEqual([c[0] for c in self.client.calls], ["list_items", "list_states", "list_labels"])

    def test_blocker_lookup_indexes_items_once(self):
        first = self.make("선행", state="completed")
        self.store(first).update(external_source=MIGRATION_SOURCE, external_id="source")
        for n in range(80):
            self.make(str(n), description="<p>차단: source</p>")
        items = self.client.list_items(self.pid)
        counts = [0]

        class Counted(dict):
            def get(self, key, *args):
                if key == "external_source":
                    counts[0] += 1
                return super().get(key, *args)

        from unittest.mock import patch

        with patch.object(self.client, "list_items", return_value=[Counted(i) for i in items]):
            active = self.tracker.list_active_items(self.project)
        self.assertEqual(len(active), 80)
        self.assertTrue(all(a.blockers == (Blocker("source", "completed"),) for a in active))
        self.assertLessEqual(counts[0], len(items) * 2)

    def test_blocker_index_empty_duplicate_and_unknown_state(self):
        first = self.make("선행", state="completed")
        self.store(first).update(external_source=MIGRATION_SOURCE, external_id="dup")
        second = self.make("중복", state="completed")
        self.store(second).update(external_source=MIGRATION_SOURCE, external_id="dup")
        unknown = self.make("미등록")
        self.store(unknown).update(external_source=MIGRATION_SOURCE, external_id="unknown", state="missing")
        numeric = self.make("숫자", state="completed")
        self.store(numeric).update(external_source=MIGRATION_SOURCE, external_id=123)
        active = self.make("대상", description="<p>차단: , dup, unknown, 123</p>")
        self.assertEqual(
            self.active(active).blockers,
            (Blocker("", None), Blocker("dup", None), Blocker("unknown", None), Blocker("123", "completed")),
        )

    def test_zero_numeric_key_is_not_string_zero(self):
        numeric = self.make("숫자", state="completed")
        self.store(numeric).update(external_source=MIGRATION_SOURCE, external_id=0)
        active = self.make("대상", description="<p>차단: 0</p>")
        self.assertEqual(self.active(active).blockers, (Blocker("0", None),))
        textual = self.make("문자열", state="completed")
        self.store(textual).update(external_source=MIGRATION_SOURCE, external_id="0")
        self.assertEqual(self.active(active).blockers, (Blocker("0", "completed"),))

    def test_null_and_unknown_fields(self):
        item = self.make("빈 값")
        self.store(item).update(labels=None, assignees=None)
        self.assertEqual((self.active(item).labels, self.active(item).ref.assignee_ids), ((), ()))
        ghost = self.make("없는 상태")
        self.store(ghost)["state"] = "gone"
        self.assertNotIn(ghost, [a.ref.id for a in self.tracker.list_active_items(self.project)])
        nothing = self.make("상태 없음")
        self.store(nothing)["state"] = None
        self.assertEqual(self.tracker.find_item(self.code(nothing)).state_id, "None")

    def test_resolve_state_translates_canceled(self):
        self.assertEqual(self.tracker.resolve_state(self.pid, "canceled").id, f"{self.pid}-state-cancelled")
        with self.assertRaisesRegex(ValueError, "Plane에 상태 그룹이 없음: cancelled"):
            pick_state([{"id": "1", "group": "started"}], "canceled")

    def test_apply_change_writes_only_differences(self):
        ref = self.tracker.find_item(self.code(self.make("대상", labels=["keep", "paused"])))
        cancelled = self.tracker.resolve_state(self.pid, "canceled")
        self.tracker.apply_change(ref, ItemChange(cancelled, ("failed",), ("failed", "paused", "skipped"), ("user-1",)))
        body = self.updates()[-1]
        self.assertEqual(list(body), ["state", "labels", "assignees"])
        names = {x["id"]: x["name"] for x in self.client.list_labels(self.pid)}
        self.assertEqual([names[x] for x in body["labels"]], ["keep", "failed"])
        again, count = self.tracker.reload(ref), len(self.updates())
        self.tracker.apply_change(again, ItemChange(cancelled, ("failed",), ("failed", "paused", "skipped")))
        self.assertEqual(len(self.updates()), count)
        self.tracker.apply_change(again, ItemChange(cancelled, (), (), ("user-1",)))
        self.assertEqual(list(self.updates()[-1]), ["state", "assignees"])

    def test_apply_change_state_only(self):
        ref = self.tracker.find_item(self.code(self.make("대상")))
        completed = self.tracker.resolve_state(self.pid, "completed")
        self.tracker.apply_change(ref, ItemChange(completed))
        self.assertEqual(self.updates(), [{"state": completed.id}])

    def test_real_fixture_work_comments(self):
        snapshot, expected = require_fixture(self, "work_comments")
        tracker, records = PlaneTracker(ReplayPlane(snapshot)), 0
        for item_id in snapshot["comments"]:
            for comment in tracker.list_comments(ref_for(item_id)):
                first = next((line.strip() for line in comment.lines if line.strip()), "")
                self.assertEqual(first, expected["first_lines"][comment.id])
                records += first.startswith(("[착수", "[인계]", "[검증]", "[종료]"))
        self.assertEqual(records, expected["counts"]["work_comments"])
        self.assertGreaterEqual(records, 1)

    def test_synthetic_fixture_blocked_items(self):
        snapshot, expected = require_synthetic_fixture("blocked_items")
        tracker = PlaneTracker(ReplayPlane(snapshot))
        count = sum(
            1
            for project in snapshot["projects"]
            for item in tracker.list_active_items(
                ProjectInfo(str(project["id"]), str(project["identifier"]), str(project.get("name", "")))
            )
            if item.blockers is not None
        )
        self.assertEqual(count, expected["counts"]["blocked_items"])
        self.assertGreaterEqual(count, 1)


if __name__ == "__main__":
    unittest.main()
