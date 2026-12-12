"""Outline 테스트 대역: 메모리 모델 하나를 가짜 opener와 127.0.0.1 HTTP 서버 두 방식으로 내놓는다."""

from __future__ import annotations

import io
import json
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Optional

from ledger.adapters import Comment, ItemRef

TOKEN = "ol_api_" + "A" * 38
COLLECTION_ID = "00000000-0000-4000-8000-0000000000c1"
COLLECTION_NAME = "forge-ledger-test"


@dataclass
class Recorded:
    method: str
    body: dict[str, Any]
    headers: dict[str, str]


@dataclass
class FakeOutline:
    """Outline의 문서 API 일부. 생성 직후 revision은 2로 시작한다(실서버 관측값)."""

    token: str = TOKEN
    first_revision: int = 2
    docs: dict[str, dict[str, Any]] = field(default_factory=dict)
    comments: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    requests: list[Recorded] = field(default_factory=list)
    queue: list[tuple[int, dict[str, str]]] = field(default_factory=list)  # 앞으로의 응답을 오류로 바꾼다
    on_update: Optional[Callable[[dict[str, Any]], None]] = None
    on_reread: Optional[Callable[[dict[str, Any]], None]] = None  # 업데이트 뒤 첫 documents.info 직전에 한 번
    _after_update: bool = False
    redirect: int = 0  # 0이 아니면 모든 요청에 이 상태의 리디렉션을 돌려준다
    redirect_to: str = ""
    collections_override: Optional[list[Any]] = None
    _seq: int = 0
    _tick: int = 0

    def calls(self, method: str) -> list[Recorded]:
        return [r for r in self.requests if r.method == method]

    def _now(self) -> str:
        self._tick += 1
        return f"2026-12-12T00:00:{self._tick % 60:02d}.000Z"

    def _new_id(self) -> str:
        self._seq += 1
        return f"00000000-0000-4000-8000-{self._seq:012d}"

    def add_doc(self, title: str, text: str, parent: str = "") -> dict[str, Any]:
        doc_id = self._new_id()
        doc = {
            "id": doc_id,
            "urlId": f"U{self._seq:09d}"[:10],
            "title": title,
            "text": text,
            "revision": self.first_revision,
            "updatedAt": self._now(),
            "parentDocumentId": parent or None,
            "collectionId": COLLECTION_ID,
        }
        self.docs[doc_id] = doc
        return doc

    def find(self, ref: str) -> Optional[dict[str, Any]]:
        return next(
            (d for d in self.docs.values() if ref in (d["id"], d["urlId"]) or ref.endswith("-" + d["urlId"])), None
        )

    def handle(
        self, method: str, body: dict[str, Any], headers: dict[str, str]
    ) -> tuple[int, dict[str, Any], dict[str, str]]:
        self.requests.append(Recorded(method, body, headers))
        if self.redirect:
            return self.redirect, {}, {"Location": self.redirect_to or "http://203.0.113.9/elsewhere"}
        if headers.get("Authorization") != f"Bearer {self.token}":
            return 401, {"ok": False, "error": "authentication_required"}, {}
        if self.queue:
            status, extra = self.queue.pop(0)
            return status, {"ok": False, "error": "forced"}, extra
        handler = getattr(self, "_" + method.replace(".", "_"), None)
        if handler is None:
            return 404, {"ok": False, "error": "not_found"}, {}
        return handler(body)

    @staticmethod
    def _page(items: list[Any], body: dict[str, Any]) -> tuple[int, dict[str, Any], dict[str, str]]:
        offset, limit = int(body.get("offset", 0)), int(body.get("limit", 25))
        return (
            200,
            {"ok": True, "pagination": {"offset": offset, "limit": limit}, "data": items[offset : offset + limit]},
            {},
        )

    def _auth_info(self, body: dict[str, Any]) -> tuple[int, dict[str, Any], dict[str, str]]:
        return 200, {"ok": True, "data": {"user": {"id": "u1"}}}, {}

    def _collections_list(self, body: dict[str, Any]) -> tuple[int, dict[str, Any], dict[str, str]]:
        items = self.collections_override or [{"id": COLLECTION_ID, "name": COLLECTION_NAME}]
        return self._page(items, body)

    def _documents_list(self, body: dict[str, Any]) -> tuple[int, dict[str, Any], dict[str, str]]:
        return self._page([dict(d) for d in self.docs.values() if d["collectionId"] == body.get("collectionId")], body)

    def _documents_info(self, body: dict[str, Any]) -> tuple[int, dict[str, Any], dict[str, str]]:
        doc = self.find(str(body.get("id", "")))
        if doc is None:
            return 404, {"ok": False, "error": "not_found"}, {}
        if self._after_update and self.on_reread is not None:
            self._after_update = False
            self.on_reread(doc)
        return 200, {"ok": True, "data": dict(doc)}, {}

    def _documents_create(self, body: dict[str, Any]) -> tuple[int, dict[str, Any], dict[str, str]]:
        if body.get("publish") is not True:
            return 400, {"ok": False, "error": "draft"}, {}
        doc = self.add_doc(body["title"], body.get("text", ""), body.get("parentDocumentId", ""))
        return 200, {"ok": True, "data": dict(doc)}, {}

    def _documents_update(self, body: dict[str, Any]) -> tuple[int, dict[str, Any], dict[str, str]]:
        doc = self.find(str(body.get("id", "")))
        if doc is None:
            return 404, {"ok": False, "error": "not_found"}, {}
        if body.get("lastRevision") != doc["revision"]:
            return 409, {"ok": False, "error": "document_conflict"}, {}
        doc["text"] = body.get("text", doc["text"])
        doc["revision"] += 1
        doc["updatedAt"] = self._now()
        if self.on_update is not None:
            self.on_update(doc)
        self._after_update = True
        return 200, {"ok": True, "data": dict(doc)}, {}

    def _comments_create(self, body: dict[str, Any]) -> tuple[int, dict[str, Any], dict[str, str]]:
        doc = self.find(str(body.get("documentId", "")))
        if doc is None:
            return 404, {"ok": False, "error": "not_found"}, {}
        node = {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": body["text"]}]}]}
        self.comments.setdefault(doc["id"], []).append({"id": self._new_id(), "data": node})
        return 200, {"ok": True, "data": {}}, {}

    def _comments_list(self, body: dict[str, Any]) -> tuple[int, dict[str, Any], dict[str, str]]:
        return self._page(list(self.comments.get(str(body.get("documentId", "")), [])), body)


class _Response:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self._payload


class FakeOpener:
    """`urllib` opener 대역. 네트워크를 쓰지 않는다."""

    def __init__(self, fake: FakeOutline) -> None:
        self.fake = fake
        self.opened = 0

    def open(self, req: urllib.request.Request, timeout: float = 0.0) -> _Response:
        self.opened += 1
        method = req.full_url.rsplit("/api/", 1)[1]
        body = json.loads(req.data.decode("utf-8")) if isinstance(req.data, bytes) else {}
        status, reply, extra = self.fake.handle(method, body, {k.title(): v for k, v in req.header_items()})
        payload = json.dumps(reply).encode("utf-8")
        if status >= 300:
            headers: Any = _Headers(extra)
            raise urllib.error.HTTPError(req.full_url, status, "err", headers, io.BytesIO(payload))
        return _Response(payload)


class _Headers(dict):  # type: ignore[type-arg]
    def get(self, key: str, default: Any = None) -> Any:
        return super().get(key, default)


class FakeOutlineServer:
    """같은 모델을 127.0.0.1 임의 포트의 HTTP로 내놓는다."""

    def __init__(self, fake: FakeOutline) -> None:
        owner = fake

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                method = self.path.rsplit("/api/", 1)[1]
                status, reply, extra = owner.handle(method, body, {k.title(): v for k, v in self.headers.items()})
                raw = json.dumps(reply).encode("utf-8")
                self.send_response(status)
                for key, value in extra.items():
                    self.send_header(key, value)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.base_url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


class FakeTracker:
    """`WorkTracker` 중 문서 고정에 쓰는 부분만 흉내 내는 대역."""

    def __init__(self) -> None:
        self.posted: list[tuple[str, tuple[str, ...]]] = []

    def find_item(self, code: str) -> ItemRef:
        return ItemRef(f"id-{code}", "p1", code, "제목", "s1", (), "r1")

    def list_comments(self, item: ItemRef) -> list[Comment]:
        return [
            Comment(str(i), "u1", "2026-12-12T00:00:00Z", lines)
            for i, (code, lines) in enumerate(self.posted)
            if code == item.code
        ]

    def add_comment(self, item: ItemRef, lines: Any) -> str:
        self.posted.append((item.code, tuple(lines)))
        return str(len(self.posted))
