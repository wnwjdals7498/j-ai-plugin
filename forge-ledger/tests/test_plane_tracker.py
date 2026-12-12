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

    def test_blocker_line_may_be_any_line_of_an_html_body(self):
        source = self.make("완료", state="completed")
        self.store(source).update(external_source=MIGRATION_SOURCE, external_id="pmt:a")
        body = (
            "<h2>목표</h2><p>선행을 끝낸 뒤 시작한다</p>"
            "<h2>선행</h2><ul><li>차단: pmt:a</li></ul>"
            "<p>메모<br/>차단: pmt:b, pmt:a</p><h2>완료 조건</h2><p>시험 통과</p>"
        )
        item = self.make("후행", description=body)
        self.assertEqual(self.active(item).blockers, (Blocker("pmt:a", "completed"), Blocker("pmt:b", None)))
        # 본문 중간에 문장으로 들어간 `차단:`은 줄 머리가 아니므로 선행이 아니다.
        self.assertIsNone(self.active(self.make("문장", description="<p>이건 차단: 아님</p>")).blockers)

    def test_blocker_key_can_be_a_work_code(self):
        done = self.make("완료", state="completed")
        open_ = self.make("진행", state="started")
        item = self.make("후행", description=f"<h2>선행</h2><p>차단: {self.code(done)}, {self.code(open_)}, FL-99</p>")
        self.assertEqual(
            self.active(item).blockers,
            (Blocker(self.code(done), "completed"), Blocker(self.code(open_), "started"), Blocker("FL-99", None)),
        )

    def test_priority_is_read_and_unknown_values_are_none(self):
        cases = {"urgent": "urgent", "high": "high", "medium": "medium", "low": "low", "none": "none"}
        for given, shown in cases.items():
            item = self.make(f"p-{given}")
            self.store(item)["priority"] = given
            self.assertEqual(self.active(item).priority, shown)
        for odd in (None, "", "weird"):
            item = self.make("odd")
            self.store(item)["priority"] = odd
            self.assertEqual(self.active(item).priority, "none")
        self.assertEqual(self.active(self.make("필드 없음")).priority, "none")

    def test_listing_never_calls_the_relations_api(self):
        self.make("a")
        self.make("b", description="<p>차단: x</p>")
        self.client.calls.clear()
        self.tracker.list_active_items(self.project)
        self.assertNotIn("list_relations", [c[0] for c in self.client.calls])

    def _relations(self, item, *blockers, kind="blocked_by"):
        for blocker in blockers:
            self.client.add_relation(self.pid, item, kind, blocker)

    def test_relation_blockers_read_blocked_by_with_states(self):
        done = self.make("완료", state="completed")
        open_ = self.make("진행", state="started")
        item = self.make("후행", state="unstarted")
        self._relations(item, done, open_)
        self._relations(item, self.make("무관", state="started"), kind="blocking")  # blocked_by만 선행이다
        ref = self.tracker.find_item(self.code(item))
        self.assertEqual(
            self.tracker.relation_blockers(ref),
            (Blocker(self.code(done), "completed"), Blocker(self.code(open_), "started")),
        )

    def test_relation_blockers_accept_object_entries(self):
        open_ = self.make("진행", state="started")
        item = self.make("후행", state="unstarted")
        self._relations(item, {"id": open_})
        ref = self.tracker.find_item(self.code(item))
        self.assertEqual(self.tracker.relation_blockers(ref), (Blocker(self.code(open_), "started"),))

    def test_relation_blocker_with_unreadable_item_has_unknown_state(self):
        item = self.make("후행", state="unstarted")
        self._relations(item, "gone")
        ref = self.tracker.find_item(self.code(item))
        self.assertEqual(self.tracker.relation_blockers(ref), (Blocker("gone", None),))

    def test_relation_failure_falls_back_to_body_blockers_and_is_not_retried(self):
        done = self.make("완료", state="completed")
        item = self.make("후행", state="unstarted", description=f"<p>차단: {self.code(done)}</p>")
        ref = self.tracker.find_item(self.code(item))
        self.client.fail_on["list_relations"] = ServiceError("HTTP 404")
        self.assertEqual(self.tracker.relation_blockers(ref), ())
        self.assertEqual(self.tracker.item_blockers(ref), (Blocker(self.code(done), "completed"),))
        self.assertEqual(
            [c[0] for c in self.client.calls].count("list_relations"), 1
        )  # 한 번 실패하면 다시 부르지 않는다

    def test_client_without_relations_support_is_body_only(self):
        class Old:
            def __init__(self, inner):
                self.__dict__["inner"] = inner

            def __getattr__(self, name):
                if name == "list_relations":
                    raise AttributeError(name)
                return getattr(self.inner, name)

        tracker = PlaneTracker(Old(self.client))
        item = self.make("후행", state="unstarted")
        ref = tracker.find_item(self.code(item))
        self.assertEqual(tracker.relation_blockers(ref), ())
        self.assertIsNone(tracker.item_blockers(ref))

    def test_item_blockers_merge_body_and_relations(self):
        done = self.make("완료", state="completed")
        open_ = self.make("진행", state="started")
        item = self.make("후행", state="unstarted", description=f"<h2>선행</h2><p>차단: {self.code(done)}</p>")
        self._relations(item, open_, done)  # 같은 선행은 한 번만 센다
        ref = self.tracker.find_item(self.code(item))
        self.assertEqual(
            self.tracker.item_blockers(ref),
            (Blocker(self.code(done), "completed"), Blocker(self.code(open_), "started")),
        )
        self.assertIsNone(self.tracker.item_blockers(self.tracker.find_item(self.code(self.make("홀로")))))

    def test_relation_state_failure_falls_back_to_body_blockers(self):
        done = self.make("완료", state="completed")
        open_ = self.make("진행", state="started")
        item = self.make("후행", state="unstarted", description=f"<p>차단: {self.code(done)}</p>")
        self._relations(item, open_)
        ref = self.tracker.find_item(self.code(item))
        self.client.fail_on["list_states"] = ServiceError("HTTP 503")
        self.assertEqual(self.tracker.relation_blockers(ref), ())  # 예외로 중단하지 않는다
        self.client.fail_on.clear()
        self.assertEqual(self.tracker.item_blockers(ref), (Blocker(self.code(done), "completed"),))

    def test_item_blockers_reads_each_thing_once(self):
        done = self.make("완료", state="completed")
        open_ = self.make("진행", state="started")
        item = self.make("후행", state="unstarted", description=f"<p>차단: {self.code(done)}</p>")
        self._relations(item, open_)
        ref = self.tracker.find_item(self.code(item))
        self.client.calls.clear()
        self.tracker.item_blockers(ref)
        names = [c[0] for c in self.client.calls]
        self.assertEqual(names.count("list_states"), 1)
        self.assertEqual(names.count("list_items"), 1)
        self.assertEqual(names.count("get_item"), 0)  # 목록으로 읽은 선행은 다시 읽지 않는다
        self.assertEqual(names.count("list_relations"), 1)

    def test_relations_of_several_items_share_states_and_blocker_reads(self):
        blocker = self.make("선행", state="started")
        first = self.make("a", state="unstarted")
        second = self.make("b", state="unstarted")
        self._relations(first, blocker)
        self._relations(second, blocker)
        refs = [self.tracker.find_item(self.code(i)) for i in (first, second)]
        self.client.calls.clear()
        for ref in refs:
            self.assertEqual(self.tracker.relation_blockers(ref), (Blocker(self.code(blocker), "started"),))
        names = [c[0] for c in self.client.calls]
        self.assertEqual((names.count("list_states"), names.count("get_item")), (1, 1))

    def test_active_listing_primes_the_cache_for_relations(self):
        blocker = self.make("선행", state="started")
        item = self.make("후행", state="unstarted")
        self._relations(item, blocker)
        self.tracker.list_active_items(self.project)
        self.client.calls.clear()
        self.assertEqual(
            self.tracker.relation_blockers(self.tracker.find_item(self.code(item))),
            (Blocker(self.code(blocker), "started"),),
        )
        self.assertEqual([c[0] for c in self.client.calls if c[0] in ("list_states", "get_item")], [])

    def test_relation_object_entries_point_at_the_related_item_not_the_relation_row(self):
        open_ = self.make("진행", state="started")
        item = self.make("후행", state="unstarted")
        self._relations(item, {"id": "relation-row-1", "related_issue": open_})
        self._relations(item, {"id": "relation-row-2", "issue_id": open_})
        ref = self.tracker.find_item(self.code(item))
        self.assertEqual(self.tracker.relation_blockers(ref), (Blocker(self.code(open_), "started"),))
        from ledger.plane_tracker import _relation_ids

        self.assertEqual(_relation_ids([{"id": "row", "related_issue": "item"}]), ["item"])
        self.assertEqual(_relation_ids([{"id": "row", "issue_id": "item"}]), ["item"])
        self.assertEqual(_relation_ids([{"id": "only"}, "plain"]), ["only", "plain"])

    def test_item_blockers_dedupes_the_same_item_by_id(self):
        source = self.make("선행", state="started")
        self.store(source).update(external_source=MIGRATION_SOURCE, external_id="pmt:1")
        item = self.make("후행", state="unstarted", description=f"<p>차단: pmt:1, {self.code(source)}</p>")
        self._relations(item, source)  # 같은 항목을 본문 키 두 개와 관계가 모두 가리킨다
        ref = self.tracker.find_item(self.code(item))
        self.assertEqual(self.tracker.item_blockers(ref), (Blocker("pmt:1", "started"),))

    def test_blocker_line_ignores_headings_code_and_finds_nested_blocks(self):
        done = self.make("완료", state="completed")
        key = self.code(done)
        found = (Blocker(key, "completed"),)
        cases = {
            "중첩 목록": f"<ul><li>상위<ul><li>차단: {key}</li></ul></li></ul>",
            "div 안 문단": f"<div>소개<p>차단: {key}</p></div>",
            "표 셀": f"<table><tr><td>선행</td><td>차단: {key}</td></tr></table>",
            "인라인 코드 안의 키": f"<p>차단: <code>{key}</code></p>",
        }
        for name, body in cases.items():
            with self.subTest(name):
                self.assertEqual(self.active(self.make("후행 " + name, description=body)).blockers, found)
        ignored = {
            "코드 블록": f"<pre><code>차단: {key}</code></pre>",
            "인라인 코드 예시": f"<p>예: <code>차단: {key}</code></p>",
            "절 제목": "<h2>차단: 정책 설명</h2><p>본문</p>",
            "코드 블록 속 둘째 줄": f"<pre>예시\n차단: {key}</pre>",
        }
        for name, body in ignored.items():
            with self.subTest(name):
                self.assertIsNone(self.active(self.make("무시 " + name, description=body)).blockers)

    def test_apply_change_drops_the_cached_item_state(self):
        blocker = self.make("선행", state="started")
        item = self.make("후행", state="unstarted", description=f"<p>차단: {self.code(blocker)}</p>")
        ref = self.tracker.find_item(self.code(item))
        self.tracker.list_active_items(self.project)  # 목록과 상태를 읽어 둔다
        self.assertEqual(self.tracker.item_blockers(ref), (Blocker(self.code(blocker), "started"),))
        done = self.tracker.resolve_state(self.pid, "completed")
        self.tracker.apply_change(self.tracker.find_item(self.code(blocker)), ItemChange(done))
        self.assertEqual(self.tracker.item_blockers(ref), (Blocker(self.code(blocker), "completed"),))

    def test_apply_change_drops_the_cached_relation_blocker_state(self):
        blocker = self.make("선행", state="started")
        item = self.make("후행", state="unstarted")
        self._relations(item, blocker)
        ref = self.tracker.find_item(self.code(item))
        self.assertEqual(self.tracker.relation_blockers(ref), (Blocker(self.code(blocker), "started"),))
        done = self.tracker.resolve_state(self.pid, "completed")
        self.tracker.apply_change(self.tracker.find_item(self.code(blocker)), ItemChange(done))
        self.assertEqual(self.tracker.relation_blockers(ref), (Blocker(self.code(blocker), "completed"),))

    def test_reload_refreshes_the_cached_item(self):
        blocker = self.make("선행", state="started")
        item = self.make("후행", state="unstarted")
        self._relations(item, blocker)
        ref = self.tracker.find_item(self.code(item))
        blocker_ref = self.tracker.find_item(self.code(blocker))
        self.assertEqual(self.tracker.relation_blockers(ref), (Blocker(self.code(blocker), "started"),))
        self.client.update_item(self.pid, blocker, {"state": f"{self.pid}-state-completed"})  # 다른 곳에서 끝났다
        self.tracker.reload(blocker_ref)
        self.assertEqual(self.tracker.relation_blockers(ref), (Blocker(self.code(blocker), "completed"),))

    def test_example_code_does_not_pull_the_following_text_to_the_line_start(self):
        done = self.make("완료", state="completed")
        key = self.code(done)
        item = self.make("후행", description=f"<p><code>차단: 예시</code> 차단: {key}</p>")
        self.assertIsNone(self.active(item).blockers)
        again = self.make("뒤 문장", description=f"<p>예시 <code>차단: 예시</code></p><p>차단: {key}</p>")
        self.assertEqual(self.active(again).blockers, (Blocker(key, "completed"),))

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
