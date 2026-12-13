"""작업 이어받기: 착수·인계·검증·종료를 작업 항목의 상태와 댓글로 남긴다.

PM 도구는 `adapters.WorkTracker` 규격으로만 다룬다. 댓글 첫 줄이 기록의 형식이고, 점유 여부는 댓글에서 읽는다.
"""

from __future__ import annotations

import re
import socket
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Mapping, Optional, Union, cast

from ledger.adapters import (
    ActiveItem,
    Blocker,
    Comment,
    DocWatch,
    ItemChange,
    ItemRef,
    ProjectInfo,
    StateKind,
    WorkTracker,
)
from ledger.errors import ServiceError, WorkError as WorkError
from ledger.flows import Repo
from ledger.migrate import parse_comment_time
from ledger.records import RecordStore, RepoLedgerStore, _line as _line, require_clean as require_clean
from ledger.statusmap import STATUS_MAP

CLAIM_STALE_MINUTES = 30
NOTE_MAX_CHARS = 400
_STALE_AFTER = timedelta(minutes=CLAIM_STALE_MINUTES)
# 종료 방식 → (원천 상태, 함께 있어야 하는 값). 값 이름은 `[종료]` 줄의 표시 이름이기도 하다.
_END_MODES: dict[str, tuple[str, tuple[str, ...]]] = {
    "done": ("Done", ("result",)),
    "pause": ("Paused", ()),
    "fail": ("Failed", ("cause", "fix")),
    "skip": ("Skipped", ("reason",)),
}
_STATUS_LABELS = frozenset(label for _, label in STATUS_MAP.values() if label)
# `[진행]`은 `doc put --work`가 남기는 문서 수정 하트비트다. 점유를 늘리지만 `[인계]`를 가리지 않는다.
_RECORD_RE = re.compile(r"\[(착수 취소|착수|인계|진행|검증|종료)\] (.*)")
# `doc freeze`가 남기는 `[문서] <urlId>@<revision> id=<uuid> sha256=<12자>`. 점유·종료 판정과 무관해 따로 읽는다.
_DOC_PIN_RE = re.compile(r"\[문서\] ([A-Za-z0-9]{10,15})@([1-9][0-9]*) id=\S+ sha256=([0-9a-f]{12})")
# `next`가 관계 API를 부르는 최대 후보 수. 항목마다 서버를 1회 부르므로 위에서부터 이 수만큼만 확인한다.
RELATION_LOOKUPS = 3
_PRIORITY_RANK = {"urgent": 0, "high": 1, "medium": 2, "low": 3}
_VERIFY_HEAD_RE = re.compile(r"head=([0-9a-f]+) ")
# `[착수 취소]`와 `[종료]` 첫 줄 끝에 붙는, 대상 착수 댓글의 id
_REF_RE = re.compile(r" ref=(\S+)$")


@dataclass(frozen=True)
class _Record:
    """작업 댓글 하나. `at`은 서버가 정한 작성 시각이라 컴퓨터마다 시계가 달라도 순서가 같다."""

    kind: str  # 착수 | 착수 취소 | 인계 | 진행 | 검증 | 종료
    detail: str  # 첫 줄에서 `[종류] ` 뒤의 글
    at: datetime
    comment_id: str
    actor: str  # 작성한 사용자 id

    @property
    def host(self) -> str:
        """`착수` 줄의 `<host> <시각>`에서 host."""
        return self.detail.rsplit(" ", 1)[0]

    @property
    def mode(self) -> str:
        """`종료` 줄의 종료 방식."""
        return self.detail.split(" ", 1)[0]

    @property
    def ref(self) -> str:
        """가리키는 착수 댓글 id. 없으면 빈 문자열이다."""
        found = _REF_RE.search(self.detail)
        return found.group(1) if found else ""


# --- 댓글 읽기·쓰기 ---


def _records(t: WorkTracker, item: ItemRef) -> list[_Record]:
    """작업 댓글을 작성 시각순으로. 서버가 돌려주는 순서는 믿지 않는다."""
    return _records_of(t.list_comments(item))


def _records_of(comments: list[Comment]) -> list[_Record]:
    records = []
    for comment in comments:
        parsed = _RECORD_RE.fullmatch(next((line.strip() for line in comment.lines if line.strip()), ""))
        if parsed:
            records.append(
                _Record(
                    kind=parsed.group(1),
                    detail=parsed.group(2),
                    at=parse_comment_time(comment.created_at),
                    comment_id=comment.id,
                    actor=comment.author_id,
                )
            )
    return sorted(records, key=lambda r: (r.at, r.comment_id))


@dataclass(frozen=True)
class DocPin:
    """작업에 고정된 문서 판. `sha12`는 정규화 본문 sha256의 앞 12자다."""

    url_id: str
    revision: int
    sha12: str


def _pins(comments: list[Comment]) -> list[DocPin]:
    """`[문서]` 댓글에서 문서마다 가장 최근에 고정한 판. 서버가 돌려주는 순서는 믿지 않는다."""
    found: dict[str, tuple[tuple[datetime, str], DocPin]] = {}
    for comment in comments:
        parsed = _DOC_PIN_RE.fullmatch(next((line.strip() for line in comment.lines if line.strip()), ""))
        if parsed is None:
            continue
        order = (parse_comment_time(comment.created_at), comment.id)
        pin = DocPin(parsed.group(1), int(parsed.group(2)), parsed.group(3))
        if pin.url_id not in found or order >= found[pin.url_id][0]:
            found[pin.url_id] = (order, pin)
    return [pin for _, pin in found.values()]


def _changed_docs(docs: DocWatch, pins: list[DocPin]) -> tuple[dict[str, int], list[str]]:
    """고정 판보다 본문이 달라진 최신 문서 {urlId: 최신 revision}과 확인 실패 문서.

    최신 revision이 더 크고 본문 sha256도 다를 때만 바뀐 것이다. 제목 변경 등으로 revision만 오르면 본문이 같으므로
    "내용 변경 없음"으로 통과한다.
    """
    changed: dict[str, int] = {}
    failed: list[str] = []
    for pin in pins:
        try:
            revision, sha = docs.latest(pin.url_id)
        except ServiceError:
            failed.append(pin.url_id)
            continue
        if revision > pin.revision and not sha.startswith(pin.sha12):
            changed[pin.url_id] = revision
    return changed, failed


def _doc_warnings(docs: Optional[DocWatch], pins: list[DocPin]) -> tuple[list[str], frozenset[str]]:
    """D8: 고정한 문서 본문이 바뀌었으면 알린다. 막지는 않는다. 두 번째 값은 조회하지 못한 문서다."""
    if docs is None or not pins:
        return [], frozenset()
    changed, failed = _changed_docs(docs, pins)
    by_id = {pin.url_id: pin for pin in pins}
    lines = [
        f"경고: 고정 문서 변경됨: {url_id}@{by_id[url_id].revision} → 최신 @{revision}"
        for url_id, revision in changed.items()
    ]
    lines.extend(f"경고: 고정 문서를 확인하지 못함: {url_id}" for url_id in failed)
    return lines, frozenset(failed)


def _stamp_warnings(
    docs: Optional[DocWatch], pins: list[DocPin], head: str, code: str, skip: frozenset[str] = frozenset()
) -> list[str]:
    """10단계 `doc stamp`가 빠진 고정 문서를 알린다. 막지는 않는다. `skip`은 이미 조회에 실패한 문서다."""
    if docs is None or not pins or not head:
        return []
    lines = []
    for pin in pins:
        if pin.url_id in skip:
            continue
        try:
            stamped = docs.has_stamp(pin.url_id, head, code)
        except ServiceError:
            lines.append(f"경고: 문서 반영 기록을 확인하지 못함: {pin.url_id}")
            continue
        if not stamped:
            lines.append(
                f"경고: 문서 반영 기록 없음: {pin.url_id} — ledger doc stamp {pin.url_id} --commit {head[:7]} --work {code}"
            )
    return lines


def _with_warnings(message: str, warnings: list[str]) -> str:
    return "\n".join([message, *warnings])


def _unfinished(blockers: tuple[Blocker, ...]) -> list[Blocker]:
    return [b for b in blockers if b.state not in ("completed", "canceled")]


def _relation_blockers(t: WorkTracker, item: ItemRef) -> tuple[Blocker, ...]:
    """관계 API 선행. 옛 트래커 객체에 없으면 빈 튜플이다."""
    fetch = getattr(t, "relation_blockers", None)
    return cast(tuple[Blocker, ...], fetch(item)) if fetch is not None else ()


def _canceled(records: list[_Record]) -> set[str]:
    """`[착수 취소]`가 `ref=`로 가리키는 착수 댓글 id. 작성 시각이나 정렬 순서와 상관없다."""
    return {record.ref for record in records if record.kind == "착수 취소" and record.ref}


def _starts(records: list[_Record]) -> list[_Record]:
    """취소되지 않은 착수. 끝난 것도 포함한다."""
    canceled = _canceled(records)
    return [r for r in records if r.kind == "착수" and r.comment_id not in canceled]


def _active(records: list[_Record]) -> list[_Record]:
    """아직 유효한 착수·인계·검증. 취소됐거나 끝난 착수는 빼고, `[종료]`는 그 앞의 기록을 모두 끝낸다.

    `ref`로 가리킨 착수는 정렬 위치와 상관없이 빠진다. `ref`가 있는 `[종료]`와 작성 시각이 같은 다른 착수는
    앞뒤를 알 수 없으므로 남긴다. 다음 회차의 점유를 지우면 두 곳이 함께 착수할 수 있다.
    """
    finished = _canceled(records) | {r.ref for r in records if r.kind == "종료" and r.ref}
    active: list[_Record] = []
    for record in records:
        if record.kind == "종료":
            active = [r for r in active if record.ref and r.kind == "착수" and r.at == record.at]
        elif record.kind != "착수 취소" and record.comment_id not in finished:
            active.append(record)
    return active


def _post(t: WorkTracker, item: ItemRef, *lines: str) -> str:
    """줄마다 문단 하나인 댓글을 남기고 id를 돌려준다. 실패 후 재시도하면 댓글이 중복될 수 있다."""
    require_clean("\n".join(lines))
    return t.add_comment(item, lines)


def short_host() -> str:
    """이 컴퓨터의 짧은 이름. `.local` 같은 전체 이름은 내부 호스트 이름이라 기록에 남기지 않는다."""
    return socket.gethostname().split(".")[0]


# --- 착수 ---


def _minutes(since: datetime, now: datetime) -> int:
    return max(0, int((now - since).total_seconds() // 60))


def _require_free(item: ItemRef, records: list[_Record], me: str, now: datetime, take: bool) -> None:
    """다른 사람이 점유 중이면 거부한다. 마지막 기록이 오래됐으면 `take`일 때만 넘겨받는다."""
    assignees = item.assignee_ids
    if not assignees or me in assignees:
        return
    owner = ", ".join(assignees)
    active = _active(records)
    # 하트비트(`[진행]`·`[인계]`·`[검증]`)는 유효한 `[착수]`가 있을 때만 점유를 늘린다. `[종료]` 뒤에 남은
    # 하트비트만으로는 점유 중이 아니다.
    if not any(record.kind == "착수" for record in active):
        if any(record.kind == "종료" for record in records) or take:
            return
        raise WorkError(f"점유 중: {owner} 작업 기록 없음 (--take로 넘겨받을 수 있음)")
    last = active[-1].at
    message = f"점유 중: {owner} {_minutes(last, now)}분 전"
    if now - last <= _STALE_AFTER:
        raise WorkError(message)
    if not take:
        raise WorkError(f"{message} (--take로 넘겨받을 수 있음)")


def _earlier_start(records: list[_Record], mine_id: str, host: str) -> Optional[_Record]:
    """내 착수와 같거나 이른 시각이고 30분 안인, 아직 유효한 다른 host의 착수.

    같은 시각이면 어느 쪽이 먼저인지 알 수 없다(댓글 id 순서는 작성 순서가 아니다). 그때는 내가 진다.
    상대의 댓글이 없을 때 확인을 마친 쪽만 이기고, 둘 다 서로를 보면 둘 다 진다.
    """
    mine = next((record for record in records if record.comment_id == mine_id), None)
    if mine is None:
        raise WorkError("방금 남긴 착수 댓글을 다시 읽지 못함. 댓글을 확인한 뒤 다시 실행하세요")
    for record in _active([r for r in records if r is not mine]):
        if record.kind == "착수" and record.host != host and timedelta(0) <= mine.at - record.at <= _STALE_AFTER:
            return record
    return None


def _blocker_warnings(t: WorkTracker, item: ItemRef) -> list[str]:
    """착수한 작업의 선행(본문 `차단:` 줄 + 관계 API)이 끝나지 않았으면 알린다. 막지는 않는다."""
    fetch = getattr(t, "item_blockers", None)
    if fetch is None:
        return []
    try:
        blockers = fetch(item)
    except ServiceError:
        return ["경고: 선행 작업을 확인하지 못함"]
    pending = _unfinished(blockers or ())
    if not pending:
        return []
    names = ", ".join(f"{b.ref}({b.state or '상태 불명'})" for b in pending)
    return [f"경고: 선행 작업이 끝나지 않음: {names}"]


def start(t: WorkTracker, code: str, host: str, now: datetime, take: bool = False) -> str:
    """착수를 기록하고 담당자를 나로, 상태를 started로 바꾼다.

    착수 댓글을 먼저 남기고 다시 읽는다. 먼저 착수한 곳이 있으면 `[착수 취소]`를 남기고 실패한다.
    담당자·상태는 이 확인을 통과한 쪽만 바꾼다. 진 쪽이 옛 값으로 되돌리면 먼저 착수한 쪽의 담당까지 지울 수 있다.
    """
    host = _line("host", host)
    stamp = now.isoformat(timespec="seconds")
    item = t.find_item(code)
    me = t.current_user_id()
    _require_free(item, _records(t, item), me, now, take)
    state = t.resolve_state(item.project_id, cast(StateKind, STATUS_MAP["In Progress"][0]))

    mine_id = _post(t, item, f"[착수] {host} {stamp}")
    rival = _earlier_start(_records(t, item), mine_id, host)
    if rival is not None:
        _post(t, item, f"[착수 취소] {host} {stamp} ref={mine_id}")
        raise WorkError(f"착수 취소: {rival.host}의 착수({_minutes(rival.at, now)}분 전)가 먼저이거나 같은 시각임")
    wanted = STATUS_MAP["In Progress"][1]
    t.apply_change(item, ItemChange(state, (wanted,) if wanted else (), tuple(sorted(_STATUS_LABELS)), (me,)))
    return _with_warnings(f"착수: {code} ({host})", _blocker_warnings(t, item))


# --- 인계·검증·종료 ---


@dataclass(frozen=True)
class GitState:
    """인계 시점의 작업 브랜치 상태. `pushed`는 로컬 HEAD가 원격에 올라갔는가이고, 확인하지 못했으면 `None`이다."""

    branch: str
    head: str
    pushed: Optional[bool]


def note(t: WorkTracker, code: str, did: str, next_: str, now: datetime, git: Optional[GitState] = None) -> str:
    """인계 메모를 남긴다. 기록 시각은 댓글의 작성 시각이라 `now`는 본문에 넣지 않는다.

    `git`이 있으면 둘째 줄에 `branch=<브랜치> head=<7자> pushed=<yes|no|unknown>`을 적는다. 첫 줄은 그대로라 옛
    플러그인도 같은 인계로 읽는다. push하지 않았거나 확인하지 못했으면 경고한다.
    원격이 없는 저장소는 호출하는 쪽이 `git`을 `None`으로 넘긴다(push할 곳이 없어 판정하지 않는다).
    """
    values = {"did": _line("did", did), "next": _line("next", next_)}
    for name, value in values.items():
        if len(value) > NOTE_MAX_CHARS:
            raise WorkError(f"{name}은(는) {NOTE_MAX_CHARS}자 이하여야 함: {len(value)}자")
    lines = [f"[인계] did: {values['did']} / next: {values['next']}"]
    if git is not None:
        short = _line("head", git.head)[:7]
        pushed = "unknown" if git.pushed is None else "yes" if git.pushed else "no"
        lines.append(f"branch={_line('branch', git.branch)} head={short} pushed={pushed}")
    item = t.find_item(code)
    _post(t, item, *lines)
    if git is not None and git.pushed is None:
        warning = "경고: push 여부를 확인하지 못함. 다른 컴퓨터가 이어받으려면 push했는지 확인하세요"
        return _with_warnings(f"인계 기록: {code}", [warning])
    if git is not None and not git.pushed:
        warning = f"경고: 미푸시 인계: 로컬 {git.head[:7]}이(가) 원격 추적 브랜치에 없음. 다른 컴퓨터가 이어받으려면 push하세요"
        return _with_warnings(f"인계 기록: {code}", [warning])
    return f"인계 기록: {code}"


def verify(
    t: WorkTracker,
    code: str,
    cmd: str,
    exit_code: int,
    head: str,
    now: datetime,
    limits: Optional[str] = None,
    docs: Optional[DocWatch] = None,
) -> str:
    """검증 결과를 남긴다. `limits`(검증이 확인하지 못한 범위)는 둘째 줄이 된다.

    `docs`가 있으면 작업에 고정된 문서의 본문이 바뀌었는지 확인해 경고한다.
    """
    short = _line("head", head)[:7]
    lines = [f"[검증] head={short} exit={exit_code} cmd={_line('cmd', cmd)}"]
    if limits:
        lines.append(f"한계: {_line('limits', limits)}")
    item = t.find_item(code)
    _post(t, item, *lines)
    message = f"검증 기록: {code} head={short} exit={exit_code}"
    if docs is None:
        return message
    return _with_warnings(message, _doc_warnings(docs, _pins(t.list_comments(item)))[0])


def _is_verified(records: list[_Record], head: str) -> bool:
    heads = (_VERIFY_HEAD_RE.match(record.detail) for record in records if record.kind == "검증")
    return any(found is not None and found.group(1) == head[:7] for found in heads)


def _current_start(records: list[_Record], me: str, host: str) -> Optional[_Record]:
    """내 최신 착수는 이전 착수를 대체하며, 종료됐어도 재실행 판정에 쓴다."""
    return _latest_start([r for r in _starts(records) if (r.host, r.actor) == (host, me)])


def _latest_start(starts: list[_Record]) -> Optional[_Record]:
    """최신 착수가 같은 시각에 여럿이면 댓글 id로 순서를 추측하지 않는다."""
    if not starts:
        return None
    latest = max(r.at for r in starts)
    candidates = [r for r in starts if r.at == latest]
    if len(candidates) != 1:
        raise WorkError("같은 시각의 착수를 구분할 수 없습니다. 작업 댓글을 확인하세요")
    return candidates[0]


def _require_not_superseded(records: list[_Record], me: str, host: str, mine: Optional[_Record], detail: str) -> None:
    """내 착수 뒤에 다른 컴퓨터의 착수가 있으면 `WorkError`다. 그 착수의 상태와 점유를 덮으면 안 된다.

    착수 없이 끝낸 항목은 같은 내용(`detail`)의 내 `[종료]`를 기준으로 삼는다.
    """
    anchor = mine
    if anchor is None:
        same_ends = (
            r
            for r in reversed(records)
            if r.kind == "종료" and r.actor == me and detail in (r.detail, _REF_RE.sub("", r.detail))
        )
        anchor = next(same_ends, None)
    if anchor is None:
        return
    for other in _starts(records):
        if other.at >= anchor.at and (other.host, other.actor) != (host, me):
            raise WorkError(f"end 거부: 그 뒤에 {other.host}에서 착수함. 상태와 댓글을 바꾸지 않았습니다")


def _recorded_end(records: list[_Record], start_record: _Record, mode: str) -> Optional[_Record]:
    """`start_record`를 이미 `mode`로 끝낸 `[종료]`. 아직 끝나지 않았으면 `None`이다.

    다른 방식으로 끝났으면 `WorkError`다. `ref`로 짝을 찾으므로 작성 시각이 같은 이전 회차의 `[종료]`와 섞이지 않는다.
    """
    ends = [r for r in records if r.kind == "종료" and r.ref == start_record.comment_id]
    same = next((r for r in ends if r.mode == mode), None)
    if ends and same is None:
        raise WorkError(
            f"end 거부: 이 착수는 이미 {ends[-1].mode}(으)로 끝남. 다른 방식으로 끝내려면 start부터 다시 실행하세요"
        )
    return same


def end(
    t: WorkTracker,
    code: str,
    mode: str,
    now: datetime,
    head: str,
    result: Optional[str] = None,
    unverified: Optional[str] = None,
    cause: Optional[str] = None,
    fix: Optional[str] = None,
    reason: Optional[str] = None,
    *,
    host: Optional[str] = None,
    docs: Optional[DocWatch] = None,
) -> str:
    """작업을 끝낸다. `done`은 현재 HEAD의 검증 기록이 없으면 `unverified`(사유)가 필요하다.

    `head`는 `done`에서만 쓴다. 상태·라벨을 먼저 바꾸고 `[종료]`를 나중에 남긴다. `[종료]`는 점유를 풀기 때문에
    상태를 바꾸지 못했으면 남기지 않는다.

    `[종료]`는 내 현재 착수를 `ref=`로 가리킨다. 내 착수를 같은 방식으로 이미 끝냈으면
    아무것도 바꾸지 않고 성공하며, 방식이 다르면 거부한다.
    그 밖에 이미 목표 상태면 댓글만 쓴다. 내 착수 뒤에 다른 컴퓨터가 착수했으면 거부한다.
    `host`를 주지 않으면 이 컴퓨터의 짧은 이름이다.

    `docs`가 있으면 성공한 뒤 고정 문서의 본문 변경(D8)과, `done`일 때 10단계 `doc stamp` 누락을 경고한다.
    """
    if mode not in _END_MODES:
        raise WorkError(f"알 수 없는 종료 방식: {mode}")
    status, required = _END_MODES[mode]
    host = _line("host", host if host is not None else short_host())
    given = {"result": result, "cause": cause, "fix": fix, "reason": reason}
    details = [f"{name}: {_line(name, given[name])}" for name in required]
    if mode == "done":
        _line("head", head)
        if unverified:
            details.append(f"unverified: {_line('unverified', unverified)}")

    detail = " ".join(part for part in (mode, " / ".join(details)) if part)
    require_clean(f"[종료] {detail}")  # 기록하지 못할 내용이면 상태도 바꾸지 않는다.

    item = t.find_item(code)
    comments = t.list_comments(item)
    records = _records_of(comments)
    me = t.current_user_id()
    mine = _current_start(records, me, host)
    _require_not_superseded(records, me, host, mine, detail)
    current = _latest_start([r for r in _active(records) if r.kind == "착수"])
    if current is not None and (current.actor, current.host) != (me, host):
        raise WorkError("end 거부: 다른 사용자 또는 컴퓨터가 점유 중입니다")
    if mine is not None:
        recorded = _recorded_end(records, mine, mode)
        if recorded is not None:
            return f"종료 기록이 이미 있어 아무것도 바꾸지 않음: {code} ([종료] {recorded.detail})"
    if current is None or current != mine:
        raise WorkError("end 거부: 이 컴퓨터의 유효한 착수가 없습니다")
    line = f"[종료] {detail} ref={current.comment_id}"
    require_clean(line)
    if mode == "done" and not unverified and not _is_verified(records, head):
        raise WorkError(
            f"현재 HEAD({head[:7]})의 검증 기록이 없음. work verify를 실행하거나 unverified 사유를 적으세요"
        )
    kind, wanted = STATUS_MAP[status]
    state = t.resolve_state(item.project_id, cast(StateKind, kind))
    t.apply_change(item, ItemChange(state, (wanted,) if wanted else (), tuple(sorted(_STATUS_LABELS))))
    try:
        _post(t, item, line)
    except ServiceError as exc:
        raise WorkError(f"상태는 바꿨지만 [종료] 댓글을 남기지 못함. end를 다시 실행하세요: {exc}") from exc
    message = f"종료: {code} ({mode})"
    if docs is None:
        return message
    pins = _pins(comments)
    warnings, failed = _doc_warnings(docs, pins)
    if mode == "done":
        warnings.extend(_stamp_warnings(docs, pins, head, code, failed))
    return _with_warnings(message, warnings)


def fact_add(repo: Repo, text: str, ref: str, today: date) -> str:
    """노출 검사를 통과한 사실을 다음 ID로 기록한다."""
    return RepoLedgerStore(repo.root).add_fact(text, ref, today)


def _priority_suffix(item: ActiveItem) -> str:
    return f" · 우선순위: {item.priority}" if item.priority in _PRIORITY_RANK else ""


def render_next(
    t: WorkTracker,
    project: ProjectInfo,
    repo: Union[RecordStore, Repo],
    now: datetime,
    *,
    limit: int = 1500,
    docs: Optional[DocWatch] = None,
    doc_titles: Optional[Mapping[str, str]] = None,
) -> str:
    """점유와 착수 가능 항목, 최근 결정과 사실을 제한된 길이로 표시한다.

    착수 가능 항목은 우선순위(urgent → low → none) 순이다. 선행은 본문 `차단:` 줄로 먼저 거르고, 남은 위쪽
    `RELATION_LOOKUPS`건만 관계 API로 다시 확인한다(항목마다 서버를 1회 부른다). 점유 중인 항목에 고정된 문서가
    있으면 `docs`로 본문 변경(D8)을 알리고, `doc_titles`(허브 DB의 문서 제목)가 있으면 제목을 곁들인다.
    """
    sections: list[list[str]] = [[], [], [], []]
    active_items = t.list_active_items(project)
    for item in active_items:
        if item.kind != "started":
            continue
        ref = item.ref
        title = f"{ref.code} {ref.title}"
        comments = t.list_comments(ref)
        records = _records_of(comments)
        active = _active(records)
        latest_by_host = [
            _latest_start([r for r in _starts(records) if (r.host, r.actor) == pair])
            for pair in {(r.host, r.actor) for r in _starts(records)}
        ]
        latest = _latest_start([r for r in latest_by_host if r is not None and r in active])
        notes = [r for r in active if r.kind == "인계" and (latest is None or r.at >= latest.at)]
        owner = ", ".join(ref.assignee_ids) or "없음"
        handoff = notes[-1].detail if notes else "없음"
        line = f"- {title}{_priority_suffix(item)} · 담당: {owner} · 인계: {handoff}"
        pins = _pins(comments)
        if pins:
            changed, failed = _changed_docs(docs, pins) if docs is not None else ({}, [])
            titles = doc_titles or {}
            shown = ", ".join(
                f"{pin.url_id}@{pin.revision}"
                + (f" {titles[pin.url_id]}" if titles.get(pin.url_id) else "")
                + (f"(변경됨 → @{changed[pin.url_id]})" if pin.url_id in changed else "")
                + ("(확인 실패)" if pin.url_id in failed else "")
                for pin in pins
            )
            line += f" · 문서: {shown}"
        sections[0].append(line)
    unstarted = [item for item in active_items if item.kind == "unstarted"]
    unstarted.sort(key=lambda item: _PRIORITY_RANK.get(item.priority, len(_PRIORITY_RANK)))
    looked_up = 0
    for item in unstarted:
        ref = item.ref
        blocked = (
            "blocked" in item.labels
            if item.blockers is None
            else not item.blockers or any(b.state not in ("completed", "canceled") for b in item.blockers)
        )
        if "paused" in item.labels or blocked or item.has_children:
            continue
        if looked_up < RELATION_LOOKUPS:
            looked_up += 1
            if _unfinished(_relation_blockers(t, ref)):
                continue
        sections[1].append(f"- {ref.code} {ref.title}{_priority_suffix(item)}")
    store: RecordStore = RepoLedgerStore(repo.root) if isinstance(repo, Repo) else repo
    decisions = store.recent_decisions(3)
    facts = store.recent_facts(3)
    hint = store.search_hint() if decisions is None and facts is None else None
    sections[2] = decisions or []
    sections[3] = facts or []
    headings: tuple[str, ...] = ("점유 중", "착수 가능", "최근 결정", "최근 사실")
    if hint is not None:
        sections = sections[:2]
        headings = headings[:2]
    totals = [len(section) for section in sections]

    def output() -> str:
        blocks = []
        for heading, lines, total in zip(headings, sections, totals):
            omitted = total - len(lines)
            blocks.append("\n".join([heading, *lines, *([f"… 외 {omitted}건"] if omitted else [])]))
        if hint is not None:
            blocks.append(hint)
        return "\n".join(blocks)

    while len(output()) > limit:
        candidates = [i for i, lines in enumerate(sections) if lines]
        if not candidates:
            return hint if hint is not None else ""
        largest = max(candidates, key=lambda i: len(sections[i][-1]))
        sections[largest].pop()
    return output()
