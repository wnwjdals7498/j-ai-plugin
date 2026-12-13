"""PM 도구와 포지를 서비스 종류와 무관하게 다루는 연결 규격."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any, Callable, Literal, Optional, Protocol

from ledger.worklog import Entry, RemoteEntry

_FRACTION_RE = re.compile(r"(?<=:\d{2})\.\d+")

COMMIT_PAGE_SIZE = 50
# 쪽당 50건 × 40쪽 = 커밋 2000건. 넘으면 결과를 잘림(truncated)으로 표시한다.
DEFAULT_MAX_COMMIT_PAGES = 40


class WorklogStore(Protocol):
    @property
    def calls(self) -> int: ...

    def ensure_project(self) -> str: ...
    def ensure_month_item(self, month: str) -> str: ...
    def post_entry(self, entry: Entry) -> str: ...
    def list_entries(self, from_: date, to: date, user: Optional[str] = None) -> list[RemoteEntry]: ...
    def current_user(self) -> str: ...


@dataclass(frozen=True)
class RepoInfo:
    full_name: str
    default_branch: str
    html_url: str


@dataclass(frozen=True)
class IssueInfo:
    number: int
    title: str
    labels: tuple[str, ...]
    created_at: str


@dataclass(frozen=True)
class PullInfo:
    number: int
    title: str
    draft: bool
    created_at: str
    body: str = ""


@dataclass(frozen=True)
class CommitInfo:
    """기본 브랜치 커밋 한 건. 작성자 이메일은 담지 않는다.

    authored_at은 UTC `YYYY-MM-DDTHH:MM:SSZ`, parents는 부모 커밋 sha 목록이다.
    """

    sha: str
    message: str
    author: str
    authored_at: str
    parents: tuple[str, ...]
    url: str


@dataclass(frozen=True)
class CommitList:
    """커밋 목록 조회 결과. commits는 최신 커밋이 앞이다.

    since_found: since_sha를 만나 그 앞에서 멈췄다(since_sha 자신은 담지 않는다).
    truncated: 쪽 수 상한에 닿아 더 오래된 커밋을 읽지 못했다. since_sha를 만났으면 항상 False다.
    """

    commits: tuple[CommitInfo, ...] = ()
    since_found: bool = False
    truncated: bool = False


@dataclass(frozen=True)
class RunInfo:
    """실행 정보의 공통 의미.

    status가 completed면 끝난 실행이다. conclusion은 끝났을 때의 결과이며 failure만 실패다.
    event가 push면 브랜치 push이고, 브랜치 실행의 ref는 refs/heads/<브랜치>다.
    workflow는 같은 대상의 최신 실행을 고르는 묶음 키다.
    pull_numbers는 속한 열린 PR·MR 번호이며 PullInfo.number와 같은 체계다.
    run_number가 클수록 새 실행이다.
    """

    run_id: int
    run_number: int
    event: str
    status: str
    conclusion: str
    workflow: str
    ref: str
    head_sha: str
    pull_numbers: tuple[int, ...]
    started_at: str


@dataclass(frozen=True)
class ProjectInfo:
    id: str
    identifier: str
    name: str


MIGRATION_SOURCE = "forge-ledger-pmt"
StateKind = Literal["backlog", "unstarted", "started", "completed", "canceled"]


@dataclass(frozen=True)
class Marker:
    source: str
    key: str


@dataclass(frozen=True)
class ItemRef:
    id: str
    project_id: str
    code: str
    title: str
    state_id: str
    assignee_ids: tuple[str, ...]
    revision: str
    handle: object = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class StateRef:
    id: str
    kind: StateKind


@dataclass(frozen=True)
class Blocker:
    ref: str
    state: Optional[StateKind]


@dataclass(frozen=True)
class ActiveItem:
    ref: ItemRef
    kind: Literal["started", "unstarted"]
    labels: tuple[str, ...]
    has_children: bool
    blockers: Optional[tuple[Blocker, ...]]
    priority: str = "none"  # urgent | high | medium | low | none


@dataclass(frozen=True)
class Comment:
    id: str
    author_id: str
    created_at: str
    lines: tuple[str, ...]


@dataclass(frozen=True)
class ItemChange:
    state: StateRef
    add_labels: tuple[str, ...] = ()
    remove_labels: tuple[str, ...] = ()
    assignee_ids: Optional[tuple[str, ...]] = None


@dataclass(frozen=True)
class CycleInfo:
    id: str
    name: str
    start_date: str
    end_date: str
    total_issues: int
    completed_issues: int


class ForgeAdapter(Protocol):
    """코드 저장소 서비스 읽기 규격."""

    calls: int

    def whoami(self) -> str: ...

    def get_repo(self, owner: str, name: str) -> RepoInfo: ...

    def list_open_issues(self, owner: str, name: str) -> list[IssueInfo]: ...

    def list_open_pulls(self, owner: str, name: str) -> list[PullInfo]: ...

    def list_runs(self, owner: str, name: str, limit: int = 50) -> list[RunInfo]: ...

    def list_default_branch_commits(
        self, owner: str, name: str, since_sha: str = "", max_pages: int = DEFAULT_MAX_COMMIT_PAGES
    ) -> CommitList:
        """기본 브랜치 커밋을 최신 순으로 쪽마다 읽는다. since_sha를 만나면 그 앞에서 멈춘다."""
        ...

    def get_commit(self, owner: str, name: str, sha: str) -> CommitInfo: ...


class PmAdapter(Protocol):
    """작업 관리 도구 읽기 규격."""

    calls: int

    def whoami(self) -> str: ...

    def list_project_infos(self) -> list[ProjectInfo]: ...

    def current_cycle(self, project_id: str) -> Optional[CycleInfo]: ...

    # 작업 항목 수집(허브 4단계). 목록·상태·라벨은 프로젝트마다 한 번, 관계·댓글은 항목마다 1회 호출이다.
    def list_items(self, project_id: str) -> list[dict[str, Any]]: ...

    def list_states(self, project_id: str) -> list[dict[str, Any]]: ...

    def list_labels(self, project_id: str) -> list[dict[str, Any]]: ...

    def list_relations(self, project_id: str, item_id: str) -> dict[str, Any]: ...

    def list_comments(self, project_id: str, item_id: str) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class DocSummary:
    """문서 목록의 한 줄. doc_id는 문서 서비스가 정한 짧은 고정 ID(Outline의 urlId)다."""

    doc_id: str
    uuid: str
    title: str
    revision: int
    updated_at: str


@dataclass(frozen=True)
class DocDetail:
    doc_id: str
    uuid: str
    title: str
    revision: int
    updated_at: str
    text: str


class DocHubSource(Protocol):
    """허브가 문서 서비스 메타데이터를 읽는 규격(읽기 전용)."""

    calls: int

    def find_collection(self, name_or_id: str) -> tuple[str, str]:
        """컬렉션 이름 또는 id로 `(id, 이름)`을 찾는다."""
        ...

    def list_documents(self, collection_id: str) -> list[DocSummary]: ...

    def get_document(self, doc_id: str) -> DocDetail: ...


class WorkTracker(Protocol):
    """도구 중립 작업 항목 읽기와 쓰기 규격."""

    display_name: str
    checks_revision: bool

    def current_user_id(self) -> str: ...
    def find_item(self, code: str) -> ItemRef: ...
    def reload(self, item: ItemRef) -> ItemRef: ...
    def find_project(self, key: str) -> Optional[ProjectInfo]: ...
    def list_active_items(self, project: ProjectInfo) -> list[ActiveItem]: ...
    def list_comments(self, item: ItemRef) -> list[Comment]: ...
    def add_comment(self, item: ItemRef, lines: Sequence[str]) -> str: ...
    def resolve_state(self, project_id: str, kind: StateKind) -> StateRef: ...
    def apply_change(self, item: ItemRef, change: ItemChange) -> None: ...
    def relation_blockers(self, item: ItemRef) -> tuple[Blocker, ...]:
        """관계 API가 알려 주는 선행 작업. 한 항목마다 서버를 1회 부르므로 단일 작업에만 쓴다.

        관계를 지원하지 않거나 조회에 실패하면 빈 튜플이다(본문의 `차단:` 줄만으로 판정한다).
        """
        ...

    def item_blockers(self, item: ItemRef) -> Optional[tuple[Blocker, ...]]:
        """본문의 `차단:` 줄과 관계 API의 선행을 합친 한 항목의 선행. 둘 다 정보가 없으면 `None`이다."""
        ...


class DocWatch(Protocol):
    """작업에 고정된 문서의 현재 버전을 읽는 규격(읽기 전용). 실패하면 `ServiceError`다."""

    def latest(self, doc_id: str) -> tuple[int, str]:
        """문서의 최신 (revision, 정규화 sha256 전체)."""
        ...

    def has_stamp(self, doc_id: str, commit: str, work_code: str) -> bool:
        """문서에 이 커밋·작업의 `[반영]` 기록이 있는가."""
        ...


def is_valid_commit_ref(sha: str) -> bool:
    """커밋 조회 경로에 넣을 수 있는 값인가. 빈 값과 `.`·`..`은 경로가 달라지므로 거부한다."""
    return bool(sha.strip()) and sha not in (".", "..")


def walk_commit_pages(
    fetch_page: Callable[[int], tuple[list[CommitInfo], bool]], since_sha: str, max_pages: int
) -> CommitList:
    """쪽 번호(1부터)로 한 쪽씩 읽어 CommitList를 만든다.

    fetch_page(page)는 그 쪽의 커밋과 "다음 쪽이 더 있는가"를 돌려준다.
    max_pages가 0 이하이면 fetch_page를 부르지 않고 잘림으로 돌려준다.
    빈 쪽을 만나면 더 있다고 해도 끝으로 본다. 쪽이 밀려 같은 sha가 다시 나오면 한 번만 담는다.
    """
    if max_pages <= 0:
        return CommitList(truncated=True)
    commits: list[CommitInfo] = []
    seen: set[str] = set()
    for page in range(1, max_pages + 1):
        batch, has_more = fetch_page(page)
        if not batch:
            return CommitList(tuple(commits))
        for commit in batch:
            if since_sha and commit.sha == since_sha:
                return CommitList(tuple(commits), since_found=True)
            if commit.sha not in seen:
                seen.add(commit.sha)
                commits.append(commit)
        if not has_more:
            return CommitList(tuple(commits))
    return CommitList(tuple(commits), truncated=True)


def parse_run_path(path: str) -> tuple[str, str]:
    """`<워크플로 파일>@<ref>`를 첫 `@`에서 나눈다. `@`이 없으면 ref는 빈 문자열이다."""
    workflow, _, ref = path.partition("@")
    return workflow, ref


def to_utc_iso(value: str) -> str:
    """오프셋이 있는 ISO 8601 시각을 UTC `YYYY-MM-DDTHH:MM:SSZ`로 바꾼다.

    빈 문자열은 그대로 돌려준다. 해석할 수 없거나 오프셋이 없으면 `ValueError`다.
    """
    if not value:
        return ""
    # 소수 초는 버린다. Python 3.9의 fromisoformat은 `Z`와 3·6자리가 아닌 소수 초를 읽지 못한다.
    text = _FRACTION_RE.sub("", value)
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        raise ValueError(f"오프셋 없는 시각: {value}")
    try:
        utc = parsed.astimezone(timezone.utc)
    except OverflowError:
        raise ValueError(f"범위를 벗어난 시각: {value}") from None
    return utc.replace(tzinfo=None).isoformat(timespec="seconds") + "Z"
