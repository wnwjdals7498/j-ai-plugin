from __future__ import annotations

import unittest
from dataclasses import asdict
from typing import Any

from ledger.errors import ServiceError
from ledger.gitlab_runs import translate_run
from ledger.hubview import count_ci_failures


def row(number: int = 8, **changes: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "id": number,
        "status": "failed",
        "source": "push",
        "ref": "topic",
        "sha": "b",
        "created_at": "2026-01-02T03:04:05+02:00",
    }
    result.update(changes)
    return result


class GitLabRunsTest(unittest.TestCase):
    def test_run_translation_table(self) -> None:
        heads = {("topic", "b"): (3, 5), ("topic", "other"): (9,)}
        for status, expected in (
            ("success", ("completed", "success")),
            ("failed", ("completed", "failure")),
            ("canceled", ("completed", "cancelled")),
            ("skipped", ("completed", "skipped")),
            ("running", ("running", "")),
            ("future_state", ("future_state", "")),
            ("completed", ("unknown", "")),
        ):
            with self.subTest(status=status):
                run = translate_run(row(status=status), heads)
                self.assertEqual((run.status, run.conclusion), expected)
        failed = translate_run(row(), heads)
        unknown = translate_run(row(status="future_state"), heads)
        reserved = translate_run(row(30, status="completed", ref="main"), heads)
        older_failed_push = translate_run(row(20, ref="main"), heads)
        self.assertEqual((failed.run_id, failed.run_number, failed.event, failed.workflow), (8, 8, "push", ""))
        self.assertEqual((failed.ref, failed.head_sha, failed.pull_numbers), ("refs/heads/topic", "b", (3, 5)))
        self.assertEqual(failed.started_at, "2026-01-02T01:04:05Z")
        self.assertEqual((unknown.status, unknown.conclusion), ("future_state", ""))
        self.assertEqual((reserved.status, reserved.conclusion), ("unknown", ""))
        translated = [
            failed,
            translate_run(row(9, status="success", ref="refs/merge-requests/3/head", name="other"), heads),
            older_failed_push,
            translate_run(row(40, status="running", ref="main"), heads),
            translate_run(row(31, ref="main", tag=True), heads),
            translate_run(row(32, ref="main", source="schedule"), heads),
            translate_run(row(33, ref="main", source="web"), heads),
            translate_run(row(34, ref="topic", sha="different"), heads),
            translate_run(row(35, ref="refs/merge-requests/9/merge"), heads),
        ]
        self.assertEqual(count_ci_failures([asdict(r) for r in translated], {3, 5}, "main"), 2)
        self.assertEqual(count_ci_failures([asdict(reserved), asdict(older_failed_push)], set(), "main"), 1)
        for invalid in (
            row(id=True),
            row(id="8"),
            row(created_at=None),
            row(started_at=""),
            row(started_at="2026-01-01T00:00:00"),
            row(started_at="bad-sensitive-value"),
            row(sha=[]),
            row(status=[]),
            row(source=[]),
            row(ref=[]),
            row(started_at=5),
            row(tag="yes"),
            {key: value for key, value in row().items() if key != "created_at"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ServiceError) as caught:
                translate_run(invalid, heads)
            self.assertNotIn("bad-sensitive-value", str(caught.exception))
        branch_no_sha = translate_run(row(sha=None), heads)
        mr7_no_sha = translate_run(row(ref="refs/merge-requests/7/head", sha=None), heads)
        self.assertEqual((branch_no_sha.head_sha, branch_no_sha.pull_numbers), ("", ()))
        self.assertEqual((mr7_no_sha.head_sha, mr7_no_sha.pull_numbers), ("", (7,)))

    def test_excluded_runs_do_not_replace_default_branch_failure(self) -> None:
        older_failed_push = translate_run(row(20, ref="main"), {})
        for label, changes in (
            ("tag", {"tag": True}),
            ("schedule", {"source": "schedule"}),
            ("web", {"source": "web"}),
        ):
            with self.subTest(label=label):
                newer_success = translate_run(row(21, status="success", ref="main", **changes), {})
                self.assertEqual(
                    count_ci_failures([asdict(older_failed_push), asdict(newer_success)], set(), "main"), 1
                )

    def test_refs_and_times(self) -> None:
        heads = {("topic", "b"): (3,)}
        for ref, tag, expected_ref, pulls in (
            ("refs/heads/topic", False, "refs/heads/topic", (3,)),
            ("refs/tags/main", True, "refs/tags/main", ()),
            ("main", True, "refs/tags/main", ()),
            ("refs/merge-requests/7/merge", False, "refs/merge-requests/7/merge", (7,)),
            ("refs/merge-requests/7/train", False, "refs/merge-requests/7/train", (7,)),
            ("refs/merge-requests/0/head", False, "refs/merge-requests/0/head", ()),
            ("refs/merge-requests/7/head/extra", False, "refs/merge-requests/7/head/extra", ()),
        ):
            with self.subTest(ref=ref):
                run = translate_run(row(ref=ref, tag=tag), heads)
                self.assertEqual((run.ref, run.pull_numbers), (expected_ref, pulls))
        self.assertEqual(translate_run(row(started_at=None), heads).started_at, "2026-01-02T01:04:05Z")
        self.assertEqual(
            translate_run(row(started_at="2026-01-02T03:04:05Z"), heads).started_at, "2026-01-02T03:04:05Z"
        )
