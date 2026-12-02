from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from ledger.factory import CAPABILITIES, make_forge, make_pm, make_tracker
from ledger.flows import SecretFound
from ledger.plane import PlaneError
from tests.fakes import FakePlaneServer

PLUGIN = Path(__file__).resolve().parent.parent / "plugins" / "forge-ledger"


class FactoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.server = FakePlaneServer()
        self.addCleanup(self.server.close)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env = {
            "FORGE_LEDGER_PLANE_URL": self.server.base_url,
            "FORGE_LEDGER_PLANE_WORKSPACE": "workspace",
            "FORGE_LEDGER_PLANE_TOKEN": "tok" + "x" * 30,
            "FORGE_LEDGER_STATE_DIR": tmp.name,
        }
        self.fake_secret = str.join("", ("plane_", "api_", "a" * 32))

    def test_missing_setting_message(self) -> None:
        with self.assertRaisesRegex(PlaneError, "설정 없음: FORGE_LEDGER_PLANE_URL"):
            make_tracker("plane", {})

    def test_secret_workspace_is_refused_before_any_request(self) -> None:
        env = {**self.env, "FORGE_LEDGER_PLANE_WORKSPACE": self.fake_secret}
        with self.assertRaises(SecretFound):
            make_tracker("plane", env, check_workspace=True)
        self.assertEqual(self.server.requests, [])

    def test_forge_and_pm_without_token(self) -> None:
        self.assertEqual(
            make_forge("gitea", {"FORGE_LEDGER_GITEA_URL": "http://forge.invalid"}), (None, "http://forge.invalid")
        )
        self.assertEqual(make_pm("plane", {}, "ws"), (None, ""))

    def test_only_the_factory_builds_clients(self) -> None:
        offenders = [
            str(p)
            for p in PLUGIN.rglob("*.py")
            if p.name not in ("factory.py", "plane.py", "gitea.py")
            and re.search(r"\b(PlaneClient|GiteaClient)\(", p.read_text(encoding="utf-8"))
        ]
        self.assertEqual(offenders, [])

    def test_bundle_and_unknown_tracker(self) -> None:
        bundle = make_tracker("plane", self.env)
        self.assertEqual(bundle.capabilities, CAPABILITIES)
        self.assertEqual(CAPABILITIES, frozenset({"work", "hub", "documents", "plan_admin", "migration"}))
        self.assertIs(bundle.tracker.client, bundle.client)
        with self.assertRaises(ValueError):
            make_tracker("other", self.env)
