from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from ledger.cli import _build_parser, main
from ledger.errors import (
    AuthError,
    ConflictError,
    DuplicateError,
    ServiceError,
    UnavailableError,
    UnsupportedError,
    WorklogProjectMissing,
    redact_connection_error,
)
from ledger.gitea import GiteaAuthError, GiteaError, GiteaUnavailable
from ledger.logcli import run_log
from ledger.plane import PlaneAuthError, PlaneConflict, PlaneDuplicate, PlaneError, PlaneUnavailable
from ledger.profiles import Connection
from ledger.worklog_plane import PlaneWorklogMissing
from tests.test_logcli import FakePlane, NOW
from tests.platform_support import state_env


class ErrorTest(unittest.TestCase):
    def test_gitlab_named_credentials_and_redaction(self):
        standard_url = "https://standard.example:8443/"
        named_url = "https://named.example/"
        standard_token = "-".join(("standard", "synthetic", "credential"))
        named_token = "-".join(("named", "synthetic", "credential"))
        env = {
            "FORGE_LEDGER_GITLAB_URL": standard_url,
            "FORGE_LEDGER_GITLAB_TOKEN": standard_token,
            "NAMED_TOKEN": named_token,
        }
        original_message = " ".join(
            (
                standard_url,
                standard_token,
                named_url,
                named_token,
                standard_url.upper(),
                "STANDARD.EXAMPLE",
                "named.example",
            )
        )
        redacted = redact_connection_error(
            original_message, env, [Connection("gitlab", named_url, token_env="NAMED_TOKEN")]
        )
        for value in (standard_url, standard_token, named_url, named_token):
            self.assertIn(value, original_message)
            self.assertNotIn(value, redacted)
        self.assertEqual(redacted, " ".join(["[REDACTED]"] * 7))

    def test_custom_token_never_falls_back_to_standard(self):
        custom_value = "synthetic-credential-long"
        fake_server = type("Server", (), {"base_url": "https://" + "test.invalid"})()
        env = {"CUSTOM_TOKEN": custom_value, "FORGE_LEDGER_PLANE_TOKEN": "-".join(("synthetic", "credential"))}
        before_env = dict(env)
        conn = Connection("plane", fake_server.base_url, token_env="CUSTOM_TOKEN")
        message = str(ServiceError(custom_value + "\n" + fake_server.base_url))
        safe_message = redact_connection_error(message, env, [conn])
        self.assertNotIn(custom_value, safe_message)
        self.assertNotIn("-long", safe_message)
        self.assertNotIn(fake_server.base_url, safe_message)
        self.assertNotIn("\n", safe_message)
        self.assertEqual(env, before_env)
        self.assertEqual(redact_connection_error("안전한 오류", {}, []), "안전한 오류")

    def test_redacts_url_variants_without_masking_unrelated_text(self):
        url = "https://" + "h.example:8443/"
        address = url.rstrip("/")
        host = "h.example:8443"
        for env, connections in (
            ({}, [Connection("plane", url)]),
            ({"FORGE_LEDGER_PLANE_URL": url}, []),
            ({"FORGE_LEDGER_GITEA_URL": url}, []),
        ):
            with self.subTest(env=env, connections=connections):
                safe = redact_connection_error(f"{url} {address} {host} H.Example {url.upper()}", env, connections)
                self.assertEqual(safe, " ".join(["[REDACTED]"] * 5))
        self.assertEqual(redact_connection_error(host + ".", {}, [Connection("plane", url)]), "[REDACTED].")
        self.assertEqual(redact_connection_error("안전한 오류", {}, [Connection("plane")]), "안전한 오류")
        self.assertEqual(redact_connection_error("safe cat", {}, [Connection("plane", "https://a/")]), "safe cat")
        self.assertEqual(
            redact_connection_error("host a failed", {}, [Connection("plane", "https://a/")]), "host [REDACTED] failed"
        )

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.tmp = Path(self.tmpdir.name)

    def test_hierarchy(self):
        for cls, bases in (
            (PlaneAuthError, (PlaneError, AuthError)),
            (PlaneUnavailable, (PlaneError, UnavailableError)),
            (PlaneConflict, (PlaneError, ConflictError)),
            (PlaneDuplicate, (PlaneError, DuplicateError)),
            (GiteaAuthError, (GiteaError, AuthError)),
            (GiteaUnavailable, (GiteaError, UnavailableError)),
            (PlaneWorklogMissing, (PlaneError, WorklogProjectMissing)),
        ):
            for base in bases:
                self.assertTrue(issubclass(cls, base), (cls, base))
        self.assertTrue(issubclass(PlaneError, ServiceError))
        self.assertTrue(issubclass(GiteaError, ServiceError))

    def test_duplicate_keeps_message_and_id(self):
        exc = PlaneDuplicate("c-1")
        self.assertEqual((str(exc), exc.existing_id), ("Plane 원천 표식 중복", "c-1"))

    def test_cli_exit_codes(self):
        for exc, code in (
            (ConflictError("x"), 3),
            (UnsupportedError("x"), 5),
            (AuthError("x"), 2),
            (UnavailableError("x"), 2),
            (ServiceError("x"), 2),
            (ValueError("x"), 1),
        ):
            with patch("ledger.records.RepoLedgerStore.add_fact", side_effect=exc), redirect_stderr(io.StringIO()):
                self.assertEqual(
                    main(["--repo", str(self.tmp), "fact", "add", "a"], env=state_env(self.tmp)), code, exc
                )

    def test_show_missing_project_by_type(self):
        env = {"FORGE_LEDGER_STATE_DIR": str(self.tmp), "FORGE_LEDGER_PLANE_WORKSPACE": "forge"}
        store = FakePlane()
        out, err = io.StringIO(), io.StringIO()
        add = _build_parser().parse_args(["log", "add", "로컬 기록"])
        self.assertEqual(run_log(add, env, now=lambda: NOW, out=out, err=err, make_store=lambda _: None), 0)
        show = _build_parser().parse_args(["log", "show"])
        message = "작업 일지 프로젝트 없음: WLOG"
        for exc, code in ((WorklogProjectMissing(message), 0), (ServiceError(message), 1)):
            out, err = io.StringIO(), io.StringIO()
            with patch.object(store, "list_entries", side_effect=exc):
                self.assertEqual(
                    run_log(show, env, now=lambda: NOW, out=out, err=err, make_store=lambda _: store), code
                )
            if code == 0:
                self.assertIn(message, out.getvalue())
                self.assertIn("로컬 기록", out.getvalue())
            else:
                self.assertIn(message, err.getvalue())
