from __future__ import annotations

import re
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from ledger.factory import CAPABILITIES, connection_env, make_forge, make_pm, make_tracker
from ledger.flows import SecretFound
from ledger.plane import PlaneError
from ledger.profiles import Connection
from ledger.settings import resolve_settings
from tests.fakes import FakePlaneServer

PLUGIN = Path(__file__).resolve().parent.parent / "plugins" / "forge-ledger"


class FactoryTest(unittest.TestCase):
    def test_make_pm_uses_selected_connection_and_workspace_fallback(self) -> None:
        other = FakePlaneServer()
        self.addCleanup(other.close)
        env = {**self.env, "CUSTOM_TOKEN": "-".join(("selected", "token"))}
        before = dict(env)
        conn = Connection("plane", other.base_url, "selected-workspace", "CUSTOM_TOKEN")
        settings = replace(resolve_settings(Path(env["FORGE_LEDGER_STATE_DIR"]), env), tracker_conn=conn)
        client, url = make_pm(settings, env, "fallback-ws")
        self.assertEqual(url, other.base_url)
        assert client is not None
        client.list_projects()
        self.assertIn("selected-workspace", other.requests[-1].path)
        self.assertEqual(other.requests[-1].headers.get("X-API-Key"), env["CUSTOM_TOKEN"])
        settings = replace(settings, tracker_conn=replace(conn, workspace=""))
        client, url = make_pm(settings, env, "fallback-ws")
        self.assertEqual(url, other.base_url)
        assert client is not None
        client.list_projects()
        self.assertIn("fallback-ws", other.requests[-1].path)
        self.assertEqual(other.requests[-1].headers.get("X-API-Key"), env["CUSTOM_TOKEN"])
        missing = {key: value for key, value in env.items() if key != "CUSTOM_TOKEN"}
        self.assertEqual(make_pm(settings, missing, "fallback-ws"), (None, other.base_url))
        self.assertEqual(self.server.requests, [])
        self.assertEqual(len(other.requests), 2)
        self.assertEqual(env, before)

    def test_custom_token_never_falls_back_to_standard(self) -> None:
        conn = Connection("plane", url=self.server.base_url, token_env="CUSTOM_TOKEN")
        before_env = dict(self.env)
        effective = connection_env(conn, self.env)
        self.assertEqual(effective.get("FORGE_LEDGER_PLANE_TOKEN", ""), "")
        self.assertEqual(self.env, before_env)
        with self.assertRaises(PlaneError):
            make_tracker("plane", effective)
        self.assertEqual(self.server.requests, [])

    def test_connections_use_selected_values_without_mutating_environment(self) -> None:
        other = FakePlaneServer()
        self.addCleanup(other.close)
        env = {**self.env, "CUSTOM_TOKEN": "-".join(("selected", "token"))}
        env["FORGE_LEDGER_GITEA_TOKEN"] = "".join(("orig", "inal"))
        before = dict(env)
        conn = Connection("plane", other.base_url, "selected-workspace", "CUSTOM_TOKEN")
        settings = replace(resolve_settings(Path(env["FORGE_LEDGER_STATE_DIR"]), env), tracker_conn=conn)
        bundle = make_tracker(settings, env)
        bundle.client.list_projects()
        self.assertEqual(self.server.requests, [])
        self.assertEqual(other.requests[0].headers.get("X-API-Key"), "selected-token")
        self.assertIn("selected-workspace", other.requests[0].path)
        self.assertEqual(env, before)
        forge_env = connection_env(Connection("gitea", other.base_url, token_env="CUSTOM_TOKEN"), env)
        settings = replace(settings, forge_conn=Connection("gitea", other.base_url, token_env="CUSTOM_TOKEN"))
        with patch("ledger.factory.make_shared_limiter") as limiter:
            forge, url = make_forge(settings, env)
        self.assertIsNotNone(forge)
        self.assertEqual(url, other.base_url)
        self.assertEqual(limiter.call_args.args[:2], (other.base_url, "selected-token"))
        self.assertEqual(forge_env["FORGE_LEDGER_GITEA_TOKEN"], "selected-token")
        self.assertEqual(env, before)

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
