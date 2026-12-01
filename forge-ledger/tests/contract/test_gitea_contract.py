import unittest

from ledger.gitea import GiteaClient, GiteaSettings
from tests.contract.forge_contract import ForgeContract
from tests.hub_fakes import FakeGiteaServer


class GiteaEnv:
    def __init__(self):
        self.server = FakeGiteaServer()
        self.forge = GiteaClient(
            GiteaSettings(self.server.base_url, "test"), sleep=lambda _: None, notify=lambda _: None
        )

    def issues(self, count):
        self.server.issues = [
            {"number": n, "title": str(n), "labels": [], "created_at": ""} for n in range(1, count + 1)
        ]

    def statuses(self, *values):
        self.server.status_queue = list(values)

    def draft_pull(self):
        self.server.pulls = [{"number": 1, "title": "draft", "draft": True, "created_at": ""}]

    def failed_run(self):
        self.server.runs = [
            {
                "id": 1,
                "run_number": 1,
                "event": "pull_request",
                "status": "completed",
                "conclusion": "failure",
                "path": "test@refs/pull/1/head",
                "pull_requests": [{"number": 1}],
                "started_at": "",
            }
        ]


class GiteaTests(ForgeContract, unittest.TestCase):
    def setUp(self):
        self.env = GiteaEnv()
        self.addCleanup(self.env.server.close)
