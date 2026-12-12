"""Outline 문서 구조(저장소당 컬렉션 1개, 상위 문서 5개)와 문서 작업.

상위 문서는 제목이 아니라 본문 끝의 숨은 표지 `<!-- ledger-kind:<종류> -->`로 찾는다(제목을 바꿔도 유지).
상위 문서의 `uuid`는 설정에 적지 않고 매번 컬렉션 목록에서 찾는다.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from ledger.adapters import WorkTracker
from ledger.documents import PlanDoc, Section
from ledger.errors import FlowError, OutlineConflict, OutlineError, SecretFound
from ledger.outline import OutlineClient, OutlineDoc, normalize_text, text_sha256
from ledger.secrets import find_secrets

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates" / "outline"

# 상위 문서 종류와 제목. `--under` 값이 곧 종류다.
TOP_TITLES: dict[str, str] = {"plan": "기획", "design": "설계", "ops": "운영", "knowledge": "지식", "standard": "기준"}
TOP_KINDS = tuple(TOP_TITLES)
_TOP_INTRO: dict[str, str] = {
    "plan": "PRD 1~9를 담는 문서 모음.",
    "design": "구조 지도·용어집·구현 1~6 설계 문서 모음.",
    "ops": "단계별 범위·유지보수·배포 문서 모음.",
    "knowledge": "결정·사실·알려진 함정 문서 모음.",
    "standard": "태그별 체크리스트 문서 모음.",
}
# 틀 이름 → 권장 상위 문서(안내용. 강제하지 않는다)
KIND_HOME: dict[str, str] = {
    "prd": "plan",
    "structure": "design",
    "glossary": "design",
    "data": "design",
    "function": "design",
    "contract": "design",
    "screen": "design",
    "logging": "design",
    "notify": "design",
    "security": "design",
    "scope": "ops",
    "maintenance": "ops",
    "deploy": "ops",
    "decision": "knowledge",
    "fact": "knowledge",
    "pitfall": "knowledge",
    "checklist": "standard",
}
_MARKER_RE = re.compile(r"<!--\s*ledger-kind:(plan|design|ops|knowledge|standard)\s*-->\s*\Z")
_SHA_RE = re.compile(r"[0-9a-f]{12,64}")
_COMMIT_RE = re.compile(r"[0-9a-f]{7,40}")
_CODE_RE = re.compile(r"[A-Za-z0-9]+-[0-9]+")
_SHRINK_WARN = 0.8
DEFAULT_VERIFY_DELAY = 15


def marker(kind: str) -> str:
    return f"<!-- ledger-kind:{kind} -->"


def text_kind(text: str) -> Optional[str]:
    """본문 끝 표지가 가리키는 상위 문서 종류. 표지가 없으면 `None`."""
    found = _MARKER_RE.search(text.rstrip())
    return found.group(1) if found else None


def top_kind(doc: OutlineDoc) -> Optional[str]:
    return text_kind(doc.text)


def _require_clean(text: str) -> None:
    found = find_secrets(text)
    if found:
        raise SecretFound(f"비밀값 감지: {', '.join(found)}")


def _check_sha(expected: str, actual_full: str) -> None:
    """`expected`는 12자 이상 64자 이하 16진수 접두어. 다르면 `OutlineConflict`."""
    expected = expected.strip().lower()
    if not _SHA_RE.fullmatch(expected):
        raise FlowError("--expect-sha는 12~64자 16진수(sha256 앞부분)여야 함")
    if not actual_full.startswith(expected):
        raise OutlineConflict("기대한 sha256과 현재 본문이 다름. 다시 읽은 뒤 작업하세요")


def read_template(kind: str) -> str:
    if kind not in KIND_HOME:
        raise FlowError(f"알 수 없는 틀: {kind} ({', '.join(KIND_HOME)})")
    return (TEMPLATES_DIR / f"{kind}.md").read_text(encoding="utf-8")


@dataclass(frozen=True)
class PutResult:
    doc: OutlineDoc
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class InitRow:
    kind: str
    doc: OutlineDoc
    created: bool


class OutlineDocuments:
    """`DocumentStore` 구현이자 `ledger doc` 명령의 본체."""

    display_name = "Outline"

    def __init__(
        self,
        client: OutlineClient,
        collection: str,
        *,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._client = client
        self._collection = collection
        self._sleep = sleep
        self._collection_id = ""

    # --- 컬렉션·상위 문서 ---

    def collection_id(self) -> str:
        if not self._collection_id:
            if not self._collection.strip():
                raise FlowError("outline.collection 설정 없음")
            self._collection_id = self._client.find_collection(self._collection)[0]
        return self._collection_id

    def list_docs(self) -> list[OutlineDoc]:
        return self._client.list_documents(self.collection_id())

    @staticmethod
    def _tops(docs: list[OutlineDoc]) -> dict[str, list[OutlineDoc]]:
        tops: dict[str, list[OutlineDoc]] = {}
        for doc in docs:
            kind = top_kind(doc)
            if kind is not None:
                tops.setdefault(kind, []).append(doc)
        return tops

    @staticmethod
    def _one(kind: str, found: list[OutlineDoc]) -> Optional[OutlineDoc]:
        if len(found) > 1:
            raise OutlineError(f"상위 문서 표지가 겹침: {kind} ({', '.join(d.url_id for d in found)})")
        return found[0] if found else None

    def init(self) -> list[InitRow]:
        """없는 상위 문서만 만든다. 이미 있으면(제목이 바뀌었어도) 그대로 둔다."""
        collection_id = self.collection_id()
        tops = self._tops(self._client.list_documents(collection_id))
        rows = []
        for kind in TOP_KINDS:
            existing = self._one(kind, tops.get(kind, []))
            if existing is not None:
                rows.append(InitRow(kind, existing, False))
                continue
            text = f"{_TOP_INTRO[kind]}\n\n{marker(kind)}"
            rows.append(InitRow(kind, self._client.create_document(collection_id, TOP_TITLES[kind], text), True))
        return rows

    # --- 문서 ---

    def new(self, title: str, under: str, kind: str = "", body: Optional[str] = None) -> OutlineDoc:
        if under not in TOP_KINDS:
            raise FlowError(f"--under는 {'|'.join(TOP_KINDS)} 중 하나여야 함")
        if not title.strip() or "\n" in title:
            raise FlowError("제목은 한 줄이어야 함")
        if kind and kind not in KIND_HOME:
            raise FlowError(f"알 수 없는 틀: {kind} ({', '.join(KIND_HOME)})")
        text = body if body is not None else (read_template(kind) if kind else "")
        _require_clean(f"{title}\n{text}")
        if text_kind(text) is not None:
            raise FlowError("본문 끝에 상위 문서 표지(ledger-kind)를 넣을 수 없음")
        collection_id = self.collection_id()
        tops = self._tops(self._client.list_documents(collection_id))
        parent = self._one(under, tops.get(under, []))
        if parent is None:
            raise FlowError(f"상위 문서 없음: {under}. 먼저 `ledger doc init`을 실행하세요")
        return self._client.create_document(collection_id, title.strip(), text, parent.id)

    def get(self, doc_ref: str) -> OutlineDoc:
        return self._client.get_document(doc_ref)

    def put(self, doc_ref: str, text: str, revision: int, expect_sha: str) -> PutResult:
        _require_clean(text)
        current = self._client.get_document(doc_ref)
        _check_sha(expect_sha, current.sha256)
        if top_kind(current) is not None and text_kind(text) != top_kind(current):
            raise FlowError("상위 문서의 표지(ledger-kind)를 지우거나 바꿀 수 없음")
        if top_kind(current) is None and text_kind(text) is not None:
            raise FlowError("본문 끝에 상위 문서 표지(ledger-kind)를 넣을 수 없음")
        saved = self._client.update_document(current.id, text, revision)
        reread = self._client.get_document(current.id)
        if reread.sha256 != saved.sha256:  # 리비전·공백과 무관하게, 저장 직후 본문이 바뀌었다
            raise OutlineConflict(
                f"저장 직후 본문이 다른 곳에서 바뀜(저장 버전 {saved.revision} → 현재 {reread.revision}, "
                f"sha256 {reread.sha256[:12]}). 다른 편집기가 덮어썼을 수 있으니 `ledger doc get`으로 확인하세요"
            )
        warnings = []
        if saved.sha256 != text_sha256(text):
            warnings.append(
                f"서버가 본문 서식을 다시 정리해 저장함. 이후에는 `doc get`으로 읽은 sha256({reread.sha256[:12]})을 쓰세요"
            )
        before = len(normalize_text(current.text))
        after = len(normalize_text(reread.text))
        if before and after <= before * _SHRINK_WARN:
            warnings.append(f"본문 길이가 20% 이상 줄었음 ({before}자 → {after}자)")
        return PutResult(reread, tuple(warnings))

    def freeze(
        self,
        tracker: WorkTracker,
        doc_ref: str,
        work_code: str,
        expect_sha: str,
        verify_delay: int = DEFAULT_VERIFY_DELAY,
    ) -> tuple[OutlineDoc, bool]:
        """고정 기록을 남긴다. 반환은 (문서, 새로 기록했는지). 같은 기록이 있으면 다시 쓰지 않는다."""
        doc = self._client.get_document(doc_ref)
        _check_sha(expect_sha, doc.sha256)
        if verify_delay > 0:
            self._sleep(verify_delay)
            later = self._client.get_document(doc.id)
            if later.sha256 != doc.sha256:
                raise OutlineConflict("지연 재읽기에서 본문이 바뀐 것을 확인함. 다른 편집기가 덮어썼을 수 있음")
            doc = later  # 본문이 같고 revision만 오른 경우(제목 변경 등)는 최신 revision으로 기록한다
        line = f"[문서] {doc.url_id}@{doc.revision} id={doc.id} sha256={doc.sha256[:12]}"
        item = tracker.find_item(work_code)
        for comment in tracker.list_comments(item):
            if next((ln.strip() for ln in comment.lines if ln.strip()), "") == line:
                return doc, False
        _require_clean(line)
        tracker.add_comment(item, (line,))
        return doc, True

    def heartbeat(self, tracker: WorkTracker, work_code: str, doc: OutlineDoc, host: str) -> None:
        """`doc put --work`가 남기는 `[진행]`. 점유 연장은 `work`가 이 기록을 읽을 때 적용된다."""
        item = tracker.find_item(work_code)
        line = f"[진행] {host} 문서 수정 {doc.url_id}@{doc.revision}"
        _require_clean(line)
        tracker.add_comment(item, (line,))

    def stamp(self, doc_ref: str, commit: str, work_code: str) -> tuple[OutlineDoc, bool]:
        """병합 커밋 해시를 위치 없는 텍스트 댓글로 남긴다. 같은 커밋·작업 기록이 있으면 다시 쓰지 않는다."""
        sha = commit.strip().lower()
        if not _COMMIT_RE.fullmatch(sha):
            raise FlowError("--commit은 7~40자 16진수여야 함")
        if not _CODE_RE.fullmatch(work_code):
            raise FlowError("--work는 작업 코드여야 함 (예: FL-12)")
        doc = self._client.get_document(doc_ref)
        head = f"[반영] {sha[:7]} {work_code} ("
        for comment in self._client.list_comments(doc.id):
            if comment.text.strip().startswith(head):
                return doc, False
        text = f"{head}{doc.url_id}@{doc.revision})"
        _require_clean(text)
        self._client.create_comment(doc.id, text)
        return doc, True

    # --- DocumentStore (문서 하나 = 컨테이너 하나, 컨테이너 이름 = urlId) ---

    def get_container(self, project_key: str, container: str) -> Optional[PlanDoc]:
        try:
            return _plan_doc(self._client.get_document(container))
        except OutlineError as exc:
            if "HTTP 404" in str(exc):
                return None
            raise

    def require_container(self, project_key: str, container: str) -> PlanDoc:
        doc = self.get_container(project_key, container)
        if doc is None:
            raise FlowError(f"Outline 문서 없음: {container}")
        return doc

    def replace_section(self, doc: PlanDoc, key: str, source: str) -> PlanDoc:
        sections = _split(doc.raw)
        if key not in sections:
            raise KeyError(key)
        start, end = sections[key]
        return self._update(doc, doc.raw[:start] + source + doc.raw[end:])

    def append_section(self, doc: PlanDoc, heading: str, source: str) -> PlanDoc:
        base = doc.raw.rstrip("\n")
        return self._update(doc, f"{base}\n\n## {heading}\n{source}\n")

    def history_ref(self, project_key: str, doc: PlanDoc) -> str:
        return f"outline:{doc.number}@{doc.revision}"

    def _update(self, doc: PlanDoc, text: str) -> PlanDoc:
        _require_clean(text)
        saved = self._client.update_document(doc.item_id, text, int(doc.revision))
        return _plan_doc(saved)


_H2_RE = re.compile(r"^##[ \t]+([^\r\n]+)$", re.MULTILINE)


def _split(text: str) -> dict[str, tuple[int, int]]:
    """절 제목(`## ...`)별 본문 범위. 키는 제목 글이다."""
    matches = list(_H2_RE.finditer(text))
    ranges: dict[str, tuple[int, int]] = {}
    for idx, match in enumerate(matches):
        start = match.end() + (1 if text[match.end() : match.end() + 1] == "\n" else 0)
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        ranges[match.group(1).strip()] = (start, end)
    return ranges


def _plan_doc(doc: OutlineDoc) -> PlanDoc:
    sections = tuple(
        Section(key, key, doc.text[start:end], doc.text[start:end].strip(), (), (), ())
        for key, (start, end) in _split(doc.text).items()
    )
    return PlanDoc(doc.id, doc.collection_id, doc.url_id, str(doc.revision), doc.text, sections)


__all__ = ["OutlineDocuments", "PutResult", "InitRow", "TOP_KINDS", "KIND_HOME", "text_sha256"]
