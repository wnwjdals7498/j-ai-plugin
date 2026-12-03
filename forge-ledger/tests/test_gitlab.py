from __future__ import annotations

import io
import unittest
from contextlib import redirect_stderr

from ledger.errors import ServiceError
from ledger.gitlab import GitLabClient, GitLabSettings
from tests.gitlab_fake import FakeGitLab


class GitLabClientTest(unittest.TestCase):
    def test_project_get_stays_on_configured_server(self) -> None:
        fake = FakeGitLab()
        other = FakeGitLab()
        self.addCleanup(fake.close)
        self.addCleanup(other.close)
        fake.respond("/install/api/v4/projects/A%2FB%2FC", 200, {"path_with_namespace": "A/B/C"})
        fake.respond("/install/api/v4/user", 302, {}, {"Location": other.base_url})
        client = GitLabClient(GitLabSettings(fake.base_url + "/install", fake.token), sleep=lambda _: None)
        self.assertEqual(client.get_repo("A/B", "C").full_name, "A/B/C")
        self.assertEqual(fake.paths, ["/install/api/v4/projects/A%2FB%2FC"])
        self.assertTrue(fake.auth_matches)
        with self.assertRaisesRegex(ServiceError, "프로젝트 경로가 바뀌었을 수 있음, 원격 주소 확인") as caught:
            client.whoami()
        self.assertNotIn(other.base_url, str(caught.exception))
        self.assertEqual(other.paths, [])


class GitLabBoundaryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeGitLab()
        self.addCleanup(self.fake.close)
        self.sleeps: list[float] = []
        self.notices: list[str] = []
        self.client = GitLabClient(
            GitLabSettings(self.fake.base_url, self.fake.token), sleep=self.sleeps.append, notify=self.notices.append
        )

    def test_settings(self) -> None:
        for env, key in (
            ({}, "FORGE_LEDGER_GITLAB_URL"),
            ({"FORGE_LEDGER_GITLAB_URL": self.fake.base_url}, "FORGE_LEDGER_GITLAB_TOKEN"),
        ):
            with self.subTest(key=key), self.assertRaisesRegex(ServiceError, "설정 없음: " + key):
                GitLabSettings.from_env(env)
        settings = GitLabSettings.from_env(
            {"FORGE_LEDGER_GITLAB_URL": self.fake.base_url, "FORGE_LEDGER_GITLAB_TOKEN": self.fake.token}
        )
        self.assertNotIn(self.fake.token, repr(settings))
        for url in ("invalid", "http://127.0.0.1:abc", "http://:8080", "http://[abc"):
            with self.subTest(url=url), self.assertRaises(ServiceError):
                GitLabClient(GitLabSettings(url, self.fake.token))

    def test_success_and_header(self) -> None:
        self.fake.respond("/api/v4/user", 200, {"username": "tester"}, {"X-Next-Page": "2"})
        self.assertEqual(self.client._get("/user"), ({"username": "tester"}, "2"))
        self.assertEqual(self.client.calls, 1)
        self.assertTrue(self.fake.auth_matches)

    def test_redirects_do_not_disclose(self) -> None:
        other = FakeGitLab()
        self.addCleanup(other.close)
        for status in (301, 302):
            body = "redirect-body-marker"
            self.fake.respond("/api/v4/user", status, body, {"Location": other.base_url})
            stderr = io.StringIO()
            with redirect_stderr(stderr), self.assertRaisesRegex(ServiceError, f"HTTP {status}") as caught:
                self.client.whoami()
            for sensitive in (other.base_url, body, self.fake.token):
                self.assertNotIn(sensitive, str(caught.exception))
                self.assertNotIn(sensitive, stderr.getvalue())
            self.assertEqual(self.notices, [])
        self.assertEqual(other.paths, [])

    def test_status_errors(self) -> None:
        from ledger.errors import AuthError, UnavailableError

        for status, error in (
            (401, AuthError),
            (403, AuthError),
            (404, ServiceError),
            (429, UnavailableError),
            (503, UnavailableError),
        ):
            with self.subTest(status=status):
                self.sleeps.clear()
                start = self.client.calls
                for _ in range(4 if status in (429, 503) else 1):
                    self.fake.respond("/api/v4/user", status, self.fake.token)
                with self.assertRaises(error) as caught:
                    self.client.whoami()
                self.assertNotIn(self.fake.token, str(caught.exception))
                if status in (401, 403, 404):
                    self.assertEqual(self.client.calls - start, 1)
                    self.assertEqual(self.sleeps, [])
                if status == 404:
                    self.assertIn("접근", str(caught.exception))
                    self.assertIn("경로", str(caught.exception))
                if status in (429, 503):
                    self.assertEqual(self.client.calls - start, 4)
                    self.assertEqual(self.sleeps, [60.0] * 3 if status == 429 else [1.0, 2.0, 4.0])

    def test_retries_recover(self) -> None:
        for status, header, delay in (
            (429, "7", 7.0),
            (429, "120", 65.0),
            (429, "bad", 60.0),
            (429, "-1", 0.0),
            (502, "", 1.0),
        ):
            with self.subTest(status=status, header=header):
                self.sleeps.clear()
                self.notices.clear()
                start = self.client.calls
                self.fake.respond("/api/v4/user", status, {}, {"Retry-After": header})
                self.fake.respond("/api/v4/user", 200, {"username": "tester"})
                self.assertEqual(self.client.whoami(), "tester")
                self.assertEqual(self.sleeps, [delay])
                self.assertEqual(self.client.calls - start, 2)
                expected_notices = [f"GitLab 호출 한도에 걸려 {int(delay)}초 기다립니다"] if status == 429 else []
                self.assertEqual(self.notices, expected_notices)

    def test_bad_json_and_header(self) -> None:
        self.fake.respond("/api/v4/user", 200, b"not json")
        with self.assertRaises(ServiceError):
            self.client.whoami()
        client = GitLabClient(GitLabSettings(self.fake.base_url, self.fake.token + "\ninvalid"))
        with self.assertRaises(ServiceError) as caught:
            client.whoami()
        self.assertNotIn(self.fake.token, str(caught.exception))

    def test_loopback_ignores_proxy(self) -> None:
        from unittest.mock import patch

        self.fake.respond("/api/v4/user", 200, {"username": "tester"})
        with patch.dict("os.environ", {"http_proxy": "http://127.0.0.1:1", "no_proxy": ""}):
            client = GitLabClient(GitLabSettings(self.fake.base_url, self.fake.token), sleep=self.sleeps.append)
            self.assertEqual(client.whoami(), "tester")

    def test_connection_failure(self) -> None:
        import socket
        from ledger.errors import UnavailableError

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        client = GitLabClient(GitLabSettings(f"http://127.0.0.1:{port}", self.fake.token), sleep=self.sleeps.append)
        with self.assertRaises(UnavailableError) as caught:
            client.whoami()
        self.assertNotIn(self.fake.token, str(caught.exception))
        self.assertEqual(client.calls, 4)
        self.assertEqual(self.sleeps, [1.0, 2.0, 4.0])
