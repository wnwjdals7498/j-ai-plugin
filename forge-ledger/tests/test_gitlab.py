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

    def test_proxy_policy_by_service_and_scheme(self) -> None:
        from unittest.mock import patch
        from urllib.request import ProxyHandler
        from ledger.gitea import GiteaClient, GiteaSettings

        proxy = "http://proxy.invalid"
        with patch.dict("os.environ", {"http_proxy": proxy, "https_proxy": proxy}, clear=True):
            for scheme in ("https", "http"):
                url = scheme + "://forge.invalid"
                for client, expected in (
                    (GiteaClient(GiteaSettings(url, self.fake.token)), True),
                    (GitLabClient(GitLabSettings(url, self.fake.token)), scheme == "https"),
                ):
                    with self.subTest(scheme=scheme, service=type(client).__name__):
                        handlers = client._opener.handlers
                        self.assertEqual(
                            any(isinstance(h, ProxyHandler) and scheme in h.proxies for h in handlers), expected
                        )

    def test_project_requires_namespace_but_allows_empty_repository(self) -> None:
        path = "/api/v4/projects/group%2Frepo"
        for invalid in ({}, {"path_with_namespace": ""}, {"path_with_namespace": ["private-marker"]}):
            with self.subTest(invalid=invalid):
                self.fake.respond(path, 200, invalid)
                with self.assertRaisesRegex(ServiceError, "^GitLab 응답 형식 오류$"):
                    self.client.get_repo("group", "repo")
        self.fake.respond(path, 200, {"path_with_namespace": "group/repo"})
        self.assertEqual(self.client.get_repo("group", "repo").default_branch, "")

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


class GitLabListsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeGitLab()
        self.addCleanup(self.fake.close)
        self.client = GitLabClient(GitLabSettings(self.fake.base_url, self.fake.token), sleep=lambda _: None)

    def respond_page(
        self, kind: str, page: int, rows: object, headers: dict[str, str] | None = None, size: int = 50
    ) -> None:
        path = f"/api/v4/projects/group%2Frepo/{kind}?state=opened&scope=all&page={page}&per_page={size}"
        self.fake.respond(path, 200, rows, headers)

    def test_open_lists_use_local_page_numbers(self) -> None:
        fake = self.fake
        other = FakeGitLab()
        self.addCleanup(other.close)
        for page, start, end in ((1, 1, 51), (2, 51, 101), (3, 101, 121)):
            rows = [
                {
                    "id": i + 1000,
                    "iid": i,
                    "title": "제목",
                    "labels": ["버그"],
                    "created_at": "2026-12-03T09:00:00+09:00",
                }
                for i in range(start, end)
            ]
            self.respond_page(
                "issues", page, rows, {"X-Next-Page": str(page + 1) if page < 3 else "", "Link": other.base_url}
            )
        self.respond_page(
            "merge_requests",
            1,
            [
                {"id": 2001, "iid": 1, "title": "초안", "draft": None, "created_at": "2026-12-03T09:00:00+09:00"},
                {"id": 2002, "iid": 2, "title": "초안", "draft": True, "sha": None},
            ],
            {"X-Next-Page": "2"},
        )
        self.respond_page(
            "merge_requests", 2, [{"id": 2003, "iid": 3, "title": "다음", "draft": True}], {"X-Next-Page": ""}
        )
        issues = self.client.list_open_issues("group", "repo")
        pulls = self.client.list_open_pulls("group", "repo")
        null_draft_pull = pulls[0]
        self.assertEqual(fake.issue_pages, [1, 2, 3])
        self.assertEqual((pulls[1].number, pulls[1].title), (2, "초안"))
        self.respond_page("issues", 1, [{"iid": 1, "labels": None}], {"X-Next-Page": ""})
        null_labels_issue = self.client.list_open_issues("group", "repo")[0]
        self.assertEqual([row.number for row in issues], list(range(1, 121)))
        self.assertEqual((issues[0].labels, pulls[-1].draft), (("버그",), True))
        self.assertIs(null_draft_pull.draft, False)
        self.assertEqual(null_labels_issue.labels, ())
        self.assertEqual(other.paths, [])
        self.assertEqual(issues[0].created_at, "2026-12-03T00:00:00Z")

    def test_pagination_headers_and_bounds(self) -> None:
        query = {"state": "opened", "scope": "all"}
        path = "/projects/group%2Frepo/issues"
        self.respond_page("issues", 1, [{"iid": 1}], {"X-Next-Page": "3"}, size=2)
        self.respond_page("issues", 3, [{"iid": 3}], {"X-Next-Page": ""}, size=2)
        self.assertEqual([x["iid"] for x in self.client._pages(path, query, per_page=2)], [1, 3])
        self.respond_page("issues", 1, [{"iid": 1}, {"iid": 2}], size=2)
        self.respond_page("issues", 2, [], size=2)
        self.assertEqual(len(self.client._pages(path, query, per_page=2)), 2)
        self.respond_page("issues", 1, [{"iid": 1}, {"iid": 2}], {"X-Next-Page": "2"}, size=2)
        self.assertEqual(len(self.client._pages(path, query, limit=2)), 2)
        self.respond_page("issues", 1, [{"iid": i} for i in range(100)], size=100)
        before = len(self.fake.paths)
        self.assertEqual(len(self.client._pages(path, query, per_page=100, max_pages=1)), 100)
        self.assertEqual(len(self.fake.paths) - before, 1)
        self.respond_page("issues", 1, [{"iid": i} for i in range(100)], {"X-Next-Page": "2"}, size=100)
        before = len(self.fake.paths)
        self.assertEqual(len(self.client._pages(path, query, per_page=100, max_pages=1)), 100)
        self.assertEqual(len(self.fake.paths) - before, 1)
        for header in ("bad", "1", "0", "-1", "https://example.invalid/"):
            with self.subTest(header=header):
                self.respond_page("issues", 1, [], {"X-Next-Page": header})
                with self.assertRaises(ServiceError):
                    self.client._pages(path, query)

    def test_empty_and_invalid_responses(self) -> None:
        for kind, method in (("issues", self.client.list_open_issues), ("merge_requests", self.client.list_open_pulls)):
            with self.subTest(kind=kind):
                self.respond_page(kind, 1, [], {"X-Next-Page": ""})
                self.assertEqual(method("group", "repo"), [])
                for body in ({}, None, [None], ["bad"]):
                    self.respond_page(kind, 1, body)
                    with self.assertRaises(ServiceError):
                        method("group", "repo")
                for number in (True, "1", None):
                    self.respond_page(kind, 1, [{"iid": number}], {"X-Next-Page": ""})
                    with self.assertRaises(ServiceError):
                        method("group", "repo")
        for labels in ({}, "bug", [1], ["ok", None]):
            self.respond_page("issues", 1, [{"iid": 1, "labels": labels}])
            with self.assertRaises(ServiceError):
                self.client.list_open_issues("group", "repo")
        for draft in ("true", 1, {}):
            self.respond_page("merge_requests", 1, [{"iid": 1, "draft": draft}])
            with self.assertRaises(ServiceError):
                self.client.list_open_pulls("group", "repo")

    def test_raw_mrs_and_page_failure(self) -> None:
        rows = [{"id": 55, "iid": 2, "title": "제목", "sha": None}]
        self.respond_page("merge_requests", 1, rows, {"X-Next-Page": ""})
        self.assertEqual(self.client._open_mrs("group", "repo"), rows)
        self.respond_page("issues", 1, [{"iid": 1}], {"X-Next-Page": "2"})
        path = "/api/v4/projects/group%2Frepo/issues?state=opened&scope=all&page=2&per_page=50"
        self.fake.respond(path, 403, {})
        with self.assertRaises(ServiceError):
            self.client.list_open_issues("group", "repo")

    def test_run_window_with_current_open_heads(self) -> None:
        path = "/api/v4/projects/o%2Fn"
        rows = [
            {
                "id": 9,
                "source": "push",
                "status": "failed",
                "ref": "main",
                "sha": "abc",
                "created_at": "2026-01-01T00:00:00Z",
            },
            {
                "id": 8,
                "source": "push",
                "status": "failed",
                "ref": "main",
                "sha": "abc",
                "created_at": "2026-01-01T00:00:00Z",
            },
        ]
        self.fake.respond(path + "/pipelines?order_by=id&sort=desc&page=1&per_page=2", 200, rows)
        self.fake.respond(path + "/pipelines?scope=tags&order_by=id&sort=desc&page=1&per_page=100", 200, [rows[0]])
        self.fake.respond(path + "/pipelines/9", 200, {"tag": True})
        self.fake.respond(path + "/pipelines/8", 200, {"tag": False})
        self.fake.respond(
            path + "/merge_requests?state=opened&scope=all&page=1&per_page=50",
            200,
            [{"iid": 7, "source_branch": "main", "sha": "abc"}, {"iid": 8, "source_branch": "main", "sha": None}],
        )
        runs = self.client.list_runs("o", "n", 2)
        self.assertEqual([r.run_id for r in runs], [9, 8])
        self.assertEqual((runs[0].ref, runs[0].pull_numbers), ("refs/tags/main", ()))
        self.assertEqual(runs[1].pull_numbers, (7,))
        self.assertEqual(self.client.list_runs("o", "n", 0), [])
        self.assertEqual((self.fake.scope_requests, self.fake.detail_requests), (1, 2))
        self.assertEqual(set(self.fake.ambiguous_push_ids), {8, 9})

    def test_tag_representative_names_do_not_count_as_branch_failures(self) -> None:
        from dataclasses import asdict
        from ledger.hubview import count_ci_failures

        path = "/api/v4/projects/o%2Fn/pipelines"
        row = {
            "id": 9,
            "source": "push",
            "status": "failed",
            "ref": "main",
            "sha": "",
            "created_at": "2026-01-01T00:00:00Z",
        }
        for name in ("main", "refs/tags/main"):
            with self.subTest(name=name):
                self.fake.respond(path + "?order_by=id&sort=desc&page=1&per_page=1", 200, [row])
                self.fake.respond(
                    path + "?scope=tags&order_by=id&sort=desc&page=1&per_page=100",
                    200,
                    [{"id": 9, "ref": name}],
                )
                self.fake.respond(path + "/9", 200, {"tag": True})
                runs = self.client.list_runs("o", "n", 1)
                self.assertEqual(runs[0].ref, "refs/tags/main")
                self.assertEqual(count_ci_failures([asdict(run) for run in runs], set(), "main"), 0)

    def test_detail_start_validation_and_missing_values(self) -> None:
        path = "/api/v4/projects/o%2Fn/pipelines"
        row = {
            "id": 9,
            "source": "push",
            "status": "failed",
            "ref": "main",
            "sha": "",
            "created_at": "2026-01-01T00:00:00Z",
            "started_at": "2026-01-02T00:00:00Z",
        }
        for detail, invalid in (
            ({"tag": True, "started_at": False}, True),
            ({"tag": True, "started_at": 0}, True),
            ({"tag": True, "started_at": None}, False),
            ({"tag": True}, False),
        ):
            with self.subTest(detail=detail):
                self.fake.respond(path + "?order_by=id&sort=desc&page=1&per_page=1", 200, [row])
                self.fake.respond(path + "?scope=tags&order_by=id&sort=desc&page=1&per_page=100", 200, [row])
                self.fake.respond(path + "/9", 200, detail)
                if invalid:
                    with self.assertRaises(ServiceError):
                        self.client.list_runs("o", "n", 1)
                else:
                    self.assertEqual(self.client.list_runs("o", "n", 1)[0].started_at, "2026-01-02T00:00:00Z")

    def test_detail_requests_only_for_expected_overlapping_push_ids(self) -> None:
        path = "/api/v4/projects/o%2Fn/pipelines"
        rows = [
            {
                "id": number,
                "source": "push",
                "status": "failed",
                "ref": name,
                "sha": "",
                "created_at": "2026-01-01T00:00:00Z",
            }
            for number, name in ((9, "main"), (8, "other"), (7, "main"))
        ]
        expected_ids = {9, 7}
        self.fake.respond(path + "?order_by=id&sort=desc&page=1&per_page=3", 200, rows)
        self.fake.respond(path + "?scope=tags&order_by=id&sort=desc&page=1&per_page=100", 200, [rows[0]])
        for number in (9, 8, 7):
            self.fake.respond(path + "/" + str(number), 200, {"tag": number == 9})
        self.client.list_runs("o", "n", 3)
        self.assertEqual(set(self.fake.ambiguous_push_ids), expected_ids)
        self.assertLessEqual(self.fake.detail_requests, len(expected_ids))

    def test_run_windows_and_bounded_tag_requests(self) -> None:
        windows_50_100_101 = []
        for size in (50, 100, 101):
            fake = FakeGitLab()
            self.addCleanup(fake.close)
            client = GitLabClient(GitLabSettings(fake.base_url, fake.token), sleep=lambda _: None)
            path = "/api/v4/projects/o%2Fn/pipelines"
            rows = [
                {
                    "id": n,
                    "source": "push",
                    "status": "failed",
                    "ref": "main",
                    "sha": "",
                    "created_at": "2026-01-01T00:00:00Z",
                }
                for n in range(size, 0, -1)
            ]
            for page in range(1, (size + 49) // 50 + 1):
                fake.respond(
                    path + f"?order_by=id&sort=desc&page={page}&per_page=50",
                    200,
                    rows[(page - 1) * 50 : page * 50],
                    {"X-Next-Page": str(page + 1)},
                )
            fake.respond(path + "?scope=tags&order_by=id&sort=desc&page=1&per_page=100", 200, [])
            runs = client.list_runs("o", "n", size)
            self.assertEqual((len(runs), runs[-1].run_id), (size, 1))
            self.assertEqual((fake.scope_requests, fake.detail_requests), (1, 0))
            windows_50_100_101.append(fake)
        self.assertEqual([(f.pipeline_pages, f.scope_requests) for f in windows_50_100_101], [(1, 1), (2, 1), (3, 1)])

    def test_manual_and_scheduled_tags_do_not_count_for_open_mr(self) -> None:
        from dataclasses import asdict
        from ledger.hubview import count_ci_failures

        path = "/api/v4/projects/o%2Fn"
        for source in ("web", "schedule"):
            for tag in (True, False):
                with self.subTest(source=source, tag=tag):
                    row = {
                        "id": 9,
                        "source": source,
                        "status": "failed",
                        "ref": "topic",
                        "sha": "abc",
                        "created_at": "2026-01-01T00:00:00Z",
                    }
                    self.fake.respond(path + "/pipelines?order_by=id&sort=desc&page=1&per_page=50", 200, [row])
                    self.fake.respond(
                        path + "/pipelines?scope=tags&order_by=id&sort=desc&page=1&per_page=100", 200, [row]
                    )
                    self.fake.respond(path + "/pipelines/9", 200, {"tag": tag})
                    self.fake.respond(
                        path + "/merge_requests?state=opened&scope=all&page=1&per_page=50",
                        200,
                        [{"iid": 11, "source_branch": "topic", "sha": "abc"}],
                    )
                    [run] = self.client.list_runs("o", "n")
                    self.assertEqual(count_ci_failures([asdict(run)], {11}, "main"), 0 if tag else 1)
                    self.assertEqual(run.pull_numbers, () if tag else (11,))

    def test_default_window_checks_only_candidate_older_than_full_tag_page(self) -> None:
        from dataclasses import asdict
        from ledger.hubview import count_ci_failures

        path = "/api/v4/projects/o%2Fn/pipelines"
        rows = [
            {"id": n, "source": "push", "status": "failed", "ref": ref, "sha": "", "created_at": "2026-01-01T00:00:00Z"}
            for n, ref in ((200, "topic"), (1, "main"))
        ]
        self.fake.respond(path + "?order_by=id&sort=desc&page=1&per_page=50", 200, rows)
        tags = [{"id": n, "ref": "other"} for n in range(199, 99, -1)]
        self.fake.respond(path + "?scope=tags&order_by=id&sort=desc&page=1&per_page=100", 200, tags)
        self.fake.respond(path + "/1", 200, {"tag": True})
        runs = self.client.list_runs("o", "n")
        self.assertEqual(count_ci_failures([asdict(run) for run in runs], set(), "main"), 0)
        self.assertEqual(self.fake.ambiguous_push_ids, [1])

    def test_large_window_old_candidate_requires_detail(self) -> None:
        path = "/api/v4/projects/o%2Fn/pipelines"
        rows = [
            {
                "id": n,
                "source": "push",
                "status": "failed",
                "ref": "branch",
                "sha": "",
                "created_at": "2026-01-01T00:00:00Z",
            }
            for n in range(101, 0, -1)
        ]
        for page in (1, 2, 3):
            self.fake.respond(
                path + f"?order_by=id&sort=desc&page={page}&per_page=50",
                200,
                rows[(page - 1) * 50 : page * 50],
                {"X-Next-Page": str(page + 1)},
            )
        tags = [{"id": n, "ref": "other"} for n in range(101, 1, -1)]
        self.fake.respond(path + "?scope=tags&order_by=id&sort=desc&page=1&per_page=100", 200, tags)
        self.fake.respond(path + "/1", 200, {"tag": True, "started_at": "2026-02-01T00:00:00Z"})
        runs = self.client.list_runs("o", "n", 101)
        self.assertEqual((runs[-1].ref, runs[-1].started_at), ("refs/tags/branch", "2026-02-01T00:00:00Z"))
        self.assertEqual((self.fake.scope_requests, self.fake.detail_requests), (1, 1))

    def test_explicit_refs_need_no_auxiliary_requests(self) -> None:
        path = "/api/v4/projects/o%2Fn/pipelines?order_by=id&sort=desc&page=1&per_page=2"
        self.fake.respond(
            path,
            200,
            [
                {
                    "id": 2,
                    "source": "push",
                    "status": "failed",
                    "ref": "main",
                    "tag": True,
                    "sha": "a",
                    "created_at": "2026-01-01T00:00:00Z",
                },
                {
                    "id": 1,
                    "source": "push",
                    "status": "failed",
                    "ref": "refs/merge-requests/7/head",
                    "sha": "a",
                    "created_at": "2026-01-01T00:00:00Z",
                },
            ],
        )
        self.assertEqual(len(self.client.list_runs("o", "n", 2)), 2)
        self.assertEqual((self.fake.scope_requests, self.fake.detail_requests, self.fake.mr_requests), (0, 0, 0))

    def test_current_heads_are_read_again_for_each_project(self) -> None:
        for owner, sha in (("o", "a"), ("o", "b"), ("o", ""), ("other", "a")):
            path = "/api/v4/projects/" + owner + "%2Fn"
            self.fake.respond(
                path + "/pipelines?order_by=id&sort=desc&page=1&per_page=1",
                200,
                [
                    {
                        "id": 1,
                        "source": "push",
                        "status": "failed",
                        "ref": "branch",
                        "sha": "a",
                        "created_at": "2026-01-01T00:00:00Z",
                    }
                ],
            )
            self.fake.respond(path + "/pipelines?scope=tags&order_by=id&sort=desc&page=1&per_page=100", 200, [])
            self.fake.respond(
                path + "/merge_requests?state=opened&scope=all&page=1&per_page=50",
                200,
                [{"iid": 7, "source_branch": "branch", "sha": sha}] if sha else [],
            )
            pulls = self.client.list_runs(owner, "n", 1)[0].pull_numbers
            self.assertEqual(pulls, (7,) if sha == "a" else ())
        self.assertEqual((self.fake.scope_requests, self.fake.detail_requests, self.fake.mr_requests), (4, 0, 4))

    def test_auxiliary_failures_propagate(self) -> None:
        path = "/api/v4/projects/o%2Fn"
        row = {
            "id": 1,
            "source": "push",
            "status": "failed",
            "ref": "main",
            "sha": "a",
            "created_at": "2026-01-01T00:00:00Z",
        }
        for failure in ("tags", "detail", "mr"):
            self.fake.respond(path + "/pipelines?order_by=id&sort=desc&page=1&per_page=1", 200, [row])
            tags = path + "/pipelines?scope=tags&order_by=id&sort=desc&page=1&per_page=100"
            self.fake.respond(tags, 403 if failure == "tags" else 200, [row] if failure == "detail" else [])
            if failure == "detail":
                self.fake.respond(path + "/pipelines/1", 403, {})
            if failure == "mr":
                self.fake.respond(path + "/merge_requests?state=opened&scope=all&page=1&per_page=50", 403, {})
            with self.subTest(failure=failure), self.assertRaises(ServiceError):
                self.client.list_runs("o", "n", 1)

    def test_unknown_completed_does_not_hide_earlier_failure(self) -> None:
        from dataclasses import asdict
        from ledger.hubview import count_ci_failures

        path = "/api/v4/projects/o%2Fn/pipelines"
        rows = [
            {
                "id": n,
                "source": "push",
                "status": status,
                "ref": "main",
                "sha": "",
                "created_at": "2026-01-01T00:00:00Z",
            }
            for n, status in ((2, "completed"), (1, "failed"))
        ]
        self.fake.respond(path + "?order_by=id&sort=desc&page=1&per_page=2", 200, rows)
        self.fake.respond(path + "?scope=tags&order_by=id&sort=desc&page=1&per_page=100", 200, [])
        runs = self.client.list_runs("o", "n", 2)
        self.assertEqual(count_ci_failures([asdict(row) for row in runs], set(), "main"), 1)
