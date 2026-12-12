"""`ledger doc` 명령: Outline 문서 목록·조회·초기화·생성·수정·고정·반영 기록."""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, TextIO

from ledger.adapters import WorkTracker
from ledger.errors import FlowError
from ledger.factory import make_outline
from ledger.outline import OutlineDoc
from ledger.outline_documents import (
    DEFAULT_VERIFY_DELAY,
    KIND_HOME,
    TOP_KINDS,
    OutlineDocuments,
    top_kind,
)
from ledger.settings import RepoSettings, ResolvedRepo
from ledger.work import short_host

DOC_COMMAND = "doc"
_REF_RE = re.compile(r"[A-Za-z0-9_-]{1,80}")


def add_doc_parser(sub: argparse._SubParsersAction[Any], repo_parent: argparse.ArgumentParser) -> None:
    parser = sub.add_parser("doc", parents=[repo_parent], help="Outline 문서 작업")
    doc_sub = parser.add_subparsers(dest="doc_command", required=True)

    doc_sub.add_parser("list", parents=[repo_parent], help="컬렉션 문서 목록")

    get = doc_sub.add_parser("get", parents=[repo_parent], help="본문과 revision·sha256 조회")
    get.add_argument("ref", help="문서 urlId(또는 slug-urlId, UUID)")
    get.add_argument("--out", dest="out_file", default=None, help="본문을 저장할 파일")

    doc_sub.add_parser("init", parents=[repo_parent], help="상위 문서 5개 확인·생성(멱등)")

    new = doc_sub.add_parser("new", parents=[repo_parent], help="상위 문서 아래에 새 문서 생성")
    new.add_argument("title", help="문서 제목")
    new.add_argument("--under", required=True, choices=TOP_KINDS, help="상위 문서 종류")
    new.add_argument("--kind", choices=tuple(KIND_HOME), default="", help="본문 틀")
    new.add_argument("--from", dest="from_file", default=None, help="본문 Markdown 파일(없으면 --kind 틀)")

    put = doc_sub.add_parser("put", parents=[repo_parent], help="본문 전체 교체")
    put.add_argument("ref", help="문서 urlId")
    put.add_argument("--from", required=True, dest="from_file", help="새 본문 Markdown 파일")
    put.add_argument("--revision", required=True, type=int, help="doc get으로 읽은 revision")
    put.add_argument("--expect-sha", required=True, dest="expect_sha", help="doc get으로 읽은 sha256(앞 12자 이상)")
    put.add_argument("--work", default=None, help="Plane 작업 코드(지정하면 [진행] 기록)")

    freeze = doc_sub.add_parser("freeze", parents=[repo_parent], help="문서 버전을 작업에 고정")
    freeze.add_argument("ref", help="문서 urlId")
    freeze.add_argument("--work", required=True, help="Plane 작업 코드")
    freeze.add_argument("--expect-sha", required=True, dest="expect_sha", help="고정할 본문의 sha256(앞 12자 이상)")
    freeze.add_argument(
        "--verify-delay", type=int, default=DEFAULT_VERIFY_DELAY, dest="verify_delay", help="지연 재읽기 초(0이면 생략)"
    )

    stamp = doc_sub.add_parser("stamp", parents=[repo_parent], help="병합 커밋 해시를 문서 댓글로 기록")
    stamp.add_argument("ref", help="문서 urlId")
    stamp.add_argument("--commit", required=True, help="기본 브랜치 병합 커밋 해시")
    stamp.add_argument("--work", required=True, help="작업 코드")


def _ref(value: str) -> str:
    if not _REF_RE.fullmatch(value):
        raise FlowError("문서 식별자 형식 오류: urlId(또는 slug-urlId, UUID)를 넣으세요")
    return value


def _describe(doc: OutlineDoc) -> str:
    return f"urlId={doc.url_id} revision={doc.revision} sha256={doc.sha256} title={doc.title}"


def run_doc(
    args: argparse.Namespace,
    settings: RepoSettings,
    env: Mapping[str, str],
    tracker_factory: Callable[[], WorkTracker],
    *,
    out: TextIO,
    err: TextIO,
    documents: Optional[OutlineDocuments] = None,
) -> int:
    config_error = settings.repo.config_error if isinstance(settings.repo, ResolvedRepo) else None
    if config_error is not None:  # 기본 프로필에서 삼켜진 ledger.yml 원래 오류를 그대로 보인다
        raise ValueError(config_error)
    if settings.docs != "outline":
        raise FlowError("docs: outline 설정이 필요함 (.ledger/ledger.yml의 docs·outline.collection)")
    docs = documents if documents is not None else make_outline(settings, env)
    command: str = args.doc_command

    def say(message: str) -> None:
        print(message, file=out)

    if command == "list":
        everything = docs.list_docs()
        kinds = {d.id: top_kind(d) for d in everything}
        say("urlId | revision | 수정 | 위치 | 제목")
        for doc in sorted(everything, key=lambda d: (d.parent_id != "", d.parent_id, d.title)):
            home = top_kind(doc) or kinds.get(doc.parent_id) or "-"
            say(f"{doc.url_id} | {doc.revision} | {doc.updated_at} | {home} | {doc.title}")
        return 0

    if command == "init":
        for row in docs.init():
            say(f"{'생성' if row.created else '있음'}: {row.kind} {row.doc.url_id} {row.doc.title}")
        return 0

    if command == "new":
        body = Path(args.from_file).read_text(encoding="utf-8") if args.from_file else None
        doc = docs.new(args.title, args.under, args.kind, body)
        say(f"생성: {_describe(doc)}")
        return 0

    ref = _ref(args.ref)
    if command == "get":
        doc = docs.get(ref)
        say(_describe(doc))
        if args.out_file:
            with open(
                args.out_file, "w", encoding="utf-8", newline="\n"
            ) as stream:  # Path.write_text의 newline은 3.10부터
                stream.write(doc.text)
            say(f"본문 저장: {args.out_file}")
        else:
            say("----- 본문 -----")
            say(doc.text)
        return 0

    if command == "put":
        text = Path(args.from_file).read_text(encoding="utf-8")
        result = docs.put(ref, text, args.revision, args.expect_sha)
        for warning in result.warnings:
            print(f"경고: {warning}", file=err)
        say(f"저장: {_describe(result.doc)}")
        if args.work:
            docs.heartbeat(tracker_factory(), args.work, result.doc, short_host())
            say(f"[진행] 기록: {args.work}")
        return 0

    if command == "freeze":
        if args.verify_delay < 0:
            raise FlowError("--verify-delay는 0 이상이어야 함")
        doc, written = docs.freeze(tracker_factory(), ref, args.work, args.expect_sha, args.verify_delay)
        say(
            f"{'고정' if written else '이미 고정됨'}: {args.work} ← {doc.url_id}@{doc.revision} sha256={doc.sha256[:12]}"
        )
        return 0

    if command == "stamp":
        doc, written = docs.stamp(ref, args.commit, args.work)
        say(
            f"{'반영 기록' if written else '이미 기록됨'}: {doc.url_id}@{doc.revision} {args.commit.strip().lower()[:7]} {args.work}"
        )
        return 0

    raise FlowError(f"지원하지 않는 doc 명령: {command}")
