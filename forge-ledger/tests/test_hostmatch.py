from __future__ import annotations

import unittest

from ledger import hostmatch


class HostMatchTest(unittest.TestCase):
    def test_safe_hosts_follow_one_rule(self) -> None:
        for host in ("localhost", "LOCALHOST.", "127.0.0.1", "::1", "sub.localhost", "api.github.com", "gitlab.com."):
            with self.subTest(host=host):
                self.assertTrue(hostmatch.is_safe_host(host))
        for host in ("wiki.team-docs.invalid", "doc", "localhost.example.invalid", "notlocalhost"):
            with self.subTest(host=host):
                self.assertFalse(hostmatch.is_safe_host(host))

    def test_contains_host_uses_boundaries_and_ignores_case(self) -> None:
        self.assertTrue(hostmatch.contains_host("see HTTPS://Wiki.Team-Docs.Invalid:8443/x", "wiki.team-docs.invalid"))
        self.assertTrue(hostmatch.contains_host("a wiki.co b", "wiki.co"))
        self.assertFalse(hostmatch.contains_host("see https://wiki.com/page", "wiki.co"))
        self.assertFalse(hostmatch.contains_host("https://wikipedia.org/page", "wiki"))
        self.assertFalse(hostmatch.contains_host("documentId", "doc"))
        self.assertFalse(hostmatch.contains_host("anything", ""))

    def test_contains_host_sees_percent_encoded_hosts(self) -> None:
        for text in (
            "https://wiki%2Eteam-docs%2Einvalid/doc/x",
            "https://%77iki.team-docs.invalid/doc/x",
            "https%3A%2F%2Fwiki.team-docs.invalid%2Fdoc",
        ):
            with self.subTest(text=text):
                self.assertTrue(hostmatch.contains_host(text, "wiki.team-docs.invalid"))

    def test_extract_hosts(self) -> None:
        self.assertEqual(
            hostmatch.extract_hosts(["https://u:p" + "@Wiki.Team-Docs.Invalid:8443/x"]),
            ("wiki.team-docs.invalid", "wiki.team-docs.invalid:8443"),
        )
        self.assertEqual(hostmatch.extract_hosts(["wiki.team-docs.invalid/a//b"]), ("wiki.team-docs.invalid",))
        self.assertEqual(hostmatch.extract_hosts(["//wiki.team-docs.invalid"]), ("wiki.team-docs.invalid",))
        for url in (
            "",
            "  ",
            "http://localhost.:3000",
            "http://sub.localhost:3000",
            "http://[::1]:3000",
            "http://[bad",
        ):
            with self.subTest(url=url):
                self.assertEqual(hostmatch.extract_hosts([url]), ())
        self.assertEqual(
            hostmatch.extract_hosts(["https://a.invalid", "https://A.invalid", "https://b.invalid"]),
            ("a.invalid", "b.invalid"),
        )


if __name__ == "__main__":
    unittest.main()
