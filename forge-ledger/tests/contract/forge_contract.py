from dataclasses import asdict
from typing import Protocol

from ledger.adapters import ForgeAdapter
from ledger.errors import AuthError, ServiceError, UnavailableError
from ledger.hubview import count_ci_failures


class ForgeEnv(Protocol):
    forge: ForgeAdapter

    def issues(self, count: int) -> None: ...
    def statuses(self, *values: int) -> None: ...
    def draft_pull(self) -> None: ...
    def failed_run(self) -> None: ...


class ForgeContract:
    def test_lists_follow_pages(self):
        self.env.issues(120)
        self.assertEqual([row.number for row in self.env.forge.list_open_issues("o", "n")], list(range(1, 121)))

    def test_auth_error(self):
        self.env.statuses(401)
        with self.assertRaises(AuthError):
            self.env.forge.whoami()

    def test_rate_limit_then_success(self):
        self.env.statuses(429)
        self.assertTrue(self.env.forge.whoami())

    def test_server_error_is_unavailable(self):
        self.env.statuses(500, 500, 500, 500)
        with self.assertRaises(UnavailableError):
            self.env.forge.whoami()

    def test_redirect_is_refused(self):
        self.env.statuses(302)
        with self.assertRaises(ServiceError):
            self.env.forge.whoami()

    def test_draft_pull(self):
        self.env.draft_pull()
        self.assertTrue(self.env.forge.list_open_pulls("o", "n")[0].draft)

    def test_runs_feed_ci_failure_count(self):
        self.env.failed_run()
        runs = [asdict(row) for row in self.env.forge.list_runs("o", "n")]
        self.assertEqual(count_ci_failures(runs, {1}, "main"), 1)
