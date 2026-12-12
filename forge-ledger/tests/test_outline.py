from __future__ import annotations

import io
import tempfile
import unittest
import urllib.error
from types import SimpleNamespace
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any, Optional
from unittest.mock import patch

from ledger.cli import main
from ledger.config import load_config_text, load_settings_config_text, render_config
from ledger.errors import (
    FlowError,
    OutlineAuthError,
    OutlineConflict,
    OutlineError,
    OutlineUnavailable,
    SecretFound,
    redact_connection_error,
)
from ledger.miniyaml import MiniYamlError
from ledger.factory import make_outline
from ledger.outline import OutlineClient, _allowed_entry, normalize_text, text_sha256
from ledger.outline_documents import TOP_KINDS, TOP_TITLES, OutlineDocuments, marker
from ledger.profiles import Connection, load_profiles
from ledger.settings import resolve_settings
from ledger.secrets import find_secrets
from tests.platform_support import home_env
from tests.outline_fakes import (
    COLLECTION_ID,
    COLLECTION_NAME,
    TOKEN,
    FakeOpener,
    FakeOutline,
    FakeOutlineServer,
    FakeTracker,
)

_PUBLIC_HTTP = "http://203.0.113.9:18093"  # 문서용 대역(RFC 5737). 실제 서버가 아니다.


def _client(fake: FakeOutline, **kwargs: Any) -> OutlineClient:
    sleeps: list[float] = kwargs.pop("sleeps", [])
    return OutlineClient(
        kwargs.pop("url", "https://outline.example.com"),
        TOKEN,
        opener=FakeOpener(fake),
        sleep=sleeps.append,
        notify=lambda message: None,
        **kwargs,
    )


def _documents(fake: FakeOutline, sleeps: Optional[list[float]] = None) -> OutlineDocuments:
    waits = sleeps if sleeps is not None else []
    return OutlineDocuments(_client(fake, sleeps=waits), COLLECTION_NAME, sleep=waits.append)


class PlaintextGuardTest(unittest.TestCase):
    def test_rejects_unlisted_public_http_before_any_request(self) -> None:
        fake = FakeOutline()
        opener = FakeOpener(fake)
        for url in (_PUBLIC_HTTP, "http://wiki.example.com", "http://[2001:db8::1]:3000"):
            with self.assertRaises(OutlineError) as ctx:
                OutlineClient(url, TOKEN, opener=opener)
            self.assertNotIn("203.0.113", str(ctx.exception))
            self.assertNotIn("wiki.example", str(ctx.exception))
        self.assertEqual(opener.opened, 0)
        self.assertEqual(fake.requests, [])

    def test_allows_listed_host_https_and_loopback(self) -> None:
        fake = FakeOutline()
        OutlineClient(_PUBLIC_HTTP, TOKEN, allow_plaintext_hosts=["203.0.113.9"], opener=FakeOpener(fake))
        OutlineClient(_PUBLIC_HTTP, TOKEN, allow_plaintext_hosts=["203.0.113.9:18093"], opener=FakeOpener(fake))
        OutlineClient("https://wiki.example.com", TOKEN, opener=FakeOpener(fake))
        OutlineClient("http://127.0.0.1:3000", TOKEN, opener=FakeOpener(fake))
        with self.assertRaises(OutlineError):
            OutlineClient(_PUBLIC_HTTP, TOKEN, allow_plaintext_hosts=["203.0.113.10"], opener=FakeOpener(fake))

    def test_rejects_malformed_address_and_empty_token(self) -> None:
        for url in ("ftp://example.com", "https://", "https://user:pw@example.com", "not a url"):
            with self.assertRaises(OutlineError):
                OutlineClient(url, TOKEN, opener=FakeOpener(FakeOutline()))
        with self.assertRaises(OutlineError):
            OutlineClient("https://example.com", " ", opener=FakeOpener(FakeOutline()))

    def test_redirects_are_never_followed(self) -> None:
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                target = FakeOutline()
                target_server = FakeOutlineServer(target)
                self.addCleanup(target_server.close)
                source = FakeOutline(redirect=status, redirect_to=target_server.base_url + "/api/auth.info")
                source_server = FakeOutlineServer(source)
                self.addCleanup(source_server.close)
                client = OutlineClient(source_server.base_url, TOKEN, sleep=lambda s: None)
                with self.assertRaises(OutlineError) as ctx:
                    client.auth_info()
                self.assertNotIsInstance(ctx.exception, OutlineUnavailable)
                self.assertIn(f"HTTP {status}", str(ctx.exception))
                self.assertEqual(len(source.requests), 1)
                self.assertEqual(target.requests, [])  # 대상 서버에는 요청이 한 번도 가지 않았다

    def test_address_shape_is_validated(self) -> None:
        bad = (
            "http://@127.0.0.1:3000",
            "http://:@127.0.0.1:3000",
            "https://@wiki.example.com",
            "http://127.0.0.1:3000?a=b",
            "http://127.0.0.1:3000#x",
            "http://127.0.0.1:abc",
            "http://127.0.0.1:99999",
            "http://127.0.0.1:0",
            "http://127.0.0.1@203.0.113.9",
            "http://127.0.0.1 .example.com",
        )
        for url in bad:
            with self.subTest(url=url), self.assertRaises(OutlineError):
                OutlineClient(url, TOKEN, allow_plaintext_hosts=["203.0.113.9"], opener=FakeOpener(FakeOutline()))

    def test_ipv6_and_case_normalization_in_allow_list(self) -> None:
        opener = FakeOpener(FakeOutline())
        for entry in ("[2001:db8::1]", "2001:db8::1", "[2001:0db8::1]:3000", "[2001:db8::1]:3000"):
            OutlineClient("http://[2001:db8::1]:3000", TOKEN, allow_plaintext_hosts=[entry], opener=opener)
        OutlineClient("http://[2001:0DB8::1]:3000", TOKEN, allow_plaintext_hosts=["[2001:db8::1]"], opener=opener)
        OutlineClient("http://WIKI.Example.COM:3000", TOKEN, allow_plaintext_hosts=["wiki.example.com"], opener=opener)
        OutlineClient("http://[0:0:0:0:0:0:0:1]:3000", TOKEN, opener=opener)  # 루프백은 표기와 상관없이 허용
        for entry in ("[2001:db8::2]", "[2001:db8::1]:3001", "wiki.example.com"):
            with self.subTest(entry=entry), self.assertRaises(OutlineError):
                OutlineClient("http://[2001:db8::1]:3000", TOKEN, allow_plaintext_hosts=[entry], opener=opener)

    def test_malformed_allow_list_entries_allow_nothing(self) -> None:
        opener = FakeOpener(FakeOutline())
        bad = (
            "203.0.113.9:",
            "203.0.113.9:\u00b2",  # 윗첨자 2는 isdigit()이 참이지만 포트가 아니다
            "203.0.113.9:\u0663\u0660",  # 아랍 인도 숫자
            "203.0.113.9:0",
            "203.0.113.9:99999",
            "[2001:db8::1]:",
            "[2001:db8::1",
            "[2001:db8::1]3000",
            "[2001:db8::1]:" + ":3000",  # 콜론 두 개(스캐너가 IPv6로 읽지 않게 이어 붙임)
            "[2001:db8::1]:30x0",
            "[]",
            ":3000",
        )
        for entry in bad:
            with self.subTest(entry=entry):
                self.assertIsNone(_allowed_entry(entry))
                for url in ("http://203.0.113.9:3000", "http://203.0.113.9", "http://[2001:db8::1]:3000"):
                    with self.assertRaises(OutlineError):
                        OutlineClient(url, TOKEN, allow_plaintext_hosts=[entry], opener=opener)
        self.assertEqual(_allowed_entry("203.0.113.9:80"), ("203.0.113.9", 80))
        self.assertEqual(_allowed_entry("[2001:0db8::1]:3000"), ("2001:db8::1", 3000))
        self.assertEqual(_allowed_entry(" 2001:db8::1 "), ("2001:db8::1", None))

    def test_token_with_control_or_non_ascii_characters_is_refused_without_echo(self) -> None:
        for token in (TOKEN + "\nX-Inject: 1", TOKEN + "한글", TOKEN + " x", TOKEN + "\x7f"):
            with self.subTest(token=repr(token)), self.assertRaises(OutlineError) as ctx:
                OutlineClient("https://wiki.example.com", token, opener=FakeOpener(FakeOutline()))
            self.assertNotIn("ol_api_", str(ctx.exception))

    def test_value_error_from_the_transport_hides_the_token(self) -> None:
        class Broken:
            def open(self, req: Any, timeout: float = 0.0) -> Any:
                raise ValueError(f"Invalid header value {TOKEN!r}")

        client = OutlineClient("https://wiki.example.com", TOKEN, opener=Broken())
        with self.assertRaises(OutlineError) as ctx:
            client.auth_info()
        self.assertNotIn(TOKEN, str(ctx.exception))
        self.assertNotIn("ol_api_", str(ctx.exception))


class ClientTest(unittest.TestCase):
    def test_bearer_header_and_post_json(self) -> None:
        fake = FakeOutline()
        _client(fake).auth_info()
        self.assertEqual(fake.requests[0].headers["Authorization"], f"Bearer {TOKEN}")
        self.assertEqual(fake.requests[0].method, "auth.info")

    def test_409_is_conflict_and_401_is_auth(self) -> None:
        fake = FakeOutline()
        doc = fake.add_doc("제목", "본문")
        with self.assertRaises(OutlineConflict):
            _client(fake).update_document(doc["id"], "새 본문", doc["revision"] - 1)
        self.assertEqual(doc["text"], "본문")
        wrong = FakeOutline(token="ol_api_" + "B" * 38)
        with self.assertRaises(OutlineAuthError):
            _client(wrong).auth_info()

    def test_error_messages_hide_address_and_token(self) -> None:
        fake = FakeOutline(token="ol_api_" + "B" * 38)
        with self.assertRaises(OutlineAuthError) as ctx:
            _client(fake, url="https://secret-wiki.example.org").auth_info()
        self.assertNotIn("secret-wiki", str(ctx.exception))
        self.assertNotIn(TOKEN, str(ctx.exception))

    def test_rate_limit_waits_and_retries_even_for_writes(self) -> None:
        fake = FakeOutline()
        fake.queue = [(429, {"Retry-After": "7"})]
        sleeps: list[float] = []
        doc = _client(fake, sleeps=sleeps).create_document(COLLECTION_ID, "제목", "본문")
        self.assertIn(7.0, sleeps)
        self.assertEqual(len(fake.docs), 1)
        self.assertEqual(doc.title, "제목")

    def test_reads_retry_5xx_but_writes_do_not(self) -> None:
        fake = FakeOutline()
        fake.queue = [(503, {}), (500, {})]
        sleeps: list[float] = []
        _client(fake, sleeps=sleeps).auth_info()
        self.assertEqual(sleeps, [1.0, 2.0])
        fake2 = FakeOutline()
        fake2.queue = [(503, {})]
        with self.assertRaises(OutlineUnavailable):
            _client(fake2).create_document(COLLECTION_ID, "제목", "본문")
        self.assertEqual(len(fake2.calls("documents.create")), 1)
        self.assertEqual(fake2.docs, {})

    def test_write_connection_errors_are_not_retried(self) -> None:
        class Down:
            def __init__(self, error: Exception) -> None:
                self.error, self.opened = error, 0

            def open(self, req: Any, timeout: float = 0.0) -> Any:
                self.opened += 1
                raise self.error

        for error in (urllib.error.URLError("refused"), TimeoutError("slow")):
            with self.subTest(error=type(error).__name__):
                sleeps: list[float] = []
                down = Down(error)
                client = OutlineClient("https://wiki.example.com", TOKEN, opener=down, sleep=sleeps.append)
                with self.assertRaises(OutlineUnavailable):
                    client.create_document(COLLECTION_ID, "제목", "본문")
                self.assertEqual((down.opened, sleeps), (1, []))
                with self.assertRaises(OutlineUnavailable):
                    client.create_comment("id", "본문")
                self.assertEqual((down.opened, sleeps), (2, []))
                with self.assertRaises(OutlineUnavailable):  # 읽기는 재시도한다
                    client.auth_info()
                self.assertEqual((down.opened, sleeps), (6, [1.0, 2.0, 4.0]))

    def test_comment_creation_uses_the_create_limiter(self) -> None:
        class Counting:
            acquired = 0

            def acquire(self) -> None:
                self.acquired += 1

        fake = FakeOutline()
        doc = fake.add_doc("문서", "본문")
        client = _client(fake)
        counter = Counting()
        client._create_limiter = counter
        client.create_comment(doc["id"], "텍스트")
        client.auth_info()
        self.assertEqual(counter.acquired, 1)

    def test_collection_without_id_is_an_error(self) -> None:
        fake = FakeOutline(collections_override=[{"name": COLLECTION_NAME}])
        with self.assertRaises(OutlineError):
            _client(fake).find_collection(COLLECTION_NAME)

    def test_lists_every_page(self) -> None:
        fake = FakeOutline()
        for n in range(230):
            fake.add_doc(f"문서 {n}", "x")
        self.assertEqual(len(_client(fake).list_documents(COLLECTION_ID)), 230)
        self.assertEqual(len(fake.calls("documents.list")), 3)

    def test_create_publishes_and_keeps_server_revision(self) -> None:
        fake = FakeOutline(first_revision=2)
        doc = _client(fake).create_document(COLLECTION_ID, "제목", "본문")
        self.assertIs(fake.calls("documents.create")[0].body["publish"], True)
        self.assertEqual(doc.revision, 2)  # 시작 값을 1로 가정하지 않는다
        fake3 = FakeOutline(first_revision=7)
        self.assertEqual(_client(fake3).create_document(COLLECTION_ID, "제목", "본문").revision, 7)

    def test_sha_ignores_line_endings_and_trailing_newlines(self) -> None:
        self.assertEqual(text_sha256("가\r\n나\n\n"), text_sha256("가\n나"))
        self.assertNotEqual(text_sha256("가\n나"), text_sha256("가\n다"))
        self.assertEqual(normalize_text("a\r\nb"), "a\nb")


class StructureTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeOutline()
        self.docs = _documents(self.fake)

    def test_init_twice_keeps_five_top_documents(self) -> None:
        first = self.docs.init()
        self.assertEqual([row.kind for row in first], list(TOP_KINDS))
        self.assertTrue(all(row.created for row in first))
        second = self.docs.init()
        self.assertFalse(any(row.created for row in second))
        self.assertEqual(len(self.fake.docs), 5)
        self.assertEqual(len(self.fake.calls("documents.create")), 5)
        self.assertEqual([row.doc.title for row in second], [TOP_TITLES[k] for k in TOP_KINDS])
        for doc in self.fake.docs.values():
            self.assertTrue(doc["text"].rstrip().endswith("-->"))

    def test_renamed_top_document_is_found_by_marker(self) -> None:
        self.docs.init()
        design = next(d for d in self.fake.docs.values() if marker("design") in d["text"])
        design["title"] = "완전히 다른 제목"
        rows = self.docs.init()
        self.assertEqual(len(self.fake.docs), 5)
        self.assertFalse(any(row.created for row in rows))
        child = self.docs.new("구조 지도", "design", "structure")
        self.assertEqual(self.fake.docs[child.id]["parentDocumentId"], design["id"])

    def test_duplicate_marker_is_an_error(self) -> None:
        self.docs.init()
        self.fake.add_doc("복제", f"설명\n\n{marker('ops')}")
        with self.assertRaises(OutlineError):
            self.docs.init()
        with self.assertRaises(OutlineError):
            self.docs.new("운영 문서", "ops")

    def test_new_needs_a_valid_under(self) -> None:
        self.docs.init()
        for bad in ("", "wiki", "기획"):
            with self.assertRaises(FlowError):
                self.docs.new("문서", bad)
        self.assertEqual(len(self.fake.docs), 5)

    def test_new_requires_init_first(self) -> None:
        with self.assertRaises(FlowError):
            self.docs.new("문서", "plan")
        self.assertEqual(self.fake.docs, {})

    def test_new_creates_under_parent_with_template(self) -> None:
        self.docs.init()
        plan = next(d for d in self.fake.docs.values() if marker("plan") in d["text"])
        doc = self.docs.new("제품 요구", "plan", "prd")
        raw = self.fake.docs[doc.id]
        self.assertEqual(raw["parentDocumentId"], plan["id"])
        self.assertIn("## PRD 9 제외 범위", raw["text"])
        self.assertEqual(doc.revision, 2)
        decision = self.docs.new("저장소는 SQLite", "knowledge", "decision")
        for heading in ("## 배경", "## 선택지", "## 결정", "## 영향"):
            self.assertIn(heading, self.fake.docs[decision.id]["text"])

    def test_kind_is_only_a_template(self) -> None:
        self.docs.init()
        with self.assertRaises(FlowError):
            self.docs.new("결정", "knowledge", "nope")
        doc = self.docs.new("설계 쪽 결정", "design", "decision")  # 권장 위치와 달라도 틀로 쓸 수 있다
        self.assertIn("## 결정", self.fake.docs[doc.id]["text"])

    def test_new_rejects_secrets_and_top_marker_in_body(self) -> None:
        self.docs.init()
        before = len(self.fake.docs)
        with self.assertRaises(SecretFound):
            self.docs.new("문서", "ops", body="접속 http://" + ".".join(("10", "0", "0", "5")))
        with self.assertRaises(FlowError):
            self.docs.new("문서", "ops", body=f"x\n\n{marker('plan')}")
        self.assertEqual(len(self.fake.docs), before)


class PutTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeOutline()
        self.docs = _documents(self.fake)
        self.raw = self.fake.add_doc("문서", "첫 본문\n\n둘째 문단")
        self.sha = text_sha256(self.raw["text"])

    def test_put_saves_and_returns_new_version(self) -> None:
        result = self.docs.put(self.raw["urlId"], "바뀐 본문\n\n둘째 문단", self.raw["revision"], self.sha[:12])
        self.assertEqual(self.raw["text"], "바뀐 본문\n\n둘째 문단")
        self.assertEqual(result.doc.revision, self.raw["revision"])
        self.assertEqual(self.fake.calls("documents.update")[0].body["lastRevision"], 2)
        self.assertEqual(result.warnings, ())

    def test_expect_sha_mismatch_is_rejected_without_writing(self) -> None:
        with self.assertRaises(OutlineConflict):
            self.docs.put(self.raw["urlId"], "덮어쓰기", self.raw["revision"], "0" * 64)
        self.assertEqual(self.fake.calls("documents.update"), [])
        self.assertEqual(self.raw["text"], "첫 본문\n\n둘째 문단")

    def test_expect_sha_must_look_like_a_hash(self) -> None:
        for bad in ("", "abc", "zz" * 8):
            with self.assertRaises(FlowError):
                self.docs.put(self.raw["urlId"], "x", self.raw["revision"], bad)

    def test_stale_revision_is_a_conflict(self) -> None:
        with self.assertRaises(OutlineConflict):
            self.docs.put(self.raw["urlId"], "덮어쓰기", self.raw["revision"] - 1, self.sha)
        self.assertEqual(self.raw["text"], "첫 본문\n\n둘째 문단")

    def test_overwrite_after_save_is_a_conflict_exit_3(self) -> None:
        def clobber(doc: dict[str, Any]) -> None:
            doc["text"] = "다른 편집기의 내용"
            doc["revision"] += 1

        self.fake.on_reread = clobber
        with self.assertRaises(OutlineConflict) as ctx:
            self.docs.put(self.raw["urlId"], "내 본문", self.raw["revision"], self.sha)
        self.assertIn("저장 직후", str(ctx.exception))

    def test_overwrite_with_same_revision_is_a_conflict(self) -> None:
        def clobber(doc: dict[str, Any]) -> None:
            doc["text"] = "리비전은 그대로인 다른 내용"

        self.fake.on_reread = clobber
        with self.assertRaises(OutlineConflict):
            self.docs.put(self.raw["urlId"], "첫 본문\n\n셋째 문단", self.raw["revision"], self.sha)

    def test_whitespace_only_overwrite_is_a_conflict(self) -> None:
        code = "if a:\n    run()\n"
        self.fake.docs[self.raw["id"]]["text"] = code
        sha = text_sha256(code)

        def flatten(doc: dict[str, Any]) -> None:
            doc["text"] = "if a:\nrun()\n"  # 들여쓰기만 깨뜨림
            doc["revision"] += 1

        self.fake.on_reread = flatten
        with self.assertRaises(OutlineConflict):
            self.docs.put(self.raw["urlId"], code, self.raw["revision"], sha)

    def test_reformat_plus_title_bump_is_not_a_conflict(self) -> None:
        def reformat(doc: dict[str, Any]) -> None:
            doc["text"] = doc["text"].replace("* ", "- ")

        def bump(doc: dict[str, Any]) -> None:
            doc["revision"] += 1  # 본문은 saved와 같고 제목 변경 등으로 revision만 오름

        self.fake.on_update = reformat
        self.fake.on_reread = bump
        result = self.docs.put(self.raw["urlId"], "* 첫 본문\n* 둘째 문단", self.raw["revision"], self.sha)
        self.assertEqual(len(result.warnings), 1)
        self.assertIn("서식", result.warnings[0])

    def test_general_document_cannot_gain_a_top_marker(self) -> None:
        for kind in TOP_KINDS:
            with self.subTest(kind=kind), self.assertRaises(FlowError):
                self.docs.put(self.raw["urlId"], f"내용\n\n{marker(kind)}", self.raw["revision"], self.sha)
        self.assertEqual(self.fake.calls("documents.update"), [])

    def test_server_reformatting_is_a_warning_not_an_error(self) -> None:
        def reformat(doc: dict[str, Any]) -> None:
            doc["text"] = doc["text"].replace("* ", "- ")  # 서버가 목록 기호를 다시 쓰는 정도의 정리

        self.fake.on_update = reformat
        result = self.docs.put(self.raw["urlId"], "* 첫 본문\n* 둘째 문단", self.raw["revision"], self.sha)
        self.assertEqual(len(result.warnings), 1)
        self.assertIn("서식", result.warnings[0])
        self.assertEqual(result.doc.sha256, text_sha256(self.raw["text"]))

    def test_title_only_bump_after_save_is_fine(self) -> None:
        def bump(doc: dict[str, Any]) -> None:
            doc["revision"] += 1  # 본문은 그대로, 제목 변경 등으로 revision만 오름

        self.fake.on_reread = bump
        result = self.docs.put(self.raw["urlId"], "첫 본문\n\n셋째 문단", self.raw["revision"], self.sha)
        self.assertEqual(result.warnings, ())

    def test_big_shrink_warns(self) -> None:
        self.fake.docs[self.raw["id"]]["text"] = "가" * 100
        sha = text_sha256("가" * 100)
        result = self.docs.put(self.raw["urlId"], "가" * 50, self.raw["revision"], sha)
        self.assertEqual(len(result.warnings), 1)

    def test_exact_twenty_percent_shrink_warns(self) -> None:
        self.fake.docs[self.raw["id"]]["text"] = "가" * 100
        result = self.docs.put(self.raw["urlId"], "가" * 80, self.raw["revision"], text_sha256("가" * 100))
        self.assertEqual(len(result.warnings), 1)
        self.fake.docs[self.raw["id"]]["text"] = "가" * 100
        sha = text_sha256("가" * 100)
        revision = self.fake.docs[self.raw["id"]]["revision"]
        self.assertEqual(self.docs.put(self.raw["urlId"], "가" * 81, revision, sha).warnings, ())

    def test_secret_body_is_rejected_before_network(self) -> None:
        with self.assertRaises(SecretFound):
            self.docs.put(self.raw["urlId"], "키 " + TOKEN, self.raw["revision"], self.sha)
        self.assertEqual(self.fake.requests, [])

    def test_top_document_marker_cannot_be_removed(self) -> None:
        self.docs.init()
        top = next(d for d in self.fake.docs.values() if marker("ops") in d["text"])
        sha = text_sha256(top["text"])
        with self.assertRaises(FlowError):
            self.docs.put(top["urlId"], "표지 없는 본문", top["revision"], sha)
        self.assertIn(marker("ops"), top["text"])


class StampFreezeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeOutline()
        self.waits: list[float] = []
        self.docs = _documents(self.fake, self.waits)
        self.raw = self.fake.add_doc("문서", "본문")
        self.sha = text_sha256("본문")

    def test_stamp_comment_leaves_revision_text_and_time_unchanged(self) -> None:
        before = dict(self.raw)
        doc, written = self.docs.stamp(self.raw["urlId"], "ABCDEF1234567890", "FL-12")
        self.assertTrue(written)
        body = self.fake.calls("comments.create")[0].body
        self.assertEqual(set(body), {"documentId", "text"})  # 위치 필드(anchorText·anchorNodeId) 없음
        self.assertEqual(body["text"], f"[반영] abcdef1 FL-12 ({self.raw['urlId']}@{self.raw['revision']})")
        for key in ("revision", "text", "updatedAt"):
            self.assertEqual(self.raw[key], before[key])
        self.assertEqual(doc.revision, before["revision"])
        self.assertEqual(self.docs.get(self.raw["urlId"]).revision, before["revision"])

    def test_stamp_is_idempotent_even_after_the_document_changes(self) -> None:
        self.docs.stamp(self.raw["urlId"], "abcdef1234567", "FL-12")
        _, again = self.docs.stamp(self.raw["urlId"], "abcdef1234567", "FL-12")
        self.assertFalse(again)
        self.docs.put(self.raw["urlId"], "고친 본문", self.raw["revision"], self.sha)
        _, after_edit = self.docs.stamp(self.raw["urlId"], "abcdef1", "FL-12")
        self.assertFalse(after_edit)
        _, other = self.docs.stamp(self.raw["urlId"], "1234567", "FL-12")
        self.assertTrue(other)
        self.assertEqual(len(self.fake.calls("comments.create")), 2)

    def test_stamp_validates_inputs(self) -> None:
        for commit, code in (("xyz", "FL-1"), ("abc12", "FL-1"), ("abcdef1", "not a code"), ("abcdef1", "")):
            with self.assertRaises(FlowError):
                self.docs.stamp(self.raw["urlId"], commit, code)
        self.assertEqual(self.fake.calls("comments.create"), [])

    def test_freeze_records_once(self) -> None:
        tracker = FakeTracker()
        doc, written = self.docs.freeze(tracker, self.raw["urlId"], "FL-12", self.sha, verify_delay=0)  # type: ignore[arg-type]
        self.assertTrue(written)
        line = f"[문서] {self.raw['urlId']}@{self.raw['revision']} id={self.raw['id']} sha256={self.sha[:12]}"
        self.assertEqual(tracker.posted, [("FL-12", (line,))])
        _, again = self.docs.freeze(tracker, self.raw["urlId"], "FL-12", self.sha[:12], verify_delay=0)  # type: ignore[arg-type]
        self.assertFalse(again)
        self.assertEqual(len(tracker.posted), 1)
        self.assertEqual(doc.url_id, self.raw["urlId"])

    def test_freeze_rejects_changed_body(self) -> None:
        tracker = FakeTracker()
        with self.assertRaises(OutlineConflict):
            self.docs.freeze(tracker, self.raw["urlId"], "FL-12", "1" * 64, verify_delay=0)  # type: ignore[arg-type]
        self.assertEqual(tracker.posted, [])

    def test_freeze_delay_rereads_and_detects_overwrite(self) -> None:
        tracker = FakeTracker()

        def overwrite(_: float) -> None:
            self.raw["text"] = "브라우저가 덮어씀"
            self.raw["revision"] += 1

        docs = OutlineDocuments(_client(self.fake), COLLECTION_NAME, sleep=overwrite)
        with self.assertRaises(OutlineConflict):
            docs.freeze(tracker, self.raw["urlId"], "FL-12", self.sha, verify_delay=15)  # type: ignore[arg-type]
        self.assertEqual(tracker.posted, [])
        quiet = OutlineDocuments(_client(self.fake), COLLECTION_NAME, sleep=self.waits.append)
        raw = self.fake.add_doc("다른 문서", "그대로")
        quiet.freeze(tracker, raw["urlId"], "FL-13", text_sha256("그대로"))  # type: ignore[arg-type]
        self.assertIn(15, self.waits)  # 기본 지연은 15초

    def test_freeze_follows_a_title_only_revision_bump(self) -> None:
        tracker = FakeTracker()

        def bump(_: float) -> None:
            self.raw["revision"] += 1  # 본문은 그대로

        docs = OutlineDocuments(_client(self.fake), COLLECTION_NAME, sleep=bump)
        doc, written = docs.freeze(tracker, self.raw["urlId"], "FL-12", self.sha, verify_delay=15)  # type: ignore[arg-type]
        self.assertTrue(written)
        self.assertEqual(doc.revision, self.raw["revision"])
        self.assertIn(f"@{self.raw['revision']} ", tracker.posted[0][1][0])

    def test_freeze_reread_uses_the_document_id(self) -> None:
        tracker = FakeTracker()
        docs = OutlineDocuments(_client(self.fake), COLLECTION_NAME, sleep=lambda s: None)
        docs.freeze(tracker, f"slug-{self.raw['urlId']}", "FL-12", self.sha, verify_delay=1)  # type: ignore[arg-type]
        refs = [r.body["id"] for r in self.fake.calls("documents.info")]
        self.assertEqual(refs[0], f"slug-{self.raw['urlId']}")
        self.assertEqual(refs[1], self.raw["id"])

    def test_heartbeat_line(self) -> None:
        tracker = FakeTracker()
        doc = self.docs.get(self.raw["urlId"])
        self.docs.heartbeat(tracker, "FL-12", doc, "host-a")  # type: ignore[arg-type]
        self.assertEqual(tracker.posted[0][1], (f"[진행] host-a 문서 수정 {doc.url_id}@{doc.revision}",))


class DocumentStoreTest(unittest.TestCase):
    def test_container_sections(self) -> None:
        fake = FakeOutline()
        docs = _documents(fake)
        raw = fake.add_doc("문서", "머리말\n\n## 가\n가 내용\n\n## 나\n나 내용\n")
        plan = docs.require_container("", raw["urlId"])
        self.assertEqual([s.key for s in plan.sections], ["가", "나"])
        updated = docs.replace_section(plan, "가", "새 내용\n\n")
        self.assertIn("## 가\n새 내용", updated.raw)
        self.assertIn("## 나\n나 내용", updated.raw)
        self.assertEqual(docs.history_ref("", updated), f"outline:{raw['urlId']}@{raw['revision']}")
        with self.assertRaises(KeyError):
            docs.replace_section(updated, "없음", "x")
        appended = docs.append_section(updated, "다", "다 내용")
        self.assertIn("## 다\n다 내용", appended.raw)
        self.assertIsNone(docs.get_container("", "nonexist01"))
        with self.assertRaises(FlowError):
            docs.require_container("", "nonexist01")


class ConfigTest(unittest.TestCase):
    _BASE = (
        "method_version: 1\n"
        "plane:\n  workspace: ws\n  projects:\n    - key: AB\n      title: 앱\n      default: true\n"
    )

    def test_docs_key_is_optional_and_defaults_to_plane(self) -> None:
        cfg = load_config_text(self._BASE)
        self.assertEqual((cfg.docs, cfg.outline_collection), ("plane", ""))
        self.assertNotIn("docs", render_config(cfg))

    def test_outline_config_round_trips(self) -> None:
        text = self._BASE + "docs: outline\noutline:\n  collection: forge-ledger-test\n  links_since_commit: abc1234\n"
        cfg = load_config_text(text)
        self.assertEqual(
            (cfg.docs, cfg.outline_collection, cfg.links_since_commit), ("outline", "forge-ledger-test", "abc1234")
        )
        again = load_settings_config_text(render_config(cfg))
        self.assertEqual(
            (again.docs, again.outline_collection, again.links_since_commit),
            (cfg.docs, cfg.outline_collection, cfg.links_since_commit),
        )

    def test_outline_needs_collection_and_known_keys(self) -> None:
        for extra in (
            "docs: outline\n",
            "docs: wiki\n",
            "outline:\n  collection: x\n",
            "docs: outline\noutline:\n  collection: x\n  bogus: 1\n",
        ):
            with self.assertRaises(MiniYamlError):
                load_config_text(self._BASE + extra)


class ProfileSettingsTest(unittest.TestCase):
    _PROFILE = (
        "profiles:\n  team:\n    storage: repo-ledger\n    worklog: plane\n"
        "    tracker:\n      kind: plane\n    forge:\n      kind: gitea\n"
        "    docs:\n      kind: outline\n      url: https://outline.example.com\n      token_env: TEAM_OUTLINE_TOKEN\n"
        "      allow_plaintext_hosts:\n        - wiki.internal.example.com:3000\n"
        'rules:\n  - path: "{root}"\n    profile: team\n'
    )

    def _env(self, root: Path, profile: str) -> dict[str, str]:
        path = root / "profiles.yml"
        path.write_text(profile.replace("{root}", root.as_posix()), encoding="utf-8")
        return {**home_env(root), "FORGE_LEDGER_PROFILES_FILE": str(path), "FORGE_LEDGER_PLANE_WORKSPACE": "ws"}

    def test_docs_connection_is_parsed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(Path(tmp), self._PROFILE)
            conn = load_profiles(env).profiles["team"].docs_conn
            self.assertEqual(conn.kind, "outline")
            self.assertEqual(conn.token_env, "TEAM_OUTLINE_TOKEN")
            self.assertEqual(conn.allow_plaintext_hosts, ("wiki.internal.example.com:3000",))
            self.assertEqual(load_profiles(env).profiles["default"].docs_conn.kind, "plane")

    def test_invalid_docs_connections_are_rejected(self) -> None:
        bad = (
            self._PROFILE.replace("kind: outline", "kind: notion"),
            self._PROFILE.replace("      token_env: TEAM_OUTLINE_TOKEN\n", ""),
            self._PROFILE.replace("wiki.internal.example.com:3000", "http://wiki.example.com/"),
            self._PROFILE.replace("kind: outline", "kind: plane"),  # 평문 허용 목록은 outline 전용
            self._PROFILE.replace("      kind: outline\n", "      kind: outline\n      workspace: x\n"),
        )
        for profile in bad:
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(ValueError):
                    load_profiles(self._env(Path(tmp), profile))

    def test_settings_follow_config_and_detect_conflicts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            (root / ".ledger").mkdir(parents=True)
            env = self._env(Path(tmp), self._PROFILE.replace("{root}", root.as_posix()))
            config = root / ".ledger" / "ledger.yml"
            config.write_text(ConfigTest._BASE + "docs: outline\noutline:\n  collection: 문서함\n", encoding="utf-8")
            settings = resolve_settings(root, env)
            self.assertEqual((settings.docs, settings.docs_collection), ("outline", "문서함"))
            self.assertEqual(settings.docs_conn.allow_plaintext_hosts, ("wiki.internal.example.com:3000",))
            config.write_text(ConfigTest._BASE, encoding="utf-8")  # 프로필은 outline인데 저장소가 plane
            with self.assertRaises(ValueError):
                resolve_settings(root, env)

    def test_default_profile_without_docs_key_is_plane(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {**home_env(root), "FORGE_LEDGER_PROFILES_FILE": str(root / "absent.yml")}
            settings = resolve_settings(root, env)
            self.assertEqual((settings.docs, settings.docs_collection, settings.docs_conn.kind), ("plane", "", "plane"))
            (root / ".ledger").mkdir()
            (root / ".ledger" / "ledger.yml").write_text(
                ConfigTest._BASE + "docs: outline\noutline:\n  collection: c\n", encoding="utf-8"
            )
            self.assertEqual(resolve_settings(root, env).docs_conn.kind, "outline")


class MakeOutlineTest(unittest.TestCase):
    def _settings(self, root: Path, profile: str, extra: Optional[dict[str, str]] = None) -> Any:
        repo = root / "repo"
        (repo / ".ledger").mkdir(parents=True)
        (repo / ".ledger" / "ledger.yml").write_text(
            ConfigTest._BASE + "docs: outline\noutline:\n  collection: c\n", encoding="utf-8"
        )
        if profile:
            env = ProfileSettingsTest()._env(root, profile.replace("{root}", repo.as_posix()))
        else:
            env = {**home_env(root), "FORGE_LEDGER_PROFILES_FILE": str(root / "absent.yml")}
        env["FORGE_LEDGER_STATE_DIR"] = str(root / "state")
        env.update(extra or {})
        return resolve_settings(repo, env), env

    def test_environment_host_list_allows_plaintext(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = {"FORGE_LEDGER_OUTLINE_URL": _PUBLIC_HTTP, "FORGE_LEDGER_OUTLINE_TOKEN": TOKEN}
            settings, env = self._settings(Path(tmp), "", base)
            with self.assertRaises(OutlineError):
                make_outline(settings, env)
            make_outline(settings, {**env, "FORGE_LEDGER_OUTLINE_PLAINTEXT_HOSTS": "198.51.100.1, 203.0.113.9"})
            with self.assertRaises(OutlineError):
                make_outline(settings, {**env, "FORGE_LEDGER_OUTLINE_PLAINTEXT_HOSTS": "198.51.100.1"})

    def test_doc_watch_follows_the_docs_setting_and_the_same_plaintext_guard(self) -> None:
        from ledger.factory import OutlineDocWatch, make_doc_watch

        with tempfile.TemporaryDirectory() as tmp:
            base = {"FORGE_LEDGER_OUTLINE_URL": _PUBLIC_HTTP, "FORGE_LEDGER_OUTLINE_TOKEN": TOKEN}
            settings, env = self._settings(Path(tmp), "", base)
            with self.assertRaises(OutlineError):  # 평문 주소는 허용 목록 없이는 거부된다
                make_doc_watch(settings, env)
            watch = make_doc_watch(settings, {**env, "FORGE_LEDGER_OUTLINE_PLAINTEXT_HOSTS": "203.0.113.9"})
            self.assertIsInstance(watch, OutlineDocWatch)

    def test_profile_connection_supplies_address_token_and_allow_list(self) -> None:
        profile = ProfileSettingsTest._PROFILE.replace(
            "https://outline.example.com", "http://wiki.internal.example.com:3000"
        )
        with tempfile.TemporaryDirectory() as tmp:
            settings, env = self._settings(Path(tmp), profile)
            with self.assertRaises(OutlineError) as ctx:  # 프로필의 token_env 변수가 비어 있음
                make_outline(settings, env)
            self.assertIn("FORGE_LEDGER_OUTLINE", str(ctx.exception))
            docs = make_outline(settings, {**env, "TEAM_OUTLINE_TOKEN": TOKEN})
            self.assertIsInstance(docs, OutlineDocuments)
            # 허용 목록에 없는 호스트로 바뀌면 거부
            other = profile.replace("        - wiki.internal.example.com:3000", "        - other.example.com:3000")
            settings2, env2 = self._settings(Path(tmp) / "second", other.replace("kind: outline", "kind: outline"))
            env2 = {
                **env2,
                "TEAM_OUTLINE_TOKEN": TOKEN,
                "FORGE_LEDGER_OUTLINE_URL": "http://wiki.internal.example.com:3000",
            }
            with self.assertRaises(OutlineError):
                make_outline(settings2, env2)

    def test_https_needs_no_allow_list(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {"FORGE_LEDGER_OUTLINE_URL": "https://wiki.example.com", "FORGE_LEDGER_OUTLINE_TOKEN": TOKEN}
            settings, base = self._settings(Path(tmp), "", env)
            make_outline(settings, base)


class RedactionTest(unittest.TestCase):
    def test_hub_errors_redact_the_docs_connection(self) -> None:
        from ledger.hubcli import _redact_hub_error

        with tempfile.TemporaryDirectory() as tmp:
            profile = ProfileSettingsTest._PROFILE.replace(
                "https://outline.example.com", "https://secret-wiki.example.org"
            )
            env = ProfileSettingsTest()._env(Path(tmp), profile)
            env["TEAM_OUTLINE_TOKEN"] = "abc" + "-key-value"
            message = _redact_hub_error("secret-wiki.example.org 응답 abc-key-value", env)
            self.assertNotIn("secret-wiki", message)
            self.assertNotIn("abc-key-value", message)

    def test_outline_values_are_redacted(self) -> None:
        fake_key = "abc" + "-key-value"
        env = {"FORGE_LEDGER_OUTLINE_URL": "https://secret-wiki.example.org", "FORGE_LEDGER_OUTLINE_TOKEN": fake_key}
        message = redact_connection_error(f"secret-wiki.example.org 응답 {fake_key}", env, [Connection("outline")])
        self.assertNotIn("secret-wiki", message)
        self.assertNotIn(fake_key, message)

    def test_outline_key_pattern_is_detected(self) -> None:
        self.assertIn("outline_token", find_secrets(f"키: {TOKEN}"))
        self.assertEqual(find_secrets("ol_api_ 접두어만"), [])


class CliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeOutline()
        self.server = FakeOutlineServer(self.fake)
        self.addCleanup(self.server.close)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.repo = self.tmp / "app"
        (self.repo / ".ledger").mkdir(parents=True)
        (self.repo / ".ledger" / "ledger.yml").write_text(
            ConfigTest._BASE + f"docs: outline\noutline:\n  collection: {COLLECTION_NAME}\n", encoding="utf-8"
        )
        self.env = {
            "FORGE_LEDGER_OUTLINE_URL": self.server.base_url,
            "FORGE_LEDGER_OUTLINE_TOKEN": TOKEN,
            "FORGE_LEDGER_STATE_DIR": str(self.tmp / "state"),
        }

    def run_cli(self, *args: str, env: Optional[dict[str, str]] = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--repo", str(self.repo), *args], env if env is not None else self.env)
        return code, out.getvalue(), err.getvalue()

    def _first(self, kind: str) -> dict[str, Any]:
        return next(d for d in self.fake.docs.values() if marker(kind) in d["text"])

    def test_init_is_idempotent_and_list_shows_places(self) -> None:
        self.assertEqual(self.run_cli("doc", "init")[0], 0)
        code, out, _ = self.run_cli("doc", "init")
        self.assertEqual(code, 0)
        self.assertEqual(out.count("있음:"), 5)
        self.assertEqual(len(self.fake.docs), 5)
        self.run_cli("doc", "new", "결정 하나", "--under", "knowledge", "--kind", "decision")
        _, listing, _ = self.run_cli("doc", "list")
        self.assertIn("결정 하나", listing)
        self.assertEqual(len(listing.strip().splitlines()), 7)

    def test_new_without_under_is_rejected(self) -> None:
        code, out, err = self.run_cli("doc", "new", "제목")
        self.assertEqual(code, 1)
        self.assertEqual(self.fake.requests, [])
        self.assertEqual(out, "")
        self.assertIn("명령 인자", err)

    def test_get_put_round_trip_and_conflict_exit_code(self) -> None:
        self.run_cli("doc", "init")
        code, out, _ = self.run_cli("doc", "new", "설계 문서", "--under", "design", "--kind", "structure")
        self.assertEqual(code, 0)
        raw = next(d for d in self.fake.docs.values() if d["title"] == "설계 문서")
        self.assertIn(f"urlId={raw['urlId']}", out)
        self.assertIn(f"revision={raw['revision']}", out)
        target = self.tmp / "body.md"
        code, out, _ = self.run_cli("doc", "get", raw["urlId"], "--out", str(target))
        self.assertEqual(code, 0)
        sha = text_sha256(target.read_text(encoding="utf-8"))
        self.assertIn(f"sha256={sha}", out)
        target.write_text(target.read_text(encoding="utf-8") + "\n새 문단\n", encoding="utf-8")
        args = ("doc", "put", raw["urlId"], "--from", str(target), "--expect-sha", sha[:12])
        code, out, err = self.run_cli(*args, "--revision", str(raw["revision"]))
        self.assertEqual((code, err), (0, ""), out)
        self.assertTrue(raw["text"].endswith("새 문단\n"))
        # 낡은 sha(읽은 뒤 본문이 바뀜)로 저장하면 서버에 가기 전에 종료 3.
        code, _, err = self.run_cli(*args, "--revision", str(raw["revision"] - 1))
        self.assertEqual(code, 3)
        self.assertNotIn(self.server.base_url, err)
        # sha는 맞지만 revision만 낡은 경우: 서버의 409가 종료 3으로 간다.
        fresh = text_sha256(raw["text"])
        code, _, _ = self.run_cli(
            "doc", "put", raw["urlId"], "--from", str(target), "--expect-sha", fresh, "--revision", "1"
        )
        self.assertEqual(code, 3)
        self.assertTrue(raw["text"].endswith("새 문단\n"))

    def test_put_requires_revision_and_expect_sha(self) -> None:
        raw = self.fake.add_doc("문서", "본문")
        target = self.tmp / "b.md"
        target.write_text("x", encoding="utf-8")
        for missing in (("--revision", "2"), ("--expect-sha", "a" * 12)):
            code, _, _ = self.run_cli("doc", "put", raw["urlId"], "--from", str(target), *missing)
            self.assertEqual(code, 1)
        self.assertEqual(self.fake.requests, [])

    def test_stamp_via_cli_is_idempotent(self) -> None:
        raw = self.fake.add_doc("문서", "본문")
        args = ("doc", "stamp", raw["urlId"], "--commit", "abcdef1234", "--work", "FL-3")
        self.assertEqual(self.run_cli(*args)[0], 0)
        code, out, _ = self.run_cli(*args)
        self.assertEqual(code, 0)
        self.assertIn("이미 기록됨", out)
        self.assertEqual(raw["revision"], 2)
        self.assertEqual(len(self.fake.calls("comments.create")), 1)

    def _tracker_patch(self, tracker: FakeTracker) -> Any:
        return patch("ledger.cli.make_tracker", return_value=SimpleNamespace(tracker=tracker))

    def test_freeze_via_cli_records_once_and_rejects_changed_body(self) -> None:
        raw = self.fake.add_doc("문서", "본문")
        sha = text_sha256("본문")
        tracker = FakeTracker()
        with self._tracker_patch(tracker):
            args = ("doc", "freeze", raw["urlId"], "--work", "FL-7", "--verify-delay", "0")
            self.assertEqual(self.run_cli(*args, "--expect-sha", sha[:12])[0], 0)
            code, out, _ = self.run_cli(*args, "--expect-sha", sha)
            self.assertEqual(code, 0)
            self.assertIn("이미 고정됨", out)
            self.assertEqual(len(tracker.posted), 1)
            self.assertEqual(
                tracker.posted[0][1], (f"[문서] {raw['urlId']}@{raw['revision']} id={raw['id']} sha256={sha[:12]}",)
            )
            code, _, err = self.run_cli(*args, "--expect-sha", "f" * 12)
            self.assertEqual(code, 3)
            self.assertEqual(len(tracker.posted), 1)
            self.assertNotIn(self.server.base_url, err)
            self.assertEqual(
                self.run_cli(
                    "doc", "freeze", raw["urlId"], "--work", "FL-7", "--verify-delay", "-1", "--expect-sha", sha
                )[0],
                1,
            )

    def test_put_with_work_leaves_a_progress_record(self) -> None:
        raw = self.fake.add_doc("문서", "첫 본문\n\n둘째 문단")
        sha = text_sha256(raw["text"])
        target = self.tmp / "b.md"
        target.write_text("첫 본문\n\n셋째 문단", encoding="utf-8")
        tracker = FakeTracker()
        with self._tracker_patch(tracker):
            code, out, err = self.run_cli(
                "doc", "put", raw["urlId"], "--from", str(target), "--revision", str(raw["revision"]),
                "--expect-sha", sha, "--work", "FL-9",
            )  # fmt: skip
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(len(tracker.posted), 1)
        code_, lines = tracker.posted[0]
        self.assertEqual(code_, "FL-9")
        self.assertRegex(lines[0], rf"^\[진행\] \S+ 문서 수정 {raw['urlId']}@{raw['revision']}$")

    def test_put_conflict_does_not_touch_the_tracker(self) -> None:
        raw = self.fake.add_doc("문서", "본문")
        target = self.tmp / "b.md"
        target.write_text("x", encoding="utf-8")
        tracker = FakeTracker()
        with self._tracker_patch(tracker):
            code, _, _ = self.run_cli(
                "doc", "put", raw["urlId"], "--from", str(target), "--revision", "1", "--expect-sha", text_sha256("본문"),
                "--work", "FL-9",
            )  # fmt: skip
        self.assertEqual(code, 3)
        self.assertEqual(tracker.posted, [])

    def test_stamp_output_is_normalized(self) -> None:
        raw = self.fake.add_doc("문서", "본문")
        code, out, _ = self.run_cli("doc", "stamp", raw["urlId"], "--commit", " ABCDEF1234 ", "--work", "FL-3")
        self.assertEqual(code, 0)
        self.assertIn(" abcdef1 ", out)

    def test_original_config_errors_are_shown(self) -> None:
        ledger = self.repo / ".ledger" / "ledger.yml"
        ledger.write_text(ConfigTest._BASE + "docs: outline\n", encoding="utf-8")
        code, _, err = self.run_cli("doc", "list")
        self.assertEqual(code, 1)
        self.assertIn("missing required key: outline.collection", err)
        self.assertNotIn("docs: outline 설정이 필요함", err)  # 폴백 문구가 아니라 원래 오류여야 한다
        ledger.write_text(ConfigTest._BASE + "docs: wiki\n", encoding="utf-8")
        code, _, err = self.run_cli("doc", "list")
        self.assertEqual(code, 1)
        self.assertIn("알 수 없는 값", err)
        self.assertNotIn("docs: outline 설정이 필요함", err)
        self.assertEqual(self.fake.requests, [])

    def test_docs_must_be_enabled(self) -> None:
        (self.repo / ".ledger" / "ledger.yml").write_text(ConfigTest._BASE, encoding="utf-8")
        code, _, err = self.run_cli("doc", "list")
        self.assertEqual(code, 1)
        self.assertIn("docs: outline", err)
        self.assertEqual(self.fake.requests, [])

    def test_unlisted_plaintext_host_is_refused_by_the_cli(self) -> None:
        env = {**self.env, "FORGE_LEDGER_OUTLINE_URL": _PUBLIC_HTTP}
        code, _, err = self.run_cli("doc", "list", env=env)
        self.assertEqual(code, 2)
        self.assertNotIn("203.0.113", err)
        self.assertEqual(self.fake.requests, [])

    def test_missing_settings_and_auth_failure(self) -> None:
        code, _, err = self.run_cli("doc", "list", env={"FORGE_LEDGER_STATE_DIR": self.env["FORGE_LEDGER_STATE_DIR"]})
        self.assertEqual(code, 2)
        self.assertIn("FORGE_LEDGER_OUTLINE_URL", err)
        code, _, err = self.run_cli("doc", "list", env={**self.env, "FORGE_LEDGER_OUTLINE_TOKEN": "ol_api_" + "Z" * 38})
        self.assertEqual(code, 2)
        self.assertNotIn("Z" * 38, err)

    def test_plain_plane_repo_is_unchanged(self) -> None:
        (self.repo / ".ledger" / "ledger.yml").write_text(ConfigTest._BASE, encoding="utf-8")
        code, _, _ = self.run_cli("profile", "show")
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
