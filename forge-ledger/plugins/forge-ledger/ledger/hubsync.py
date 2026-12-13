"""허브 대조. 로컬 저장소의 Gitea·Plane 현재 상태를 HubStore에 반영한다.

원격 주소와 토큰에는 비밀값이 섞일 수 있어 store·log·예외 문구에 넘기지 않는다(예외는 종류만 남긴다).
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache, partial
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, NamedTuple, Optional, Protocol, Sequence, TextIO, TypeVar

from ledger import filelock, privacy
from ledger.adapters import (
    DEFAULT_MAX_COMMIT_PAGES,
    CommitInfo,
    Comment,
    DocHubSource,
    ForgeAdapter,
    PmAdapter,
    WorklogStore,
)
from ledger.config import PlaneProject, load_settings_config_text
from ledger.errors import AuthError, ServiceError, UnavailableError, UnsupportedError
from ledger.factory import connection_env, forge_credentials
from ledger.flows import Repo
from ledger.gitlab import InvalidGitLabUrl, parse_gitlab_url
from ledger.hubstore import (
    LOCK_NAME,
    SCHEMA_VERSION,
    WORKSPACE_REPO_ID,
    EntityRow,
    HubStore,
    LinkRow,
    load_registry,
    url_digest,
)
from ledger.locations import is_local_path_remote, path_key
from ledger.outline import text_sha256
from ledger.plane_tracker import (
    _by_code,
    _by_source,
    _lines,
    _relation_ids,
    body_blocker_keys,
    item_priority,
    state_kind,
)
from ledger.profiles import REPO_ENTRY_GUIDE, load_profiles
from ledger.trailers import DOC_REF_RE, WORK_CODE_RE
from ledger.work import _pins
from ledger.settings import (
    GitExecutionError,
    GitQueryError,
    RepoSettings,
    _read_config,
    guard_command,
    normalize_remote,
    resolve_settings,
    select_profile,
    selected_remote,
)

HUB_FULL_EVERY_HOURS = 24
HUB_RECENT_MONTHS = 2
HUB_DETAIL_BUDGET = 30  # 1회 대조에서 작업·문서 한 건씩 부르는 호출(관계·댓글·본문)의 최대 수(처음 복원용)

_SCP_RE = re.compile(r"^(?:[^/@:]+@)?[^/@:]+:(?P<path>[^:]*)$")  # git@host:owner/name
_LOG_LEVELS = {"ok": "info", "partial": "warning", "skipped": "warning", "failed": "error"}
_FORGE_CONFLICT = "저장소 등록 충돌: 복제본의 forge 설정을 맞춘 뒤 허브 DB를 재생성하세요(docs/gitlab.md)"
_TRACKER_CONFLICT = "저장소 등록 충돌: 복제본의 tracker 설정을 맞춘 뒤 허브 DB를 재생성하세요(docs/gitlab.md)"

_Now = Callable[[], datetime]
_Log = Callable[[dict[str, Any]], None]
_Apply = Callable[..., None]  # (kind, rows, close_missing=True)


class RepoResolveError(Exception):
    """로컬 경로에서 저장소 정보를 읽지 못했다."""


class MissingForgeUrl(RepoResolveError):
    """GitLab HTTP 원격에 필요한 연결 주소가 없다."""


class MissingRepoEntryError(RepoResolveError):
    """메모리 저장소에 필요한 프로필 저장소 항목이 없다."""


@dataclass(frozen=True)
class RepoRef:
    path: str
    owner: str
    name: str
    tracker_workspace: str
    tracker_keys: tuple[str, ...]
    forge: str = "gitea"
    tracker: str = "plane"
    projects: tuple[PlaneProject, ...] = ()


def repo_ref(settings: RepoSettings, remote: str, *, env: Mapping[str, str]) -> RepoRef:
    base_url, _ = forge_credentials(settings.forge, connection_env(settings.forge_conn, env))
    owner, name = parse_remote(remote, forge=settings.forge, base_url=base_url)
    return RepoRef(
        str(settings.repo.root),
        owner,
        name,
        settings.hub_workspace,
        tuple(project.key for project in settings.projects),
        settings.forge,
        settings.tracker,
        settings.projects,
    )


def hub_settings(path: Path, env: Mapping[str, str]) -> RepoSettings:
    try:
        settings = resolve_settings(path, env, exact_root=True)
    except ValueError:
        selection = select_profile(Repo.at(path), load_profiles(env), env)
        if selection.name == "default":
            config_path = path / ".ledger" / "ledger.yml"
            try:
                content = _read_config(config_path)
                if content is not None:
                    load_settings_config_text(content)
            except (ValueError, OSError, UnicodeError):
                raise RepoResolveError("ledger.yml을 읽지 못했다") from None
        raise
    if settings.storage == "agent-memory" and not settings.has_repo_entry:
        guard_command(settings, "hub", "sync")
        raise MissingRepoEntryError(REPO_ENTRY_GUIDE)
    return settings


@dataclass(frozen=True)
class SyncOutcome:
    repo: str  # `owner/name`. 어느 저장소인지 모르면 로컬 경로
    source: str  # `gitea`·`plane`. `sync_run`을 남기지 않았으면 빈 문자열
    result: str  # ok, partial, failed, skipped
    api_calls: int
    error_kind: str


class _Counted(Protocol):
    calls: int


_AdapterT = TypeVar("_AdapterT", bound=_Counted)


def remote_identity(url: str, *, forge: str, base_url: str) -> tuple[str, str, str]:
    """원격의 호스트와 저장소 경로를 반환한다."""
    base = parse_gitlab_url(base_url) if forge == "gitlab" and base_url.strip() else None
    path: Optional[str] = None
    host = ""
    http = False
    if "://" in url:
        try:
            parsed = urllib.parse.urlsplit(url)
            if parsed.scheme in ("http", "https", "ssh") and parsed.netloc:
                if forge == "gitlab":
                    if not parsed.hostname:
                        raise ValueError("missing hostname")
                    _ = parsed.port
                host = parsed.hostname or ""
                path = parsed.path
                http = parsed.scheme in ("http", "https")
        except ValueError:
            path = None
    else:
        match = None if is_local_path_remote(url) else _SCP_RE.match(url)
        if match is not None:
            path = match.group("path")
            host = url.split(":", 1)[0].rsplit("@", 1)[-1].lower()
    if path is not None:
        trimmed = path.strip("/")
        if forge == "gitlab" and path.startswith("//"):
            raise RepoResolveError("원격 주소에서 owner/name을 읽지 못했다")
        if trimmed.endswith(".git"):
            trimmed = trimmed[:-4].rstrip("/")
        parts = trimmed.split("/")
        if forge == "gitlab" and http:
            if base is None:
                raise MissingForgeUrl("GitLab 연결 주소가 없습니다")
            prefix = base.path.strip("/").split("/") if base.path.strip("/") else []
            if base.hostname == host and parts[: len(prefix)] == prefix:
                parts = parts[len(prefix) :]
        if (
            len(parts) >= 2
            and (forge == "gitlab" or len(parts) == 2)
            and all(part and (forge != "gitlab" or part not in (".", "..")) for part in parts)
        ):
            return host, "/".join(parts[:-1]), parts[-1]
    raise RepoResolveError("원격 주소에서 owner/name을 읽지 못했다")


def parse_remote(url: str, *, forge: str = "gitea", base_url: str = "") -> tuple[str, str]:
    _, owner, name = remote_identity(url, forge=forge, base_url=base_url)
    return owner, name


def _git_remote_url(path: Path) -> str:
    """선택된 원격 주소를 읽고 허브의 오류로 변환한다."""
    try:
        url = selected_remote(path)
    except GitExecutionError:
        raise RepoResolveError("git 원격 조회 실패") from None
    except GitQueryError:
        raise RepoResolveError("git 원격 주소를 읽지 못했다") from None
    if url is None:
        raise RepoResolveError("git 원격 주소를 읽지 못했다")
    return url


def hub_repo_ref(settings: RepoSettings, *, env: Mapping[str, str]) -> RepoRef:
    """주소 누락 분류와 지원 판정의 순서를 유지한다."""
    if settings.tracker != "plane":
        guard_command(settings, "hub", "sync")
    ref = repo_ref(settings, _git_remote_url(settings.repo.root), env=env)
    guard_command(settings, "hub", "sync")
    return ref


def project_root(start: Path) -> Path:
    """허브가 저장소로 등록하는 폴더."""
    return Repo.discover(start).root


def resolve_repo(
    path: Path, git_remote: Callable[[Path], str] = _git_remote_url, *, env: Optional[Mapping[str, str]] = None
) -> RepoRef:
    selected_env = os.environ if env is None else env
    settings = hub_settings(path, selected_env)
    return repo_ref(settings, git_remote(path), env=selected_env)


def _stamp(now: _Now) -> str:
    return now().astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _error_kind(exc: Exception) -> str:
    if isinstance(exc, AuthError):
        return "auth"
    if isinstance(exc, UnavailableError):
        return "unavailable"
    return "error"


def _apply(
    store: HubStore,
    source_id: int,
    repo_id: int,
    now: _Now,
    kind: str,
    rows: Sequence[EntityRow],
    close_missing: bool = True,
) -> None:
    """한 종류를 반영하고, 서버 주소가 바뀌기 전 소스에 남은 같은 종류의 열린 행을 닫는다."""
    stamp = _stamp(now)
    store.apply_kind(source_id, repo_id, kind, rows, stamp, close_missing)
    store.close_other_sources(source_id, repo_id, kind, stamp)


class SourceResult(NamedTuple):
    """소스 하나를 대조한 결과. `truncated`는 상한에 닿아 일부를 읽지 못했다는 뜻이고, `cursor`는 이어갈 지점이다."""

    result: str
    error_kind: str
    truncated: bool = False
    cursor: str = ""


@dataclass(frozen=True)
class SyncOptions:
    """대조 한 번의 수집 범위. 기본값은 평시 증분 대조다."""

    full_commits: bool = False  # 직전 수집 지점을 무시하고 처음부터 다시 읽는다(커밋·작업 상세)
    links_since_commit: str = ""  # 처음 읽을 때 이 커밋 앞에서 멈춘다(`outline.links_since_commit`)
    docs_collection: str = ""  # `docs: outline`일 때 컬렉션 이름. 비면 문서를 수집하지 않는다
    collect_doc_pins: bool = False  # 작업 댓글의 `[문서]` 기록을 읽는다(`docs: outline`일 때만)
    detail_budget: int = HUB_DETAIL_BUDGET  # 1회 대조에서 작업·문서 한 건씩 부르는 호출의 최대 수
    # 이 복제본이 문서를 쓰지 않을 때(`docs: plane`), 남은 문서 행·고정 문서 관계를 정리해도 되는가. 같은 저장소의 다른
    # 복제본이 `docs: outline`이면 그쪽 결과이므로 False다. 문서 대조를 생략한 경우(`collect_doc_pins`만 켜짐)는 정리하지 않는다.
    clean_docs: bool = True


# git의 공백은 ASCII 공백·탭뿐이다(`str.isspace`는 NBSP·전각 공백 등도 공백으로 본다)
_BLANKS = " \t"
# git이 직접 만든 트레일러 줄(이 머리말이 있으면 "알려진 트레일러"로 본다)
_GIT_PREFIXES = ("Signed-off-by: ", "(cherry picked from commit ")


def _separator(line: str) -> int:
    """`git interpret-trailers`의 `find_separator`: 토큰(영숫자·`-`) 뒤 공백을 지나 `:`가 오면 그 위치, 아니면 -1."""
    blank_seen = False
    for index, char in enumerate(line):
        if char == ":":
            return index
        if not blank_seen and (char.isascii() and char.isalnum() or char == "-"):
            continue
        if index > 0 and char in " \t":
            blank_seen = True
            continue
        return -1
    return -1


def _trailer_block(lines: list[str]) -> list[str]:
    """메시지 줄에서 트레일러 블록(마지막 문단)을 git과 같은 규칙으로 찾는다. 없으면 빈 목록이다.

    첫 문단(제목)은 트레일러가 될 수 없다. 블록의 모든 줄이 트레일러이거나, 알려진 트레일러가 있고 트레일러 줄이
    아닌 줄의 1/3 이상이 트레일러이면 블록이다. 들여쓴 줄은 앞 줄에 이어진다.
    """
    end_of_title = next((i for i, line in enumerate(lines) if not line.strip(_BLANKS)), len(lines))
    only_blank = True
    recognized = False
    trailer_lines = non_trailer_lines = continuation = 0
    for index in range(len(lines) - 1, end_of_title - 1, -1):
        line = lines[index]
        if not line.strip(_BLANKS):
            if only_blank:
                continue
            non_trailer_lines += continuation
            if (recognized and trailer_lines * 3 >= non_trailer_lines) or (trailer_lines and not non_trailer_lines):
                return lines[index + 1 :]
            return []
        only_blank = False
        if line.startswith(_GIT_PREFIXES):
            trailer_lines += 1
            continuation = 0
            recognized = True
        elif _separator(line) >= 1 and line[0] not in _BLANKS:
            trailer_lines += 1
            continuation = 0
        elif line[0] in _BLANKS:
            continuation += 1
        else:
            non_trailer_lines += 1 + continuation
            continuation = 0
    return []


def commit_trailers(message: str) -> tuple[list[str], list[str]]:
    """커밋 메시지의 `Work:`·`Doc:` 트레일러 값. 형식이 틀린 값은 건너뛴다.

    `trailers.parse_commit_trailers`(`git interpret-trailers --parse --unfold`)와 같은 판정을 git을 부르지 않고
    한다(수천 건을 읽어도 느리지 않다). 시험에서 같은 입력 표로 두 함수의 결과를 비교한다. 저장소의 `trailer.*`
    설정은 반영하지 않는다.
    """
    text = message.replace("\r\n", "\n").replace("\r", "\n")
    parsed: list[list[str]] = []  # [토큰, 값]. 들여쓴 줄은 직전 트레일러 값에 공백 하나로 이어 붙인다
    # 주석 줄(`#`)은 git 기본 동작처럼 건너뛴다.
    for line in _trailer_block([item for item in text.split("\n") if not item.startswith("#")]):
        if not line.strip(_BLANKS):
            continue
        if line[0] in _BLANKS:
            if parsed:
                parsed[-1][1] = f"{parsed[-1][1]} {line.strip()}".strip()
            continue
        if line.startswith(_GIT_PREFIXES) and _separator(line) < 1:
            parsed.append(["", ""])  # 값이 없는 git 줄. 뒤의 들여쓴 줄을 받지 않게 자리만 둔다
            continue
        position = _separator(line)
        if position >= 1:
            # 값의 앞뒤 공백은 2단계 판독(`str.strip`)과 같게 자른다
            parsed.append([line[:position].rstrip(_BLANKS), line[position + 1 :].strip()])
        else:
            parsed.append(["", ""])
    works: list[str] = []
    docs: list[str] = []
    for token, value in parsed:
        if token == "Work" and WORK_CODE_RE.fullmatch(value) and value not in works:
            works.append(value)
        elif token == "Doc" and DOC_REF_RE.fullmatch(value) and value not in docs:
            docs.append(value)
    return works, docs


def _commit_attrs(commit: CommitInfo) -> dict[str, Any]:
    """커밋 엔터티에 저장할 값. 메시지 전체와 작성자 이메일은 담지 않는다."""
    subject = commit.message.strip().split("\n", 1)[0].strip()
    return {
        "subject": subject[:200],
        "author": commit.author,
        "authored_at": commit.authored_at,
        "url": commit.url,
        "parents": list(commit.parents),
    }


def _commit_links(commit: CommitInfo) -> list[LinkRow]:
    works, docs = commit_trailers(commit.message)
    return [
        *(LinkRow("implements", "commit", commit.sha, "work_item", code, "commit_trailer") for code in works),
        *(LinkRow("for_doc", "commit", commit.sha, "doc", ref, "commit_trailer") for ref in docs),
    ]


def _collect_commits(
    store: HubStore, repo_id: int, ref: RepoRef, options: SyncOptions, forge: ForgeAdapter, apply: _Apply
) -> tuple[bool, str]:
    """기본 브랜치 커밋과 트레일러 관계를 모은다. (잘림, 이어갈 지점)을 돌려준다. 실패하면 예외다.

    평시에는 직전에 읽은 최신 커밋(`last_sha`)까지만 읽고, 처음·복원(`--full-commits`·기록 없음)에는
    `links_since_commit` 또는 쪽 수 상한(2000건)까지 읽는다.
    """
    previous = store.last_good_run(repo_id, "forge")
    last_sha = previous.cursor if previous is not None else ""
    fresh = options.full_commits or not last_sha
    since = options.links_since_commit.strip() if fresh else last_sha
    found = forge.list_default_branch_commits(ref.owner, ref.name, since, DEFAULT_MAX_COMMIT_PAGES)
    commits = found.commits
    apply("commit", [EntityRow("commit", item.sha, "open", _commit_attrs(item)) for item in commits], False)
    store.add_links(repo_id, [link for item in commits for link in _commit_links(item)])
    if commits:
        cursor = commits[0].sha
    elif found.since_found:
        cursor = since
    else:
        cursor = "" if fresh else last_sha
    # 증분 대조에서 직전이 잘림이었으면 오래된 쪽은 여전히 못 읽은 것이다(`--full-commits`나 시작 지점 설정으로 해소).
    truncated = found.truncated or (not fresh and previous is not None and previous.truncated)
    return truncated, cursor


def _sync_forge(
    store: HubStore, repo_id: int, ref: RepoRef, options: SyncOptions, forge: ForgeAdapter, apply: _Apply
) -> SourceResult:
    """종류마다 따로 조회·반영한다."""

    def repo_rows() -> list[EntityRow]:
        info = forge.get_repo(ref.owner, ref.name)
        store.set_repo_meta(repo_id, info.default_branch, info.html_url)
        return [EntityRow("repo", f"{ref.owner}/{ref.name}", "open", asdict(info))]

    def issue_rows() -> list[EntityRow]:
        issues = forge.list_open_issues(ref.owner, ref.name)
        return [EntityRow("issue", str(issue.number), "open", asdict(issue)) for issue in issues]

    def pull_rows() -> list[EntityRow]:
        pulls = forge.list_open_pulls(ref.owner, ref.name)
        # body(PR 본문)는 허브 DB에 저장하지 않는다. 트레일러 검사에만 쓴다(`ci/check_pr_trailers.py`).
        return [
            EntityRow("pull", str(pull.number), "open", {k: v for k, v in asdict(pull).items() if k != "body"})
            for pull in pulls
        ]

    def run_rows() -> list[EntityRow]:
        runs = forge.list_runs(ref.owner, ref.name)
        return [EntityRow("ci_run", str(run.run_id), "open", asdict(run)) for run in runs]

    steps = (
        ("repo", repo_rows, True),
        ("issue", issue_rows, True),
        ("pull", pull_rows, True),
        ("ci_run", run_rows, ref.forge == "gitlab"),
    )
    errors: list[str] = []
    for kind, fetch, close_missing in steps:
        try:
            apply(kind, fetch(), close_missing)
        except Exception as exc:  # 한 종류의 실패는 나머지를 막지 않는다
            errors.append(_error_kind(exc))
    # 커밋 수집이 실패하면 지점을 옮기지 않는다(직전 지점을 그대로 이어받아 다음 대조에서 다시 읽는다).
    previous = store.last_good_run(repo_id, "forge")
    truncated = previous is not None and previous.truncated
    cursor = "" if previous is None else previous.cursor
    try:
        truncated, cursor = _collect_commits(store, repo_id, ref, options, forge, apply)
    except Exception as exc:
        errors.append(_error_kind(exc))
    total = len(steps) + 1
    if not errors:
        return SourceResult("ok", "", truncated, cursor)
    return SourceResult("failed" if len(errors) == total else "partial", errors[0], truncated, cursor)


def _detail_stamp(updated_at: str) -> str:
    """상세를 읽었다는 표지. `updated_at`이 비어 있는 항목도 읽은 것으로 구분되도록 `-`를 쓴다."""
    return updated_at or "-"


def _pins_at(options: SyncOptions, before: Mapping[str, Any]) -> str:
    """댓글을 읽은 시점 표지. 문서를 쓰지 않는 복제본(정리 대상)은 읽은 적 없는 것으로 비우고, 다른 복제본이 읽은 것은 둔다."""
    if options.collect_doc_pins:
        return "" if options.full_commits else str(before.get("pins_at", ""))
    return "" if options.clean_docs else str(before.get("pins_at", ""))


def _item_order(attrs: Mapping[str, Any]) -> tuple[int, str, int]:
    """상세를 읽는 순서: 끝나지 않은 작업을 먼저, 그다음 프로젝트·번호 순."""
    closed = attrs["state"] in ("completed", "canceled")
    _, _, number = str(attrs["code"]).rpartition("-")
    return (int(closed), str(attrs["project"]), int(number) if number.isdecimal() else 0)


def _meta_tables(
    pm: PmAdapter, project_id: str, items: Sequence[Mapping[str, Any]], meta: Mapping[str, Any], reread: bool
) -> tuple[dict[str, str], dict[str, str], list[str], int]:
    """상태 id→그룹, 라벨 id→이름 표. 모르는 id가 나왔거나 `reread`(전수 복원)일 때만 서버에서 다시 읽는다.

    (상태 표, 라벨 표, 표를 읽고도 없던 id, 서버 호출 수)를 돌려준다.
    """
    states: dict[str, str] = {} if reread else dict(meta.get("states", {}))
    labels: dict[str, str] = {} if reread else dict(meta.get("labels", {}))
    missing: list[str] = [] if reread else list(meta.get("missing", []))  # 표를 읽고도 없던 id. 다시 읽어도 소용없다
    used_states = {str(item["state"]) for item in items if item.get("state")}
    used_labels = {str(label) for item in items for label in item.get("labels") or []}
    calls = 0
    if reread or used_states - states.keys() - set(missing):
        states = {str(row["id"]): state_kind(str(row.get("group", ""))) or "" for row in pm.list_states(project_id)}
        missing = [value for value in missing if value not in states]
        missing.extend(sorted(used_states - states.keys()))
        calls += 1
    if reread or used_labels - labels.keys() - set(missing):
        labels = {str(row["id"]): str(row.get("name", "")) for row in pm.list_labels(project_id)}
        missing = [value for value in missing if value not in labels]
        missing.extend(sorted(used_labels - labels.keys() - set(missing)))
        calls += 1
    return states, labels, sorted(set(missing)), calls


def _body_links(
    items_by_project: Mapping[str, Sequence[Mapping[str, Any]]], code_of: Mapping[str, str]
) -> list[LinkRow]:
    """본문 `차단:` 줄의 선행을 `blocks` 관계로. 선행은 저장소의 모든 프로젝트 항목에서 찾는다."""
    all_items = [item for items in items_by_project.values() for item in items]
    by_source = _by_source(all_items)
    by_code = {code: item for key, items in items_by_project.items() for code, item in _by_code(key, items).items()}
    links: list[LinkRow] = []
    for item in all_items:
        code = code_of[str(item["id"])]
        for blocker_key in body_blocker_keys(str(item.get("description_html", ""))):
            matches = list(by_source.get(blocker_key, ())) or ([by_code[blocker_key]] if blocker_key in by_code else [])
            known = len(matches) == 1 and str(matches[0]["id"]) in code_of
            blocker = code_of[str(matches[0]["id"])] if known else blocker_key
            if blocker != code:
                links.append(
                    LinkRow(
                        "blocks",
                        "work_item",
                        blocker,
                        "work_item",
                        code,
                        "plane_body_blocker",
                        "" if known else "unresolved",
                    )
                )
    return links


def _collect_items(
    store: HubStore,
    repo_id: int,
    ref: RepoRef,
    options: SyncOptions,
    pm: PmAdapter,
    ids: Mapping[str, str],
    apply: _Apply,
) -> SourceResult:
    """작업 항목을 모아 `work_item` 엔터티와 `blocks`·`work_doc` 관계를 만든다.

    항목 목록은 프로젝트마다 한 번 읽는다(본문 `차단:` 줄도 여기서 나온다). 상태·라벨 이름은 DB에 둔 표를 쓰고, 모르는
    id가 나올 때만(전수 복원이면 항상) 다시 읽는다. 관계 API와 댓글은 항목마다 1회 호출이라 바뀌었거나 아직 읽지 않은
    항목에만 부르고, 1회 대조의 호출 수를 `options.detail_budget`으로 제한한다. 남은 항목은 `truncated`로 알리고 다음
    대조가 이어받는다. 관계(`relations_at`)와 댓글(`pins_at`)은 읽은 시점을 따로 적어, 한쪽만 실패하거나 한쪽 수집이
    나중에 켜져도 읽지 못한 쪽만 다시 읽는다.
    """
    budget = options.detail_budget
    spent = 0
    prior_items = {view.ext_key: view.attrs for view in store.entities(repo_id, "work_item")}
    prior_meta = {view.ext_key: view.attrs for view in store.entities(repo_id, "tracker_meta")}
    meta_rows: list[EntityRow] = []
    code_of: dict[str, str] = {}  # 항목 id → 작업 코드
    items_by_project: dict[str, list[Mapping[str, Any]]] = {}
    tables: dict[str, tuple[dict[str, str], dict[str, str]]] = {}
    for key in ref.tracker_keys:
        if key not in ids:
            continue
        items: list[Mapping[str, Any]] = [
            item for item in pm.list_items(ids[key]) if item.get("id") and item.get("sequence_id")
        ]
        items_by_project[key] = items
        states, labels, missing, calls = _meta_tables(
            pm, ids[key], items, prior_meta.get(key, {}), options.full_commits
        )
        spent += calls
        tables[key] = (states, labels)
        meta_rows.append(
            EntityRow("tracker_meta", key, "open", {"states": states, "labels": labels, "missing": missing})
        )
        for item in items:
            code_of[str(item["id"])] = f"{key}-{item['sequence_id']}"
    pending: list[tuple[tuple[int, str, int], str, str]] = []  # (순서, 프로젝트 id, 작업 코드)
    attrs_by_code: dict[str, dict[str, Any]] = {}
    for key, project_items in items_by_project.items():
        states, labels = tables[key]
        for item in project_items:
            code = code_of[str(item["id"])]
            before = prior_items.get(code, {})
            attrs: dict[str, Any] = {
                "id": str(item["id"]),
                "code": code,
                "project": key,
                "title": str(item.get("name", "")),
                "state": states.get(str(item.get("state")), ""),
                "priority": item_priority(item),
                "labels": [labels[str(label)] for label in item.get("labels") or [] if str(label) in labels],
                "parent": code_of.get(str(item.get("parent") or ""), ""),
                "updated_at": str(item.get("updated_at", "")),
                # 관계·댓글을 읽은 시점의 updated_at. `--full-commits`는 비워 모두 다시 읽게 한다.
                # 댓글 수집이 꺼진 동안(`docs: plane`)에는 읽은 적 없는 것으로 둔다.
                "relations_at": "" if options.full_commits else str(before.get("relations_at", "")),
                "pins_at": _pins_at(options, before),
            }
            attrs_by_code[code] = attrs
            stamp = _detail_stamp(attrs["updated_at"])
            if attrs["relations_at"] != stamp or (options.collect_doc_pins and attrs["pins_at"] != stamp):
                pending.append((_item_order(attrs), ids[key], code))
    pending.sort()
    relation_links: dict[str, list[LinkRow]] = {}
    pin_links: dict[str, list[LinkRow]] = {}
    relations_ok = True
    error = ""
    truncated = False
    cursor = ""
    for _, project_id, code in pending:
        attrs = attrs_by_code[code]
        stamp = _detail_stamp(attrs["updated_at"])
        want_relations = relations_ok and attrs["relations_at"] != stamp
        want_pins = options.collect_doc_pins and attrs["pins_at"] != stamp
        need = int(want_relations) + int(want_pins)
        if need == 0:
            cursor = cursor or code  # 관계를 읽지 못해 이번에는 건너뛴 항목. 다음 대조에서 다시 읽는다
            continue
        if spent + need > budget:
            truncated = True
            cursor = cursor or code
            continue
        item_id = str(attrs["id"])
        if want_relations:
            spent += 1
            try:
                blocked_by = _relation_ids(pm.list_relations(project_id, item_id).get("blocked_by"))
                relation_links[code] = [
                    LinkRow(
                        "blocks",
                        "work_item",
                        code_of.get(blocker_id, blocker_id),
                        "work_item",
                        code,
                        "plane_relation",
                        "" if blocker_id in code_of else "unresolved",
                    )
                    for blocker_id in blocked_by
                    if code_of.get(blocker_id) != code
                ]
                attrs["relations_at"] = stamp
            except (
                ServiceError
            ) as exc:  # 관계를 못 읽으면 이번 대조에서는 다시 부르지 않는다. 읽지 못한 항목은 그대로 둔다
                relations_ok = False
                error = error or _error_kind(exc)
                cursor = cursor or code
        if want_pins:
            spent += 1
            try:
                comments = [
                    Comment(
                        str(row.get("id", "")),
                        str(row.get("actor", "")),
                        str(row.get("created_at", "")),
                        _lines(str(row.get("comment_html", ""))),
                    )
                    for row in pm.list_comments(project_id, item_id)
                ]
                pin_links[code] = [
                    LinkRow(
                        "work_doc",
                        "work_item",
                        code,
                        "doc",
                        f"{pin.url_id}@{pin.revision}",
                        "plane_doc_comment",
                        f"sha256={pin.sha12}",
                    )
                    for pin in _pins(comments)
                ]
                attrs["pins_at"] = stamp
            except ServiceError as exc:
                error = error or _error_kind(exc)
                cursor = cursor or code
    codes = set(attrs_by_code)
    rows = [EntityRow("work_item", code, "open", attrs) for code, attrs in sorted(attrs_by_code.items())]
    apply("tracker_meta", meta_rows)
    apply("work_item", rows)
    store.replace_links(repo_id, "plane_body_blocker", _body_links(items_by_project, code_of))
    store.replace_links(
        repo_id,
        "plane_relation",
        [link for links in relation_links.values() for link in links],
        column="to_key",
        keys=list(relation_links),
    )
    store.prune_links(repo_id, "plane_relation", "to_key", codes)
    if options.collect_doc_pins:
        store.replace_links(
            repo_id,
            "plane_doc_comment",
            [link for links in pin_links.values() for link in links],
            column="from_key",
            keys=list(pin_links),
        )
        store.prune_links(repo_id, "plane_doc_comment", "from_key", codes)
    elif options.clean_docs:
        store.replace_links(repo_id, "plane_doc_comment", [])  # 문서 수집이 꺼졌으면 남은 고정 기록도 비운다
    return SourceResult("partial" if error else "ok", error, truncated, cursor)


def _sync_tracker(
    store: HubStore, repo_id: int, ref: RepoRef, options: SyncOptions, pm: PmAdapter, apply: _Apply
) -> SourceResult:
    try:
        ids: dict[str, str] = {}
        rows: list[EntityRow] = []
        if ref.tracker_keys:  # 키가 없으면 호출 없이 남은 행만 닫는다
            ids = {info.identifier: info.id for info in pm.list_project_infos()}
            configured = {project.key: project for project in ref.projects}
            for key in ref.tracker_keys:
                project = configured.get(key)
                attrs = {
                    "key": key,
                    "title": "" if project is None else project.title,
                    "default": False if project is None else project.default,
                    "id": ids.get(key, ""),
                    "found": key in ids,
                }
                rows.append(EntityRow("tracker_project", key, "open", attrs))
        apply("tracker_project", rows)
    except Exception as exc:
        return SourceResult("failed", _error_kind(exc))

    cycle_error = ""
    try:
        cycles: list[EntityRow] = []
        for key in ref.tracker_keys:
            cycle = pm.current_cycle(ids[key]) if key in ids else None
            if cycle is not None:
                cycles.append(EntityRow("cycle", cycle.id, "open", asdict(cycle), parent=("tracker_project", key)))
        # 하나라도 조회에 실패하면 반영하지 않는다(실패한 프로젝트의 cycle이 닫히지 않게).
        apply("cycle", cycles)
    except Exception as exc:
        cycle_error = _error_kind(exc)

    item_result = SourceResult("ok", "")
    try:
        item_result = _collect_items(store, repo_id, ref, options, pm, ids, apply)
    except Exception as exc:  # 작업 항목 수집 실패는 프로젝트·cycle 반영을 되돌리지 않는다
        # 못 읽은 항목은 그대로이므로 직전의 잘림 표시·이어갈 지점을 지우지 않는다.
        previous = store.last_good_run(repo_id, "tracker")
        item_result = SourceResult(
            "partial",
            _error_kind(exc),
            previous is not None and previous.truncated,
            "" if previous is None else previous.cursor,
        )

    if any(key not in ids for key in ref.tracker_keys):
        return SourceResult("partial", "not_found", item_result.truncated, item_result.cursor)
    if cycle_error:
        return SourceResult("partial", cycle_error, item_result.truncated, item_result.cursor)
    return item_result


def _sync_docs(store: HubStore, repo_id: int, options: SyncOptions, docs: DocHubSource, apply: _Apply) -> SourceResult:
    """Outline 컬렉션의 문서 목록과 본문 sha256을 모은다. 댓글은 읽지 않는다.

    `revision`이 바뀌었거나 본문 해시가 아직 없는 문서만 본문을 읽는다(1회 대조의 호출은 `detail_budget`까지).
    본문을 읽은 문서는 그 응답의 `revision`·제목·수정 시각을 저장해 해시와 판이 어긋나지 않게 한다. 한 문서의 본문을
    읽지 못해도 나머지는 저장하고, 읽지 못한 문서는 해시를 비워 다음 대조가 이어받는다.
    """
    try:
        collection_id, collection_name = docs.find_collection(options.docs_collection)
        summaries = docs.list_documents(collection_id)
    except Exception as exc:
        return SourceResult("failed", _error_kind(exc))
    try:
        prior = {view.ext_key: view.attrs for view in store.entities(repo_id, "doc")}
        rows: list[EntityRow] = []
        spent = 0
        cursor = ""
        error = ""
        for summary in sorted(summaries, key=lambda item: item.doc_id):
            before = prior.get(summary.doc_id, {})
            attrs = {
                "uuid": summary.uuid,
                "title": summary.title,
                "revision": summary.revision,
                "sha256": str(before.get("sha256", "")) if before.get("revision") == summary.revision else "",
                "updated_at": summary.updated_at,
            }
            if not attrs["sha256"]:
                if spent < options.detail_budget:
                    spent += 1
                    try:
                        detail = docs.get_document(summary.doc_id)
                    except ServiceError as exc:
                        error = error or _error_kind(exc)
                        cursor = cursor or summary.doc_id
                    else:
                        attrs = {
                            "uuid": detail.uuid,
                            "title": detail.title,
                            "revision": detail.revision,
                            "sha256": text_sha256(detail.text),
                            "updated_at": detail.updated_at,
                        }
                else:
                    cursor = cursor or summary.doc_id
            rows.append(EntityRow("doc", summary.doc_id, "open", attrs))
        apply("docs_collection", [EntityRow("docs_collection", collection_id, "open", {"name": collection_name})])
        apply("doc", rows)
    except Exception as exc:
        return SourceResult("failed", _error_kind(exc))
    return SourceResult("partial" if error else "ok", error, bool(cursor), cursor)


def _emit(
    log: _Log,
    now: _Now,
    source: str,
    result: str,
    duration_ms: int,
    correlation_id: str,
    api_calls: int,
    extra: Optional[dict[str, str]] = None,
) -> None:
    event: dict[str, Any] = {
        "ts": _stamp(now),
        "level": _LOG_LEVELS[result],
        "component": "sync",
        "source": source,
        "action": "sync",
        "result": result,
        "duration_ms": duration_ms,
        "correlation_id": correlation_id,
        "api_calls": api_calls,
    }
    log({**event, **(extra or {})})


def _run_source(
    store: HubStore,
    repo_id: int,
    ref: RepoRef,
    role: str,
    source: str,
    base_url: str,
    adapter: Optional[_AdapterT],
    work: Callable[[_AdapterT, _Apply], SourceResult],
    now: _Now,
    log: _Log,
    named_profile: bool,
    failure: str = "",
) -> SyncOutcome:
    """소스 하나를 대조하고 `sync_run` 한 줄과 로그 한 줄을 남긴다. `failure`는 어댑터를 만들지 못한 이유다."""
    source_id = store.source_id(role, base_url)
    run_id = store.start_run(source_id, repo_id, _stamp(now))
    started = time.monotonic()
    api_calls = 0
    outcome = SourceResult("ok", "")
    if failure:
        outcome = SourceResult("failed", failure)
    elif adapter is None:
        outcome = SourceResult("skipped", "no_token")
    else:
        calls_before = adapter.calls
        outcome = work(adapter, partial(_apply, store, source_id, repo_id, now))
        api_calls = adapter.calls - calls_before
    result, error_kind = outcome.result, outcome.error_kind
    store.finish_run(
        run_id, result, api_calls, error_kind, _stamp(now), truncated=outcome.truncated, cursor=outcome.cursor
    )
    _emit(
        log,
        now,
        source,
        result,
        int((time.monotonic() - started) * 1000),
        f"run-{run_id}",
        api_calls,
        {"error_kind": error_kind} if named_profile and error_kind else None,
    )
    return SyncOutcome(f"{ref.owner}/{ref.name}", source, result, api_calls, error_kind)


def _repo_tracker_workspace(store: HubStore, ref: RepoRef, env: Mapping[str, str]) -> str:
    """현재 경로의 설정을 우선하고, 없으면 다른 복제 경로의 설정을 확인한다."""
    if ref.tracker_workspace:
        return ref.tracker_workspace
    repo = next(
        (row for row in store.repos() if (row.forge, row.owner, row.name) == (ref.forge, ref.owner, ref.name)), None
    )
    if repo is None:
        return ""
    unreadable = False
    for path in repo.local_paths:
        if path_key(path) == path_key(ref.path) or not os.path.isdir(path):
            continue
        try:
            settings = resolve_settings(Path(path), env, exact_root=True)
        except (ValueError, OSError):
            unreadable = True
            continue
        if settings.hub_workspace:
            return settings.hub_workspace
    # 다른 경로의 설정을 판정하지 못했다면 이전 값을 보존한다.
    return repo.tracker_workspace if unreadable else ""


def _docs_outline_elsewhere(store: HubStore, ref: RepoRef, env: Mapping[str, str]) -> bool:
    """같은 저장소의 다른 복제본 중 `docs: outline`인 것이 있는가. 설정을 읽지 못한 복제본은 이전 대조 기록으로 판단한다."""
    repo = next(
        (row for row in store.repos() if (row.forge, row.owner, row.name) == (ref.forge, ref.owner, ref.name)), None
    )
    if repo is None:
        return False
    had_docs = store.last_source_id(repo.id, "docs") is not None
    for path in repo.local_paths:
        if path_key(path) == path_key(ref.path) or not os.path.isdir(path):
            continue
        try:
            other = resolve_settings(Path(path), env, exact_root=True)
        except (ValueError, OSError):
            if had_docs:
                return True
            continue
        if other.docs == "outline":
            return True
    return False


def _check_previous_sources(
    store: HubStore, repo_id: int, settings: Optional[RepoSettings], env: Mapping[str, str], *, forge: str
) -> None:
    for role, override, key in (
        (
            "forge",
            settings.forge_conn.url if settings else "",
            f"FORGE_LEDGER_{forge.upper()}_URL",
        ),
        ("tracker", settings.tracker_conn.url if settings else "", "FORGE_LEDGER_PLANE_URL"),
    ):
        url = (override or env.get(key, "")).strip()
        if not url:
            continue
        source = store.last_source(repo_id, role)
        if source is not None and source[1] != url_digest(url):
            raise RepoResolveError("저장소 등록 충돌: 같은 이름의 다른 연결은 지원하지 않습니다")


def _remote_name_candidate(remote: str, ref: RepoRef) -> bool:
    """설정 판독이 실패했을 때도 동명일 수 있는 경로를 보수적으로 찾는다."""
    if is_local_path_remote(remote):
        return False
    try:
        if "://" in remote:
            parsed = urllib.parse.urlsplit(remote)
            if parsed.scheme not in ("ssh", "http", "https"):
                return False
            http = parsed.scheme in ("http", "https")
            path = parsed.path.strip("/")
        else:
            match = _SCP_RE.match(remote)
            if match is None:
                return False
            http = False
            path = match.group("path").strip("/")
    except ValueError:
        return False
    if path.endswith(".git"):
        path = path[:-4].rstrip("/")
    expected = f"{ref.owner}/{ref.name}"
    return path == expected or (http and path.endswith("/" + expected))


def registration_ref(
    store: HubStore,
    ref: RepoRef,
    env: Mapping[str, str],
    *,
    settings: Optional[RepoSettings] = None,
    registry: Sequence[str] = (),
) -> RepoRef:
    """기존 경로의 역할과 다른 복제본의 연결을 확인한다. 호출자는 대조 잠금을 보유한다."""
    rows = store.repos()
    current = path_key(ref.path)
    path_rows = [row for row in rows if current in map(path_key, row.local_paths)]
    switch = bool(
        len(path_rows) == 1
        and path_rows[0].forge != ref.forge
        and path_rows[0].tracker == ref.tracker
        and tuple(map(path_key, path_rows[0].local_paths)) == (current,)
        and settings is not None
        and settings.forge_explicit
    )
    if len(path_rows) > 1 or (not switch and any((row.owner, row.name) != (ref.owner, ref.name) for row in path_rows)):
        if settings is not None and settings.forge_explicit and any(row.forge != ref.forge for row in path_rows):
            raise RepoResolveError(_FORGE_CONFLICT)
        raise RepoResolveError("저장소 등록 충돌: 경로의 소속을 구분할 수 없습니다")
    explicit = (
        (ref.forge, ref.tracker) != ("gitea", "plane")
        or (settings is not None and settings.reason != "default")
        or (Path(ref.path) / ".ledger" / "ledger.yml").is_file()
    )
    if path_rows and not explicit:
        ref = replace(ref, forge=path_rows[0].forge, tracker=path_rows[0].tracker)
    matches = [row for row in rows if (row.owner, row.name) == (ref.owner, ref.name)]
    for row in matches:
        if switch and row == path_rows[0]:
            continue
        if row.forge != ref.forge or switch:
            raise RepoResolveError(_FORGE_CONFLICT)
        if row.tracker != ref.tracker:
            raise RepoResolveError(_TRACKER_CONFLICT)
    if switch:
        for path in {item for item in registry if path_key(item) != current}:
            known_row = next((row for row in rows if path_key(path) in map(path_key, row.local_paths)), None)
            if known_row is not None:
                if (known_row.owner, known_row.name) == (ref.owner, ref.name):
                    raise RepoResolveError(_FORGE_CONFLICT)
                continue
            if not Path(path).is_dir():
                continue
            try:
                remote = _git_remote_url(Path(path))
            except (RepoResolveError, OSError):
                continue
            if not _remote_name_candidate(remote, ref):
                continue
            try:
                other_ref = repo_ref(hub_settings(Path(path), env), remote, env=env)
            except (RepoResolveError, InvalidGitLabUrl, OSError, ValueError, UnsupportedError):
                raise RepoResolveError(_FORGE_CONFLICT) from None
            if (other_ref.owner, other_ref.name) == (ref.owner, ref.name):
                raise RepoResolveError(_FORGE_CONFLICT)
        return ref
    other_paths = {path for row in matches for path in row.local_paths if path_key(path) != current}
    if not path_rows:
        for row in matches:
            if any(not Path(path).is_dir() for path in row.local_paths):
                _check_previous_sources(store, row.id, settings, env, forge=ref.forge)
    known_paths = {path for row in rows for path in row.local_paths}
    known_keys = {path_key(path) for path in known_paths} | {current}
    other_paths.update(path for path in registry if path_key(path) not in known_keys)
    if other_paths:
        base_url = forge_credentials(ref.forge, connection_env(settings.forge_conn, env))[0] if settings else ""
        target_url = _git_remote_url(Path(ref.path))
        target_remote = (
            remote_identity(target_url, forge=ref.forge, base_url=base_url)
            if ref.forge == "gitlab"
            else normalize_remote(target_url)
        )
        for path in other_paths:
            if not Path(path).is_dir():
                continue
            try:
                remote = _git_remote_url(Path(path))
            except (RepoResolveError, OSError):
                if path in known_paths and not path_rows:
                    raise RepoResolveError("저장소 등록 충돌: 기존 연결을 확인할 수 없습니다") from None
                continue
            try:
                other = hub_settings(Path(path), env) if settings is not None else None
            except (RepoResolveError, OSError, ValueError, UnsupportedError):
                if path_rows and path in known_paths:
                    continue
                if _remote_name_candidate(remote, ref):
                    raise RepoResolveError("저장소 등록 충돌: 기존 연결을 확인할 수 없습니다") from None
                continue
            try:
                other_row = next((row for row in rows if path in row.local_paths), None)
                other_forge = (
                    other_row.forge
                    if other_row is not None and other is not None and not other.forge_explicit
                    else (other.forge if other else ref.forge)
                )
                other_base = (
                    forge_credentials(other_forge, connection_env(other.forge_conn, env))[0] if other else base_url
                )
                owner, name = parse_remote(remote, forge=other_forge, base_url=other_base)
            except (MissingForgeUrl, InvalidGitLabUrl):
                if path in {item for row in matches for item in row.local_paths} or (
                    _remote_name_candidate(remote, ref)
                ):
                    raise
                continue
            except (RepoResolveError, OSError, ValueError):
                if path in known_paths and not path_rows:
                    raise RepoResolveError("저장소 등록 충돌: 기존 연결을 확인할 수 없습니다") from None
                continue
            if (owner, name) != (ref.owner, ref.name):
                continue
            identity = (
                remote_identity(remote, forge=other_forge, base_url=other_base)
                if ref.forge == "gitlab"
                else normalize_remote(remote)
            )
            if identity != target_remote:
                raise RepoResolveError("저장소 등록 충돌: 같은 이름의 다른 연결은 지원하지 않습니다")
            if settings is not None and other is not None:
                try:
                    guard_command(other, "hub", "sync")
                except (RepoResolveError, OSError, ValueError, UnsupportedError):
                    if path_rows and path in known_paths:
                        continue
                    raise RepoResolveError("저장소 등록 충돌: 기존 연결을 확인할 수 없습니다") from None
                if (settings.forge_conn, settings.tracker_conn) != (other.forge_conn, other.tracker_conn):
                    raise RepoResolveError("저장소 등록 충돌: 같은 이름의 다른 연결은 지원하지 않습니다")
    return ref


def guard_repo_roles(ref: RepoRef, settings: RepoSettings) -> None:
    """현재 허브에서 사용할 수 없는 저장소 역할을 거부한다."""
    if ref.forge not in {"gitea", "gitlab"} or ref.tracker != "plane" or ref.forge != settings.forge:
        raise RepoResolveError("지원하지 않는 저장소 역할")


def register_repo(
    store: HubStore, ref: RepoRef, env: Mapping[str, str], *, settings: Optional[RepoSettings] = None
) -> tuple[int, str]:
    """경로를 저장소에 등록한다. (repo_id, 저장소의 Plane 워크스페이스)를 돌려준다."""
    ref = registration_ref(store, ref, env, settings=settings)
    workspace = _repo_tracker_workspace(store, ref, env)
    old = store.find_repo_by_path(ref.path)
    if old is not None and old.forge != ref.forge:
        ref = registration_ref(store, ref, env, settings=settings, registry=load_registry(store.path.parent))
        if (
            settings is None
            or not settings.forge_explicit
            or tuple(map(path_key, old.local_paths)) != (path_key(ref.path),)
            or old.tracker != ref.tracker
        ):
            raise RepoResolveError(_TRACKER_CONFLICT if old.tracker != ref.tracker else _FORGE_CONFLICT)
        try:
            store.change_repo_forge(old.id, ref.path, old.forge, ref.owner, ref.name, ref.forge)
        except ValueError:
            raise RepoResolveError(_FORGE_CONFLICT) from None
    return store.upsert_repo(ref.owner, ref.name, ref.path, workspace, forge=ref.forge, tracker=ref.tracker), workspace


def sync_repo(
    store: HubStore,
    ref: RepoRef,
    forge: Optional[ForgeAdapter],
    forge_url: str,
    pm: Optional[PmAdapter],
    pm_url: str,
    now: Callable[[], datetime],
    log: Callable[[dict[str, Any]], None],
    env: Mapping[str, str],
    *,
    settings: Optional[RepoSettings] = None,
    options: SyncOptions = SyncOptions(),
    docs: Optional[DocHubSource] = None,
    docs_url: str = "",
    docs_failure: str = "",
) -> list[SyncOutcome]:
    repo_id, workspace = register_repo(store, ref, env, settings=settings)
    named_profile = settings is not None and settings.profile != "default"
    outcomes = [
        _run_source(
            store,
            repo_id,
            ref,
            "forge",
            ref.forge,
            forge_url,
            forge,
            partial(_sync_forge, store, repo_id, ref, options),
            now,
            log,
            named_profile,
        )
    ]
    if ref.tracker_workspace:
        outcomes.append(
            _run_source(
                store,
                repo_id,
                ref,
                "tracker",
                ref.tracker,
                pm_url,
                pm,
                partial(_sync_tracker, store, repo_id, ref, options),
                now,
                log,
                named_profile,
            )
        )
    elif not workspace:
        _close_tracker_rows(store, repo_id, ref, pm_url, now, log)
    if not options.docs_collection and options.clean_docs and not options.collect_doc_pins:
        _close_docs_rows(store, repo_id, now)
    if options.docs_collection:
        outcomes.append(
            _run_source(
                store,
                repo_id,
                ref,
                "docs",
                "outline",
                docs_url,
                docs,
                partial(_sync_docs, store, repo_id, options),
                now,
                log,
                named_profile,
                docs_failure,
            )
        )
    return outcomes


def _close_docs_rows(store: HubStore, repo_id: int, now: _Now) -> None:
    """`docs: outline`를 끈 저장소에 남은 문서 행을 닫는다. Outline을 부르지 않고 `sync_run`도 남기지 않는다."""
    source_id = store.last_source_id(repo_id, "docs")
    if source_id is None:
        return
    for kind in ("doc", "docs_collection"):
        if store.entities(repo_id, kind):
            _apply(store, source_id, repo_id, now, kind, [])


def _close_tracker_rows(store: HubStore, repo_id: int, ref: RepoRef, pm_url: str, now: _Now, log: _Log) -> None:
    """`ledger.yml`이 모두 없어진 저장소에 남은 Plane 행을 닫는다.

    Plane을 부르지 않고 `sync_run`도 남기지 않는다. 닫을 때만 로그 한 줄을 남긴다.
    """
    kinds = ("cycle", "tracker_project", "work_item", "tracker_meta")
    if not any(store.entities(repo_id, kind) for kind in kinds):
        return
    source_id = store.source_id("tracker", pm_url)
    for kind in kinds:
        _apply(store, source_id, repo_id, now, kind, [])
    for link_source in ("plane_body_blocker", "plane_relation", "plane_doc_comment"):
        store.replace_links(repo_id, link_source, [])  # 닫은 작업을 가리키는 선후·고정 문서 관계도 비운다
    extra = {"repo": f"{ref.owner}/{ref.name}", "error_kind": "no_ledger"}
    _emit(log, now, ref.tracker, "skipped", 0, "", 0, extra)


def _record_missing_path(
    store: HubStore,
    path: str,
    now: _Now,
    log: _Log,
    env: Mapping[str, str],
) -> list[SyncOutcome]:
    """사라진 경로를 기록한다. 로그에는 경로 대신 `owner/name`을 쓴다.

    저장소의 경로가 모두 사라졌을 때만 소스마다 건너뛴 `sync_run`을 남긴다. 남은 복제본의 결과를 덮지 않기 위해서다.
    """
    extra = {"error_kind": "path_missing"}
    sources: list[tuple[str, str, int]] = []
    repo = store.find_repo_by_path(str(Path(path)))
    if repo is not None:
        extra["repo"] = f"{repo.owner}/{repo.name}"
        # `os.path.isdir`는 읽을 수 없는 경로에 예외를 내지 않는다.
        if not any(os.path.isdir(local_path) for local_path in repo.local_paths):
            try:
                profiles = load_profiles(env)
            except (ValueError, OSError):
                profiles = None
            standard = profiles is not None and not profiles.rules and not profiles.repos
            forge_url = env.get(f"FORGE_LEDGER_{repo.forge.upper()}_URL", "").strip()
            pm_url = env.get("FORGE_LEDGER_PLANE_URL", "").strip()
            for role, name, url, eligible in (
                ("forge", repo.forge, forge_url, repo.forge in ("gitea", "gitlab") and bool(forge_url)),
                ("tracker", repo.tracker, pm_url, repo.tracker == "plane" and bool(repo.tracker_workspace)),
                ("docs", "outline", "", False),  # 문서 소스는 이미 대조한 적이 있을 때만 기록한다
            ):
                source_id = store.last_source_id(repo.id, role)
                if source_id is None and standard and eligible:
                    source_id = store.source_id(role, url)
                if source_id is not None:
                    sources.append((role, name, source_id))
    if repo is None or not sources:
        _emit(log, now, "", "skipped", 0, "", 0, extra)
        return [SyncOutcome(extra.get("repo", path), "", "skipped", 0, "path_missing")]
    outcomes: list[SyncOutcome] = []
    for role, source, source_id in sources:
        run_id = store.start_run(source_id, repo.id, _stamp(now))
        store.finish_run(run_id, "skipped", 0, "path_missing", _stamp(now))
        _emit(log, now, source, "skipped", 0, f"run-{run_id}", 0, extra)
        outcomes.append(SyncOutcome(extra["repo"], source, "skipped", 0, "path_missing"))
    return outcomes


def path_failure(path: str, now: _Now, log: _Log) -> SyncOutcome:
    _emit(log, now, "", "failed", 0, "", 0)
    return SyncOutcome(path, "", "failed", 0, "error")


def invalid_gitlab_url(path: str, now: _Now, log: _Log) -> SyncOutcome:
    _emit(log, now, "gitlab", "failed", 0, "", 0, {"error_kind": "config"})
    return SyncOutcome(path, "gitlab", "failed", 0, "config")


def missing_forge_url(path: str, settings: RepoSettings, now: _Now, log: _Log) -> SyncOutcome:
    extra = {"error_kind": "no_token"} if settings.profile != "default" else None
    _emit(log, now, "gitlab", "skipped", 0, "", 0, extra)
    return SyncOutcome(path, "gitlab", "skipped", 0, "no_token")


def sync_paths(
    store: HubStore,
    paths: Sequence[str],
    make_forge: Callable[[], tuple[Optional[ForgeAdapter], str]],
    make_pm: Callable[[str], tuple[Optional[PmAdapter], str]],
    now: Callable[[], datetime],
    log: Callable[[dict[str, Any]], None],
    *,
    env: Mapping[str, str],
    explicit: bool = False,
    adapters_for: Optional[
        Callable[[RepoSettings], tuple[Optional[ForgeAdapter], str, Optional[PmAdapter], str]]
    ] = None,
    make_forge_settings: Optional[Callable[[RepoSettings], tuple[Optional[ForgeAdapter], str]]] = None,
    make_pm_settings: Optional[Callable[[RepoSettings], tuple[Optional[PmAdapter], str]]] = None,
    docs_for: Optional[Callable[[RepoSettings], tuple[Optional[DocHubSource], str]]] = None,
    full_commits: bool = False,
) -> list[SyncOutcome]:
    """경로들을 차례로 대조한다. 한 경로를 읽지 못해도 다음 경로는 대조한다."""
    # 어댑터는 호출 한도를 스스로 세므로 저장소끼리 같은 것을 쓴다.
    forge_for = lru_cache(maxsize=None)(make_forge)
    pm_for = lru_cache(maxsize=None)(make_pm)
    outcomes: list[SyncOutcome] = []
    for path in paths:
        root = Path(path)
        if not root.is_dir():
            outcomes.extend(_record_missing_path(store, path, now, log, env))
            continue
        try:
            settings = hub_settings(root, env)
            ref = hub_repo_ref(settings, env=env)
            ref = registration_ref(store, ref, env, settings=settings)
            guard_repo_roles(ref, settings)
        except InvalidGitLabUrl:
            if explicit:
                raise
            outcomes.append(invalid_gitlab_url(path, now, log))
            continue
        except MissingForgeUrl:
            outcomes.append(missing_forge_url(path, settings, now, log))
            continue
        except (RepoResolveError, OSError, ValueError, UnsupportedError):
            outcomes.append(path_failure(path, now, log))
            continue
        try:
            if adapters_for is not None:
                forge, forge_url, pm, pm_url = adapters_for(settings)
            else:
                forge, forge_url = make_forge_settings(settings) if make_forge_settings else forge_for()
                pm, pm_url = make_pm_settings(settings) if make_pm_settings else pm_for(ref.tracker_workspace)
        except (RepoResolveError, OSError, ValueError, ServiceError):
            if explicit or settings.profile == "default":
                raise
            outcomes.append(path_failure(path, now, log))
            continue
        options = SyncOptions(
            full_commits=full_commits,
            links_since_commit=settings.links_since_commit,
            docs_collection=settings.docs_collection if settings.docs == "outline" and docs_for is not None else "",
            collect_doc_pins=settings.docs == "outline",
            clean_docs=settings.docs != "outline" and not _docs_outline_elsewhere(store, ref, env),
        )
        docs, docs_url, docs_failure = None, "", ""
        if options.docs_collection and docs_for is not None:
            try:
                docs, docs_url = docs_for(settings)
            except (OSError, ValueError, ServiceError) as exc:  # 문서 연결만 못 만들었으면 나머지는 대조한다
                docs_failure = _error_kind(exc)
        try:
            outcomes.extend(
                sync_repo(
                    store,
                    ref,
                    forge,
                    forge_url,
                    pm,
                    pm_url,
                    now,
                    log,
                    env,
                    settings=settings,
                    options=options,
                    docs=docs,
                    docs_url=docs_url,
                    docs_failure=docs_failure,
                )
            )
        except (RepoResolveError, OSError, ValueError, ServiceError):
            if explicit:
                raise
            outcomes.append(path_failure(path, now, log))
    return outcomes


@contextmanager
def sync_lock(state_dir: Path) -> Iterator[bool]:
    """대조를 한 번에 하나만 돌리는 잠금. 이미 잠겨 있으면 기다리지 않고 False를 낸다."""
    privacy.make_dir(state_dir)
    with filelock.locked(state_dir / LOCK_NAME, blocking=False) as acquired:
        yield acquired


def json_logger(stream: TextIO) -> Callable[[dict[str, Any]], None]:
    """사건 하나를 JSON 한 줄로 쓴다."""

    def write(event: dict[str, Any]) -> None:
        stream.write(json.dumps(event, ensure_ascii=False) + "\n")
        stream.flush()

    return write


def worklog_full_due(state_dir: Path, now: datetime, pm_url: str) -> bool:
    try:
        data = json.loads((state_dir / "hub-worklog.json").read_text(encoding="utf-8"))
        previous = datetime.fromisoformat(data["at"])
        return (
            data.get("schema") != SCHEMA_VERSION
            or data.get("source_digest") != url_digest(pm_url)
            or now - previous >= timedelta(hours=HUB_FULL_EVERY_HOURS)
        )
    except (OSError, ValueError, TypeError, KeyError):
        return True


def mark_worklog_full(state_dir: Path, now: datetime, pm_url: str) -> None:
    privacy.make_dir(state_dir)
    path = state_dir / "hub-worklog.json"
    fd = privacy.open_file(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
        json.dump({"at": now.isoformat(), "source_digest": url_digest(pm_url), "schema": SCHEMA_VERSION}, stream)


def sync_worklog(
    store: HubStore, pm: Optional[WorklogStore], pm_url: str, now: _Now, log: _Log, full: bool
) -> SyncOutcome:
    source_id = store.source_id("worklog", pm_url)
    run_id = store.start_run(source_id, WORKSPACE_REPO_ID, _stamp(now))
    started = time.monotonic()
    calls = 0
    result, error_kind = "skipped", "no_token"
    if pm is not None:
        before = pm.calls
        try:
            today = now().astimezone(timezone.utc).date()
            upper = today + timedelta(days=1)
            month_index = today.year * 12 + today.month - 1 - (HUB_RECENT_MONTHS - 1)
            first = date(1970, 1, 1) if full else date(month_index // 12, month_index % 12 + 1, 1)
            entries = pm.list_entries(first, upper)
            rows = []
            for remote in entries:
                entry = remote.entry
                attrs = {
                    "at": entry.at,
                    "date": entry.local_date().isoformat(),
                    "month": entry.month(),
                    "author": remote.author,
                    "host": entry.host,
                    "source": entry.source,
                    "repo": entry.repo,
                    "item": entry.item,
                    "text": entry.text,
                }
                rows.append(EntityRow("worklog", entry.id, "open", attrs))
            months = {
                row.attrs["month"]
                for row in store.entities(WORKSPACE_REPO_ID, "worklog")
                if first.strftime("%Y-%m") <= row.attrs["month"] <= upper.strftime("%Y-%m")
            }
            stamp = _stamp(now)
            store.apply_kind(source_id, WORKSPACE_REPO_ID, "worklog", rows, stamp, close_missing=False)
            store.retire_worklog(source_id, {row.ext_key for row in rows}, months, stamp)
            if full:
                store.retire_other_worklog_sources(source_id, stamp)
            result, error_kind = "ok", ""
        except Exception as exc:
            result, error_kind = "failed", _error_kind(exc)
        calls = pm.calls - before
    store.finish_run(run_id, result, calls, error_kind, _stamp(now))
    _emit(log, now, "worklog", result, int((time.monotonic() - started) * 1000), f"run-{run_id}", calls)
    return SyncOutcome("workspace", "worklog", result, calls, error_kind)
