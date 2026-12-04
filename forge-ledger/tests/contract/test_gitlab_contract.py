import unittest

from ledger.gitlab import GitLabClient, GitLabSettings
from tests.contract.forge_contract import ForgeContract
from tests.gitlab_fake import FakeGitLab


class GitLabEnv:
    def __init__(self):
        self.server = FakeGitLab()
        self.forge = GitLabClient(GitLabSettings(self.server.base_url, self.server.token), sleep=lambda _: None)

    def issues(self, count):
        for page in range(1, (count + 49) // 50 + 1):
            rows = [
                {"iid": n, "title": str(n), "labels": [], "created_at": ""}
                for n in range((page - 1) * 50 + 1, min(page * 50, count) + 1)
            ]
            self.server.respond(
                f"/api/v4/projects/o%2Fn/issues?state=opened&scope=all&page={page}&per_page=50",
                200,
                rows,
                {"X-Next-Page": str(page + 1) if page * 50 < count else ""},
            )

    def statuses(self, *values):
        for value in values:
            self.server.respond("/api/v4/user", value, {})
        self.server.respond("/api/v4/user", 200, {"username": "test"})

    def draft_pull(self):
        self.server.respond(
            "/api/v4/projects/o%2Fn/merge_requests?state=opened&scope=all&page=1&per_page=50",
            200,
            [{"iid": 1, "draft": True}],
        )

    def failed_run(self):
        self.server.respond(
            "/api/v4/projects/o%2Fn/pipelines?order_by=id&sort=desc&page=1&per_page=50",
            200,
            [
                {
                    "id": 1,
                    "ref": "refs/merge-requests/1/head",
                    "sha": "a",
                    "source": "merge_request_event",
                    "status": "failed",
                    "created_at": "2026-01-01T00:00:00Z",
                }
            ],
        )


class GitLabTests(ForgeContract, unittest.TestCase):
    def setUp(self):
        self.env = GitLabEnv()
        self.addCleanup(self.env.server.close)
