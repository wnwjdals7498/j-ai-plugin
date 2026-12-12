"""Outline API 클라이언트.

모든 호출은 `POST <주소>/api/<메서드>` + `Authorization: Bearer <키>`다. 규칙:

- `http://` 주소는 호스트가 허용 목록(`allow_plaintext_hosts`)에 있거나 루프백일 때만 쓴다. 아니면 네트워크 호출 전에 거부한다.
- 리디렉션은 따라가지 않는다(키가 다른 곳으로 가지 않게).
- 읽기만 5xx·연결 오류를 재시도하고, 쓰기는 한 번만 보낸다. 429는 처리되지 않았으므로 모두 기다렸다 다시 보낸다.
- 버전 번호(`revision`)는 서버 응답을 그대로 쓴다. 시작값을 가정하지 않는다.
"""

from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Optional, Sequence

from ledger.errors import OutlineAuthError, OutlineConflict, OutlineError, OutlineUnavailable
from ledger.forge_http import _NoRedirect, _retry_after_seconds
from ledger.ratelimit import LocalRateLimiter, RateLimiter

DEFAULT_TIMEOUT = 10.0
PAGE_LIMIT = 100
_MAX_PAGES = 500
_RETRY_DELAYS: tuple[float, ...] = (1.0, 2.0, 4.0)
_RATE_LIMIT_RETRIES = 3
_CREATE_METHODS = frozenset({"documents.create", "comments.create"})
_CREATES_PER_MINUTE = 20


def normalize_text(text: str) -> str:
    """버전 비교용 본문 정규화: 줄바꿈을 LF로, 유니코드를 NFC로, 끝의 빈 줄을 없앤다."""
    unified = text.replace("\r\n", "\n").replace("\r", "\n")
    return unicodedata.normalize("NFC", unified).rstrip("\n")


def text_sha256(text: str) -> str:
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class OutlineDoc:
    id: str  # UUID
    url_id: str
    title: str
    text: str
    revision: int
    updated_at: str
    parent_id: str  # 최상위면 빈 문자열
    collection_id: str

    @property
    def sha256(self) -> str:
        return text_sha256(self.text)


@dataclass(frozen=True)
class OutlineComment:
    id: str
    text: str


def _doc(raw: Any) -> OutlineDoc:
    if not isinstance(raw, dict):
        raise OutlineError("Outline 응답 형식 오류")
    revision = raw.get("revision")
    url_id, doc_id = raw.get("urlId"), raw.get("id")
    if isinstance(revision, bool) or not isinstance(revision, int) or not isinstance(url_id, str) or not url_id:
        raise OutlineError("Outline 응답 형식 오류")
    if not isinstance(doc_id, str):
        raise OutlineError("Outline 응답 형식 오류")
    text = raw.get("text")
    parent = raw.get("parentDocumentId")
    return OutlineDoc(
        id=doc_id,
        url_id=url_id,
        title=str(raw.get("title", "")),
        text=text if isinstance(text, str) else "",
        revision=revision,
        updated_at=str(raw.get("updatedAt", "")),
        parent_id=parent if isinstance(parent, str) else "",
        collection_id=str(raw.get("collectionId", "")),
    )


def _prosemirror_text(node: Any) -> str:
    """댓글 본문(ProseMirror JSON)에서 글자만 이어 붙인다. 문단 사이는 줄바꿈."""
    if isinstance(node, dict):
        if isinstance(node.get("text"), str):
            return str(node["text"])
        content = node.get("content")
        if isinstance(content, list):
            sep = "\n" if node.get("type") == "doc" else ""
            return sep.join(_prosemirror_text(child) for child in content)
    return ""


def _canon_host(host: str) -> str:
    """대괄호를 벗기고 IP 리터럴은 정규 표기로 바꾼다(`0:0:0:0:0:0:0:1` → `::1`). 호스트 이름은 소문자."""
    bare = host.strip().strip("[]").lower()
    try:
        return str(ipaddress.ip_address(bare))
    except ValueError:
        return bare


def _allowed_entry(entry: str) -> Optional[tuple[str, Optional[int]]]:
    """허용 목록 항목 `host`·`host:port`·`[v6]`·`[v6]:port`·`v6`를 `(정규 호스트, 포트 또는 None)`으로."""
    text = entry.strip()
    port_text: Optional[str] = None
    if text.startswith("["):
        close = text.find("]")
        if close < 0:
            return None
        host, rest = text[1:close], text[close + 1 :]
        if rest:
            if not rest.startswith(":"):
                return None
            port_text = rest[1:]
    elif text.count(":") == 1:
        host, _, port_text = text.partition(":")
    else:
        host = text
    port: Optional[int] = None
    if port_text is not None:
        if not (port_text.isascii() and port_text.isdigit()) or not 1 <= int(port_text) <= 65535:
            return None
        port = int(port_text)
    return (_canon_host(host), port) if host.strip() else None


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _valid_token(token: str) -> bool:
    return bool(token) and all(0x21 <= ord(ch) <= 0x7E for ch in token)


class OutlineClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        allow_plaintext_hosts: Sequence[str] = (),
        limiter: Optional[RateLimiter] = None,
        sleep: Callable[[float], None] = time.sleep,
        notify: Optional[Callable[[str], None]] = None,
        opener: Optional[Any] = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.calls = 0
        self._base_url = base_url.strip().rstrip("/")
        self._token = token.strip()
        self._allowed = frozenset(entry for entry in map(_allowed_entry, allow_plaintext_hosts) if entry is not None)
        self._sleep = sleep
        self._notify = notify if notify is not None else lambda message: print(message, file=sys.stderr)
        self._limiter = limiter if limiter is not None else LocalRateLimiter(per_minute=60, sleep=sleep)
        self._create_limiter: RateLimiter = LocalRateLimiter(per_minute=_CREATES_PER_MINUTE, sleep=sleep)
        self._timeout = timeout
        if not self._token:
            raise OutlineError("Outline 키가 비어 있음")
        if not _valid_token(self._token):
            raise OutlineError("Outline 키 형식 오류: 공백·개행·제어문자·ASCII 밖 문자를 쓸 수 없음")
        self._check_plaintext()
        if opener is not None:
            self._opener = opener
        elif urllib.parse.urlsplit(self._base_url).scheme == "http":
            self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
        else:
            self._opener = urllib.request.build_opener(_NoRedirect)

    def _check_plaintext(self) -> None:
        """주소 형식과 평문 허용을 요청 전에 검사한다. 오류 문구에 주소를 넣지 않는다."""
        try:
            parsed = urllib.parse.urlsplit(self._base_url)
            hostname = _canon_host(parsed.hostname or "")
            port = parsed.port
        except ValueError:
            raise OutlineError("Outline 주소 형식 오류") from None
        bad = (
            parsed.scheme not in ("http", "https")
            or not hostname
            or "@" in parsed.netloc  # 빈 userinfo(`@`)도 거부
            or "?" in self._base_url
            or "#" in self._base_url
            or any(ch in self._base_url for ch in " \\\t\r\n")
            or (port is not None and not 1 <= port <= 65535)
        )
        if bad:
            raise OutlineError("Outline 주소 형식 오류")
        if parsed.scheme == "http" and not _is_loopback(hostname):
            if (hostname, port) not in self._allowed and (hostname, None) not in self._allowed:
                raise OutlineError("평문(http) 주소는 허용 목록(allow_plaintext_hosts)에 있는 호스트만 쓸 수 있음")

    # --- 전송 ---

    def call(self, method: str, body: Optional[dict[str, Any]] = None, *, write: bool = False) -> dict[str, Any]:
        self._check_plaintext()
        url = f"{self._base_url}/api/{method}"
        payload = json.dumps(body or {}, ensure_ascii=False).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        attempt = 0
        rate_limited = 0
        while True:
            self._limiter.acquire()
            if method in _CREATE_METHODS:
                self._create_limiter.acquire()
            self.calls += 1
            try:
                req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
                with self._opener.open(req, timeout=self._timeout) as resp:
                    raw = resp.read()
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    raise OutlineError("Outline 응답 형식 오류") from None
                if not isinstance(parsed, dict):
                    raise OutlineError("Outline 응답 형식 오류")
                return parsed
            except urllib.error.HTTPError as exc:
                status = exc.code
                retry_after = exc.headers.get("Retry-After") if exc.headers is not None else None
                code = self._error_code(exc)
                exc.close()
                if status == 429 and rate_limited < _RATE_LIMIT_RETRIES:
                    rate_limited += 1
                    wait = _retry_after_seconds(retry_after)
                    self._notify(f"Outline 호출 한도에 걸려 {int(wait)}초 기다립니다")
                    self._sleep(wait)
                    continue
                if 500 <= status <= 599 and not write and attempt < len(_RETRY_DELAYS):
                    self._sleep(_RETRY_DELAYS[attempt])
                    attempt += 1
                    continue
                raise self._status_error(status, code) from None
            except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError):
                if not write and attempt < len(_RETRY_DELAYS):
                    self._sleep(_RETRY_DELAYS[attempt])
                    attempt += 1
                    continue
                raise OutlineUnavailable("Outline 연결 실패") from None
            except ValueError:  # 잘못된 헤더 값 등. 원문에 키가 들어 있을 수 있어 메시지를 버린다.
                raise OutlineError("Outline 요청 오류") from None

    @staticmethod
    def _error_code(exc: urllib.error.HTTPError) -> str:
        try:
            data = json.loads(exc.read().decode("utf-8"))
        except (OSError, ValueError):
            return ""
        code = data.get("error") if isinstance(data, dict) else ""
        return code if isinstance(code, str) and code.replace("_", "").isalnum() and len(code) <= 40 else ""

    @staticmethod
    def _status_error(status: int, code: str) -> OutlineError:
        suffix = f": {code}" if code else ""
        if status == 409:
            return OutlineConflict(f"Outline 문서가 그사이 바뀜 (HTTP 409{suffix})")
        if status in (401, 403):
            return OutlineAuthError(f"Outline 인증 또는 권한 오류 (HTTP {status}{suffix})")
        if status == 429 or status >= 500:
            return OutlineUnavailable(f"Outline 서버 오류 (HTTP {status})")
        return OutlineError(f"Outline 요청 거부 (HTTP {status}{suffix})")

    def _pages(self, method: str, body: dict[str, Any]) -> list[Any]:
        """목록 API를 끝 페이지까지 순회한다. 한 페이지가 한도보다 적으면 끝이다."""
        items: list[Any] = []
        for page in range(_MAX_PAGES):
            reply = self.call(method, {**body, "limit": PAGE_LIMIT, "offset": page * PAGE_LIMIT})
            data = reply.get("data")
            if not isinstance(data, list):
                raise OutlineError("Outline 목록 응답 형식 오류")
            items.extend(data)
            if len(data) < PAGE_LIMIT:
                return items
        raise OutlineError("Outline 목록이 너무 길어 중단함")

    # --- 메서드 ---

    def auth_info(self) -> dict[str, Any]:
        return self.call("auth.info")

    def find_collection(self, name_or_id: str) -> tuple[str, str]:
        """이름 또는 id로 컬렉션을 찾아 `(id, 이름)`을 돌려준다. 없거나 이름이 겹치면 오류."""
        wanted = name_or_id.strip()
        found = [
            c
            for c in self._pages("collections.list", {})
            if isinstance(c, dict) and wanted in (c.get("id"), c.get("name"))
        ]
        if not found:
            raise OutlineError(f"Outline 컬렉션 없음: {wanted}")
        if len(found) > 1:
            raise OutlineError(f"Outline 컬렉션 이름이 겹침: {wanted}")
        collection_id = found[0].get("id")
        if not isinstance(collection_id, str) or not collection_id:
            raise OutlineError("Outline 컬렉션 응답 형식 오류")
        return collection_id, str(found[0].get("name", ""))

    def list_documents(self, collection_id: str) -> list[OutlineDoc]:
        return [_doc(item) for item in self._pages("documents.list", {"collectionId": collection_id})]

    def get_document(self, doc_ref: str) -> OutlineDoc:
        reply = self.call("documents.info", {"id": doc_ref})
        return _doc(reply.get("data"))

    def create_document(self, collection_id: str, title: str, text: str, parent_id: str = "") -> OutlineDoc:
        body: dict[str, Any] = {"collectionId": collection_id, "title": title, "text": text, "publish": True}
        if parent_id:
            body["parentDocumentId"] = parent_id
        return _doc(self.call("documents.create", body, write=True).get("data"))

    def update_document(self, doc_id: str, text: str, last_revision: int) -> OutlineDoc:
        body = {"id": doc_id, "text": text, "lastRevision": last_revision}
        return _doc(self.call("documents.update", body, write=True).get("data"))

    def create_comment(self, document_id: str, text: str) -> None:
        """위치 없는 텍스트 댓글. `anchorText`·`anchorNodeId`는 문서 본문과 버전을 바꾸므로 쓰지 않는다."""
        self.call("comments.create", {"documentId": document_id, "text": text}, write=True)

    def list_comments(self, document_id: str) -> list[OutlineComment]:
        comments = []
        for item in self._pages("comments.list", {"documentId": document_id}):
            if isinstance(item, dict):
                comments.append(OutlineComment(str(item.get("id", "")), _prosemirror_text(item.get("data"))))
        return comments
