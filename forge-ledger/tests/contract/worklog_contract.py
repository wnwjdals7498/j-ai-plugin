from datetime import date
from typing import Protocol

from ledger.adapters import WorklogStore
from ledger.errors import UnavailableError
from ledger.worklog import Entry


class WorklogEnv(Protocol):
    store: WorklogStore

    def lose_response(self) -> None: ...
    def foreign_comment(self, entry: Entry) -> None: ...
    def offline(self) -> None: ...
    def comment_count(self) -> int: ...
    def inject_month_item_race(self, month: str) -> str:
        """조회 뒤 생성 전에 같은 월 항목을 만들고 그 id를 반환한다."""
        ...


class WorklogContract:
    def entry(self):
        return Entry(
            "a" * 32,
            "2026-11-26T11:25:00+09:00",
            "host",
            "manual",
            '첫 <줄> & "문자"\n```\n한글\n```',
            "workspace",
            "repo",
            "FL-12",
        )

    def entries(self):
        return self.env.store.list_entries(date(2026, 11, 1), date(2026, 11, 30))

    def test_body_round_trip(self):
        self.env.store.post_entry(self.entry())
        self.assertEqual([x.entry for x in self.entries()], [self.entry()])

    def test_same_id_is_not_posted_twice(self):
        first = self.env.store.post_entry(self.entry())
        self.assertEqual(self.env.store.post_entry(self.entry()), first)
        self.assertEqual(self.env.comment_count(), 1)

    def test_resend_after_lost_response(self):
        self.env.lose_response()
        with self.assertRaises(UnavailableError):
            self.env.store.post_entry(self.entry())
        self.env.store.post_entry(self.entry())
        self.assertEqual(self.env.comment_count(), 1)
        self.assertEqual([x.entry for x in self.entries()], [self.entry()])

    def test_duplicate_month_item_is_reused(self):
        existing = self.env.inject_month_item_race("2026-11")
        self.assertEqual(self.env.store.ensure_month_item("2026-11"), existing)

    def test_other_authors_comments_are_ignored(self):
        self.env.foreign_comment(self.entry())
        self.assertEqual(self.entries(), [])

    def test_offline_is_unavailable(self):
        self.env.offline()
        with self.assertRaises(UnavailableError):
            self.entries()
