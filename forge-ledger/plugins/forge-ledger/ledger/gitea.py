"""Gitea 읽기 클라이언트(ForgeAdapter 구현)."""

from __future__ import annotations

from ledger.errors import AuthError, ServiceError, UnavailableError

import time
import urllib.error
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional

from ledger.adapters import (
    COMMIT_PAGE_SIZE,
    DEFAULT_MAX_COMMIT_PAGES,
    CommitInfo,
    CommitList,
    IssueInfo,
    PullInfo,
    RepoInfo,
    RunInfo,
    is_valid_commit_ref,
    parse_run_path,
    to_utc_iso,
    walk_commit_pages,
)
from ledger.ratelimit import RateLimiter
from ledger.forge_http import ForgeHTTP
from ledger.secrets import find_secrets

_ENV_URL = "FORGE_LEDGER_GITEA_URL"
_ENV_AUTH = "FORGE_LEDGER_GITEA_TOKEN"  # 환경 변수 이름
_PAGE_SIZE = 50
_FORMAT_ERROR = "Gitea 응답 형식 오류"


class GiteaError(ServiceError):
    """Gitea API 요청 중 발생한 일반 오류."""


class GiteaConflict(GiteaError):
    """Gitea가 HTTP 409로 답했다. 커밋 목록에서는 빈 저장소를 뜻한다."""


class GiteaAuthError(GiteaError, AuthError):
    """Gitea API 인증 또는 권한 오류."""


class GiteaUnavailable(GiteaError, UnavailableError):
    """Gitea 연결 실패 또는 재시도 후에도 복구되지 않은 서버/속도 오류."""


@dataclass(frozen=True)
class GiteaSettings:
    """Gitea API 접속 설정."""

    base_url: str
    token: str = field(repr=False)

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> GiteaSettings:
        values: list[str] = []
        for key in (_ENV_URL, _ENV_AUTH):
            raw = env.get(key, "").strip()
            if not raw:
                raise GiteaError(f"설정 없음: {key}")
            values.append(raw)
        url, token = values
        return cls(base_url=url, token=token)


def _seg(value: str) -> str:
    return urllib.parse.quote(value, safe="")


def _object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise GiteaError(_FORMAT_ERROR)
    return value


def _objects(value: Any) -> list[dict[str, Any]]:
    """객체 목록. Gitea가 빈 목록을 null로 주는 경우는 빈 목록으로 본다."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise GiteaError(_FORMAT_ERROR)
    return [_object(entry) for entry in value]


def _text(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    return value if isinstance(value, str) else ""


def _time(data: dict[str, Any], key: str) -> str:
    try:
        return to_utc_iso(_text(data, key))
    except ValueError:
        raise GiteaError(_FORMAT_ERROR) from None


def _number(data: dict[str, Any], key: str) -> int:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise GiteaError(_FORMAT_ERROR)
    return value


def _issue_info(data: dict[str, Any]) -> IssueInfo:
    return IssueInfo(
        number=_number(data, "number"),
        title=_text(data, "title"),
        labels=tuple(_text(label, "name") for label in _objects(data.get("labels"))),
        created_at=_time(data, "created_at"),
    )


def _pull_info(data: dict[str, Any]) -> PullInfo:
    return PullInfo(
        number=_number(data, "number"),
        title=_text(data, "title"),
        draft=bool(data.get("draft")),
        created_at=_time(data, "created_at"),
        body=_text(data, "body"),
    )


def _commit_info(data: dict[str, Any]) -> CommitInfo:
    sha = _text(data, "sha")
    if not sha:
        raise GiteaError(_FORMAT_ERROR)
    detail = data.get("commit")
    commit = _object(detail) if detail is not None else {}
    author = commit.get("author")
    author_data = _object(author) if author is not None else {}
    return CommitInfo(
        sha=sha,
        message=_text(commit, "message"),
        author=_text(author_data, "name"),
        authored_at=_time(author_data, "date"),
        parents=tuple(_text(parent, "sha") for parent in _objects(data.get("parents"))),
        url=_text(data, "html_url"),
    )


def _run_info(data: dict[str, Any]) -> RunInfo:
    workflow, ref = parse_run_path(_text(data, "path"))
    return RunInfo(
        run_id=_number(data, "id"),
        run_number=_number(data, "run_number"),
        event=_text(data, "event"),
        status=_text(data, "status"),
        conclusion=_text(data, "conclusion"),
        workflow=workflow,
        ref=ref,
        head_sha=_text(data, "head_sha"),
        pull_numbers=tuple(_number(pull, "number") for pull in _objects(data.get("pull_requests"))),
        started_at=_time(data, "started_at"),
    )


class GiteaClient(ForgeHTTP):
    """표준 라이브러리 urllib 기반 Gitea API 읽기 클라이언트."""

    def __init__(
        self,
        settings: GiteaSettings,
        *,
        limiter: Optional[RateLimiter] = None,
        sleep: Callable[[float], None] = time.sleep,
        notify: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._settings = settings
        self._init_http(settings.base_url, limiter, sleep, notify)

    def _url_error(self) -> Exception:
        return GiteaError(f"설정 오류: {_ENV_URL}")

    def _status_error(self, status: int) -> Exception:
        if status in (401, 403):
            return GiteaAuthError("Gitea 토큰 확인 필요")
        if status == 429 or 500 <= status <= 599:
            return GiteaUnavailable(f"Gitea 요청 실패: HTTP {status}")
        if status == 409:
            return GiteaConflict("Gitea 요청 오류: HTTP 409")
        return GiteaError(f"Gitea 요청 오류: HTTP {status}")

    def _connection_error(self, exc: Exception) -> Exception:
        raw_reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        detail = self._sanitize(str(raw_reason))
        return GiteaUnavailable(f"Gitea 연결 실패: {detail}" if detail else "Gitea 연결 실패")

    def _request_error(self) -> Exception:
        return GiteaError("Gitea 요청 구성 오류: 주소와 토큰 형식 확인 필요")

    def _json_error(self) -> Exception:
        return GiteaError("Gitea 응답 JSON 파싱 실패")

    def _sanitize(self, text: str) -> str:
        token = self._settings.token
        cleaned = text.replace(token, "[REDACTED]") if token else text
        if find_secrets(cleaned):
            return ""
        return cleaned.strip()

    def _get(self, path: str, query: Optional[dict[str, str]] = None) -> tuple[Any, Optional[str]]:
        return self._get_http(
            path,
            query,
            prefix="/api/v1",
            response_header="X-Total-Count",
            service="Gitea",
            headers={"Authorization": f"token {self._settings.token}", "Accept": "application/json"},
        )

    def _list_paginated(self, path: str, query: dict[str, str]) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        page = 1
        while True:
            data, total = self._get(path, {**query, "page": str(page), "limit": str(_PAGE_SIZE)})
            batch = _objects(data)
            items.extend(batch)
            if len(batch) < _PAGE_SIZE:
                break
            if total is not None and total.isdecimal() and len(items) >= int(total):
                break
            page += 1
        return items

    def _repo_path(self, owner: str, name: str) -> str:
        return f"/repos/{_seg(owner)}/{_seg(name)}"

    def whoami(self) -> str:
        data, _ = self._get("/user")
        return _text(_object(data), "login")

    def get_repo(self, owner: str, name: str) -> RepoInfo:
        data, _ = self._get(self._repo_path(owner, name))
        repo = _object(data)
        return RepoInfo(
            full_name=_text(repo, "full_name"),
            default_branch=_text(repo, "default_branch"),
            html_url=_text(repo, "html_url"),
        )

    def list_open_issues(self, owner: str, name: str) -> list[IssueInfo]:
        path = f"{self._repo_path(owner, name)}/issues"
        return [_issue_info(d) for d in self._list_paginated(path, {"state": "open", "type": "issues"})]

    def list_open_pulls(self, owner: str, name: str) -> list[PullInfo]:
        path = f"{self._repo_path(owner, name)}/pulls"
        return [_pull_info(d) for d in self._list_paginated(path, {"state": "open"})]

    def list_runs(self, owner: str, name: str, limit: int = 50) -> list[RunInfo]:
        data, _ = self._get(f"{self._repo_path(owner, name)}/actions/runs", {"limit": str(limit)})
        return [_run_info(d) for d in _objects(_object(data).get("workflow_runs"))]

    def list_default_branch_commits(
        self, owner: str, name: str, since_sha: str = "", max_pages: int = DEFAULT_MAX_COMMIT_PAGES
    ) -> CommitList:
        if max_pages <= 0:
            return CommitList(truncated=True)
        path = f"{self._repo_path(owner, name)}/commits"
        fetched = 0
        head = ""  # 1쪽 첫 커밋. 2쪽부터 이 커밋에서 시작해 순회 중 push로 쪽이 밀리지 않게 한다.

        def fetch_page(page: int) -> tuple[list[CommitInfo], bool]:
            nonlocal fetched, head
            query = {"stat": "false", "verification": "false", "files": "false"}
            if head:
                query["sha"] = head  # 1쪽은 sha를 생략해 저장소 조회 없이 기본 브랜치를 읽는다
            query["page"] = str(page)
            query["limit"] = str(COMMIT_PAGE_SIZE)
            try:
                data, total = self._get(path, query)
            except GiteaConflict:
                if page == 1:
                    return [], False  # 빈 저장소
                raise
            batch = [_commit_info(d) for d in _objects(data)]
            if page == 1 and batch:
                head = batch[0].sha
            fetched += len(batch)
            if not batch:
                return batch, False
            if total is not None and total.isascii() and total.isdecimal():
                return batch, fetched < int(total)
            return batch, len(batch) >= COMMIT_PAGE_SIZE

        return walk_commit_pages(fetch_page, since_sha, max_pages)

    def get_commit(self, owner: str, name: str, sha: str) -> CommitInfo:
        if not is_valid_commit_ref(sha):
            raise GiteaError("커밋 sha 형식 오류")
        query = {"stat": "false", "verification": "false", "files": "false"}
        data, _ = self._get(f"{self._repo_path(owner, name)}/git/commits/{_seg(sha)}", query)
        return _commit_info(_object(data))
