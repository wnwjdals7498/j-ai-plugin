"""Forge 커밋 조회·`PullInfo.body`·`DocHubSource` 규격 시험(가짜 HTTP만 쓴다)."""

from __future__ import annotations

import unittest
from typing import Any

from ledger.adapters import (
    CommitInfo,
    CommitList,
    DocDetail,
    DocHubSource,
    DocSummary,
    ForgeAdapter,
    PullInfo,
    walk_commit_pages,
)
from ledger.errors import ServiceError
from ledger.gitea import GiteaClient, GiteaError, GiteaSettings
from ledger.gitlab import GitLabClient, GitLabSettings
from tests.gitlab_fake import FakeGitLab
from tests.hub_fakes import FakeGiteaServer

TOKEN = "tok" + "e" * 30
URL = "https://forge.example.invalid/o/n/commit/"
_EMAIL = "author" + chr(64) + "mail.invalid"  # 작성자 이메일이 결과에 없는지 보는 값(리터럴 이메일 금지)


def _sha(number: int) -> str:
    return f"{number:040x}"


def _gitea_commit(number: int) -> dict[str, Any]:
    return {
        "sha": _sha(number),
        "html_url": f"{URL}{_sha(number)}",
        "commit": {
            "message": f"feat: 커밋 {number}\n\nWork: PROJ-{number}",
            "author": {"name": "작성자", "email": _EMAIL, "date": "2026-11-20T09:00:00+09:00"},
        },
        "parents": [{"sha": _sha(number - 1)}] if number > 1 else [],
    }


def _members(protocol: type) -> set[str]:
    return {n for n in vars(protocol) if not n.startswith("_") and callable(vars(protocol)[n])}


class WalkCommitPagesTest(unittest.TestCase):
    def test_max_pages_zero_reads_nothing(self) -> None:
        def fetch(page: int) -> tuple[list[CommitInfo], bool]:
            raise AssertionError("호출되면 안 된다")

        self.assertEqual(walk_commit_pages(fetch, "", 0), CommitList(truncated=True))


class GiteaCommitsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.server = FakeGiteaServer()
        self.addCleanup(self.server.close)
        self.client = GiteaClient(
            GiteaSettings(base_url=self.server.base_url, token=TOKEN), sleep=lambda _: None, notify=lambda _: None
        )

    def _fill(self, count: int) -> None:
        # 최신이 앞이다: count, count-1, ..., 1
        self.server.commits = [_gitea_commit(n) for n in range(count, 0, -1)]

    def _commit_requests(self) -> list[str]:
        return [path for _, path, _ in self.server.requests if "/commits" in path]

    def test_maps_fields_and_query(self) -> None:
        self._fill(3)
        result = self.client.list_default_branch_commits("o", "n")
        self.assertEqual([c.sha for c in result.commits], [_sha(3), _sha(2), _sha(1)])
        self.assertFalse(result.truncated)
        self.assertFalse(result.since_found)
        first = result.commits[0]
        self.assertEqual(
            first,
            CommitInfo(
                sha=_sha(3),
                message="feat: 커밋 3\n\nWork: PROJ-3",
                author="작성자",
                authored_at="2026-11-20T00:00:00Z",
                parents=(_sha(2),),
                url=f"{URL}{_sha(3)}",
            ),
        )
        self.assertEqual(result.commits[-1].parents, ())
        path = self._commit_requests()[0]
        for part in ("sha=main", "stat=false", "verification=false", "files=false", "page=1", "limit=50"):
            self.assertIn(part, path)
        # 저장소 정보 1회 + 커밋 쪽 1회. 작성자 이메일은 결과에 없다.
        self.assertEqual(self.client.calls, 2)
        self.assertNotIn("mail.invalid", repr(first))

    def test_walks_all_pages(self) -> None:
        self._fill(120)
        result = self.client.list_default_branch_commits("o", "n")
        self.assertEqual(len(result.commits), 120)
        self.assertEqual(result.commits[0].sha, _sha(120))
        self.assertEqual(result.commits[-1].sha, _sha(1))
        self.assertFalse(result.truncated)
        self.assertEqual(len(self._commit_requests()), 3)

    def test_stops_at_since_sha(self) -> None:
        self._fill(120)
        result = self.client.list_default_branch_commits("o", "n", since_sha=_sha(50))
        self.assertTrue(result.since_found)
        self.assertFalse(result.truncated)
        self.assertEqual(len(result.commits), 70)
        self.assertEqual(result.commits[-1].sha, _sha(51))
        self.assertNotIn(_sha(50), [c.sha for c in result.commits])
        self.assertEqual(len(self._commit_requests()), 2)  # 쪽 2에서 멈추고 쪽 3은 읽지 않는다

    def test_since_sha_is_newest_returns_nothing(self) -> None:
        self._fill(5)
        result = self.client.list_default_branch_commits("o", "n", since_sha=_sha(5))
        self.assertEqual(result, CommitList(since_found=True))

    def test_unknown_since_sha_reads_everything(self) -> None:
        self._fill(60)
        result = self.client.list_default_branch_commits("o", "n", since_sha=_sha(999))
        self.assertEqual(len(result.commits), 60)
        self.assertFalse(result.since_found)
        self.assertFalse(result.truncated)

    def test_truncated_at_page_limit(self) -> None:
        self._fill(120)
        result = self.client.list_default_branch_commits("o", "n", max_pages=2)
        self.assertEqual(len(result.commits), 100)
        self.assertTrue(result.truncated)
        self.assertEqual(len(self._commit_requests()), 2)

    def test_exact_fit_at_limit_is_not_truncated(self) -> None:
        self._fill(100)
        result = self.client.list_default_branch_commits("o", "n", max_pages=2)
        self.assertEqual(len(result.commits), 100)
        self.assertFalse(result.truncated)

    def test_since_sha_found_on_last_allowed_page_is_not_truncated(self) -> None:
        self._fill(120)
        result = self.client.list_default_branch_commits("o", "n", since_sha=_sha(30), max_pages=2)
        self.assertTrue(result.since_found)
        self.assertFalse(result.truncated)

    def test_default_limit_is_2000_commits(self) -> None:
        self._fill(2100)
        result = self.client.list_default_branch_commits("o", "n")
        self.assertEqual(len(result.commits), 2000)
        self.assertTrue(result.truncated)
        self.assertEqual(len(self._commit_requests()), 40)

    def test_empty_repository(self) -> None:
        self.server.repo["empty"] = True
        self.assertEqual(self.client.list_default_branch_commits("o", "n"), CommitList())
        self.assertEqual(self._commit_requests(), [])

    def test_repository_without_default_branch(self) -> None:
        self.server.repo["default_branch"] = ""
        self.assertEqual(self.client.list_default_branch_commits("o", "n"), CommitList())
        self.assertEqual(self._commit_requests(), [])

    def test_no_commits_on_branch(self) -> None:
        self.assertEqual(self.client.list_default_branch_commits("o", "n"), CommitList())

    def test_get_commit(self) -> None:
        self._fill(3)
        commit = self.client.get_commit("o", "n", _sha(2))
        self.assertEqual(commit.sha, _sha(2))
        self.assertEqual(commit.parents, (_sha(1),))
        self.assertIn(f"/git/commits/{_sha(2)}", self.server.requests[-1][1])

    def test_get_commit_missing(self) -> None:
        with self.assertRaises(GiteaError):
            self.client.get_commit("o", "n", _sha(9))

    def test_commit_without_sha_is_format_error(self) -> None:
        self.server.commits = [{"commit": {"message": "x"}}]
        with self.assertRaisesRegex(GiteaError, "형식 오류"):
            self.client.list_default_branch_commits("o", "n")

    def test_pull_body(self) -> None:
        self.server.pulls = [
            {"number": 1, "title": "a", "draft": False, "created_at": "2026-11-21T00:00:00Z", "body": "Work: P-1"},
            {"number": 2, "title": "b", "draft": False, "created_at": "2026-11-21T00:00:00Z", "body": None},
            {"number": 3, "title": "c", "draft": False, "created_at": "2026-11-21T00:00:00Z"},
        ]
        self.assertEqual([p.body for p in self.client.list_open_pulls("o", "n")], ["Work: P-1", "", ""])


class GitLabCommitsTest(unittest.TestCase):
    PROJECT = "/api/v4/projects/o%2Fn"

    def setUp(self) -> None:
        self.fake = FakeGitLab()
        self.addCleanup(self.fake.close)
        self.client = GitLabClient(GitLabSettings(self.fake.base_url, self.fake.token), sleep=lambda _: None)

    @staticmethod
    def _row(number: int) -> dict[str, Any]:
        return {
            "id": _sha(number),
            "short_id": _sha(number)[:8],
            "title": f"커밋 {number}",
            "message": f"feat: 커밋 {number}\n\nWork: PROJ-{number}",
            "author_name": "작성자",
            "author_email": _EMAIL,
            "authored_date": "2026-11-20T09:00:00.000+09:00",
            "committed_date": "2026-11-21T09:00:00.000+09:00",
            "parent_ids": [_sha(number - 1)] if number > 1 else [],
            "web_url": f"{URL}{_sha(number)}",
        }

    def _repo(self, branch: Any = "main") -> None:
        self.fake.respond(self.PROJECT, 200, {"path_with_namespace": "o/n", "default_branch": branch, "web_url": ""})

    def _page(self, page: int, numbers: list[int], next_page: Any = "") -> None:
        path = f"{self.PROJECT}/repository/commits?ref_name=main&per_page=50&page={page}"
        headers = {} if next_page is None else {"X-Next-Page": str(next_page)}
        self.fake.respond(path, 200, [self._row(n) for n in numbers], headers)

    def _commit_paths(self) -> list[str]:
        return [p for p in self.fake.paths if "/repository/commits" in p]

    def test_maps_fields_and_query(self) -> None:
        self._repo()
        self._page(1, [3, 2, 1])
        result = self.client.list_default_branch_commits("o", "n")
        self.assertEqual(
            result.commits[0],
            CommitInfo(
                sha=_sha(3),
                message="feat: 커밋 3\n\nWork: PROJ-3",
                author="작성자",
                authored_at="2026-11-20T00:00:00Z",
                parents=(_sha(2),),
                url=f"{URL}{_sha(3)}",
            ),
        )
        self.assertEqual([c.sha for c in result.commits], [_sha(3), _sha(2), _sha(1)])
        self.assertFalse(result.truncated)
        self.assertEqual(self._commit_paths(), [f"{self.PROJECT}/repository/commits?ref_name=main&per_page=50&page=1"])

    def test_walks_pages_by_next_page_header(self) -> None:
        self._repo()
        self._page(1, list(range(120, 70, -1)), next_page=2)
        self._page(2, list(range(70, 20, -1)), next_page=3)
        self._page(3, list(range(20, 0, -1)), next_page="")
        result = self.client.list_default_branch_commits("o", "n")
        self.assertEqual(len(result.commits), 120)
        self.assertFalse(result.truncated)
        self.assertEqual(len(self._commit_paths()), 3)

    def test_walks_pages_without_next_page_header(self) -> None:
        self._repo()
        self._page(1, list(range(60, 10, -1)), next_page=None)
        self._page(2, list(range(10, 0, -1)), next_page=None)
        result = self.client.list_default_branch_commits("o", "n")
        self.assertEqual(len(result.commits), 60)
        self.assertFalse(result.truncated)

    def test_stops_at_since_sha(self) -> None:
        self._repo()
        self._page(1, list(range(120, 70, -1)), next_page=2)
        self._page(2, list(range(70, 20, -1)), next_page=3)
        result = self.client.list_default_branch_commits("o", "n", since_sha=_sha(50))
        self.assertTrue(result.since_found)
        self.assertFalse(result.truncated)
        self.assertEqual(len(result.commits), 70)
        self.assertEqual(result.commits[-1].sha, _sha(51))
        self.assertEqual(len(self._commit_paths()), 2)

    def test_truncated_at_page_limit(self) -> None:
        self._repo()
        self._page(1, list(range(120, 70, -1)), next_page=2)
        self._page(2, list(range(70, 20, -1)), next_page=3)
        result = self.client.list_default_branch_commits("o", "n", max_pages=2)
        self.assertEqual(len(result.commits), 100)
        self.assertTrue(result.truncated)
        self.assertEqual(len(self._commit_paths()), 2)

    def test_exact_fit_at_limit_is_not_truncated(self) -> None:
        self._repo()
        self._page(1, list(range(100, 50, -1)), next_page=2)
        self._page(2, list(range(50, 0, -1)), next_page="")
        result = self.client.list_default_branch_commits("o", "n", max_pages=2)
        self.assertEqual(len(result.commits), 100)
        self.assertFalse(result.truncated)

    def test_empty_repository(self) -> None:
        self._repo(branch=None)
        self.assertEqual(self.client.list_default_branch_commits("o", "n"), CommitList())
        self.assertEqual(self._commit_paths(), [])

    def test_empty_page(self) -> None:
        self._repo()
        self._page(1, [])
        self.assertEqual(self.client.list_default_branch_commits("o", "n"), CommitList())

    def test_bad_next_page_is_error(self) -> None:
        self._repo()
        self._page(1, list(range(50, 0, -1)), next_page=9)
        with self.assertRaisesRegex(ServiceError, "다음 쪽 번호 오류"):
            self.client.list_default_branch_commits("o", "n")

    def test_non_list_is_error(self) -> None:
        self._repo()
        self.fake.respond(f"{self.PROJECT}/repository/commits?ref_name=main&per_page=50&page=1", 200, {})
        with self.assertRaisesRegex(ServiceError, "형식 오류"):
            self.client.list_default_branch_commits("o", "n")

    def test_get_commit(self) -> None:
        self.fake.respond(f"{self.PROJECT}/repository/commits/{_sha(2)}", 200, self._row(2))
        commit = self.client.get_commit("o", "n", _sha(2))
        self.assertEqual((commit.sha, commit.parents), (_sha(2), (_sha(1),)))

    def test_get_commit_missing(self) -> None:
        with self.assertRaises(ServiceError):
            self.client.get_commit("o", "n", _sha(9))

    def test_pull_body_from_description(self) -> None:
        mr = {"iid": 1, "title": "a", "created_at": "2026-11-21T00:00:00Z"}
        rows = [{**mr, "description": "Work: P-1"}, {**mr, "iid": 2, "description": None}, {**mr, "iid": 3}]
        self.fake.respond(f"{self.PROJECT}/merge_requests?state=opened&scope=all&page=1&per_page=50", 200, rows)
        pulls = self.client.list_open_pulls("o", "n")
        self.assertEqual([p.body for p in pulls], ["Work: P-1", "", ""])


class ContractShapeTest(unittest.TestCase):
    def test_forge_adapter_members(self) -> None:
        members = _members(ForgeAdapter)
        for name in ("whoami", "get_repo", "list_open_issues", "list_open_pulls", "list_runs"):
            self.assertIn(name, members)
        self.assertTrue({"list_default_branch_commits", "get_commit"} <= members)

    def test_clients_provide_new_methods(self) -> None:
        for client in (GiteaClient, GitLabClient):
            with self.subTest(client=client.__name__):
                missing = {n for n in _members(ForgeAdapter) if not callable(getattr(client, n, None))}
                self.assertEqual(missing, set())

    def test_pull_info_body_is_optional(self) -> None:
        pull = PullInfo(1, "a", False, "2026-11-21T00:00:00Z")
        self.assertEqual(pull.body, "")
        self.assertEqual(PullInfo(1, "a", False, "2026-11-21T00:00:00Z", "본문").body, "본문")

    def test_forge_fake_without_commit_methods_still_syncs(self) -> None:
        """커밋 메서드가 없는 기존 가짜 포지는 허브 동기화에서 호출되지 않아 그대로 동작한다."""
        from tests.test_hubsync import FakeForge

        fake = FakeForge()
        self.assertFalse(hasattr(fake, "list_default_branch_commits"))
        self.assertEqual(fake.list_open_pulls("o", "n")[0].body, "")

    def test_doc_hub_source_members_and_minimal_implementation(self) -> None:
        self.assertEqual(_members(DocHubSource), {"list_documents", "get_document"})

        class Fake:
            def list_documents(self, collection_id: str) -> list[DocSummary]:
                return [DocSummary("aB3kX9mP2q", "uuid-1", "제목", 5, "2026-11-20T00:00:00Z")]

            def get_document(self, doc_id: str) -> DocDetail:
                return DocDetail(doc_id, "uuid-1", "제목", 5, "2026-11-20T00:00:00Z", "본문")

        source: DocHubSource = Fake()
        summary = source.list_documents("col")[0]
        self.assertEqual((summary.doc_id, summary.revision), ("aB3kX9mP2q", 5))
        self.assertEqual(source.get_document(summary.doc_id).text, "본문")


if __name__ == "__main__":
    unittest.main()
