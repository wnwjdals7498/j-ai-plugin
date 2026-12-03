"""GitLab 프로젝트와 인증 정보의 읽기 경계."""

from __future__ import annotations

import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional

from ledger.adapters import IssueInfo, PullInfo, RepoInfo, to_utc_iso
from ledger.errors import AuthError, ServiceError, UnavailableError
from ledger.forge_http import ForgeHTTP
from ledger.ratelimit import RateLimiter

_ENV_URL = "FORGE_LEDGER_GITLAB_URL"
_ENV_AUTH = "FORGE_LEDGER_GITLAB_TOKEN"


@dataclass(frozen=True)
class GitLabSettings:
    base_url: str
    token: str = field(repr=False)

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> GitLabSettings:
        values = []
        for key in (_ENV_URL, _ENV_AUTH):
            value = env.get(key, "").strip()
            if not value:
                raise ServiceError(f"설정 없음: {key}")
            values.append(value)
        return cls(*values)


class GitLabClient(ForgeHTTP):
    def __init__(
        self,
        settings: GitLabSettings,
        *,
        limiter: Optional[RateLimiter] = None,
        sleep: Callable[[float], None] = time.sleep,
        notify: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._settings = settings
        try:
            parsed = urllib.parse.urlsplit(settings.base_url.rstrip("/"))
            if not parsed.hostname:
                raise ValueError
            parsed.port
        except ValueError:
            raise self._url_error() from None
        self._init_http(settings.base_url, limiter, sleep, notify)

    def _url_error(self) -> Exception:
        return ServiceError(f"설정 오류: {_ENV_URL}")

    def _status_error(self, status: int) -> Exception:
        if status in (401, 403):
            return AuthError("GitLab 토큰 확인 필요")
        if 300 <= status < 400:
            return ServiceError(f"HTTP {status}: 프로젝트 경로가 바뀌었을 수 있음, 원격 주소 확인")
        if status == 404:
            return ServiceError("HTTP 404: 프로젝트 경로와 토큰의 프로젝트 접근 확인 필요")
        if status == 429 or 500 <= status <= 599:
            return UnavailableError(f"GitLab 요청 실패: HTTP {status}")
        return ServiceError(f"GitLab 요청 오류: HTTP {status}")

    def _connection_error(self, exc: Exception) -> Exception:
        return UnavailableError("GitLab 연결 실패")

    def _request_error(self) -> Exception:
        return ServiceError("GitLab 요청 구성 오류: 주소와 토큰 형식 확인 필요")

    def _json_error(self) -> Exception:
        return ServiceError("GitLab 응답 JSON 파싱 실패")

    def _get(self, path: str, query: Optional[dict[str, str]] = None) -> tuple[Any, Optional[str]]:
        return self._get_http(
            path,
            query,
            prefix="/api/v4",
            response_header="X-Next-Page",
            service="GitLab",
            headers={"PRIVATE-TOKEN": self._settings.token, "Accept": "application/json"},
        )

    @staticmethod
    def _object(value: Any) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ServiceError("GitLab 응답 형식 오류")
        return value

    @staticmethod
    def _text(data: dict[str, Any], key: str) -> str:
        value = data.get(key)
        return value if isinstance(value, str) else ""

    def get_repo(self, owner: str, name: str) -> RepoInfo:
        path = urllib.parse.quote(owner + "/" + name, safe="")
        data, _ = self._get("/projects/" + path)
        repo = self._object(data)
        return RepoInfo(
            full_name=self._text(repo, "path_with_namespace"),
            default_branch=self._text(repo, "default_branch"),
            html_url=self._text(repo, "web_url"),
        )

    def whoami(self) -> str:
        data, _ = self._get("/user")
        return self._text(self._object(data), "username")

    def _pages(
        self,
        path: str,
        query: dict[str, str],
        limit: Optional[int] = None,
        *,
        per_page: int = 50,
        max_pages: Optional[int] = None,
    ) -> list[dict[str, Any]]:
        if per_page <= 0 or (limit is not None and limit <= 0) or (max_pages is not None and max_pages <= 0):
            return []
        size = min(per_page, limit) if limit is not None else per_page
        page = 1
        requests = 0
        result: list[dict[str, Any]] = []
        while True:
            data, next_page = self._get(path, {**query, "page": str(page), "per_page": str(size)})
            if not isinstance(data, list):
                raise ServiceError("GitLab 목록 응답 형식 오류")
            result.extend(self._object(row) for row in data)
            requests += 1
            if limit is not None and len(result) >= limit:
                return result[:limit]
            if max_pages is not None and requests >= max_pages:
                return result
            if next_page is None:
                if len(data) < size:
                    return result
                page += 1
            elif next_page == "":
                return result
            elif not next_page.isascii() or not next_page.isdecimal() or int(next_page) <= page:
                raise ServiceError("GitLab 다음 쪽 번호 오류")
            else:
                page = int(next_page)

    @staticmethod
    def _number(data: dict[str, Any]) -> int:
        value = data.get("iid")
        if isinstance(value, bool) or not isinstance(value, int):
            raise ServiceError("GitLab 번호 형식 오류")
        return value

    @staticmethod
    def _created_at(data: dict[str, Any]) -> str:
        try:
            return to_utc_iso(GitLabClient._text(data, "created_at"))
        except ValueError:
            raise ServiceError("GitLab 시각 형식 오류") from None

    def _open_mrs(self, owner: str, name: str) -> list[dict[str, Any]]:
        path = urllib.parse.quote(owner + "/" + name, safe="")
        return self._pages("/projects/" + path + "/merge_requests", {"state": "opened", "scope": "all"})

    def list_open_issues(self, owner: str, name: str) -> list[IssueInfo]:
        path = urllib.parse.quote(owner + "/" + name, safe="")
        rows = self._pages("/projects/" + path + "/issues", {"state": "opened", "scope": "all"})
        result = []
        for row in rows:
            labels = row.get("labels")
            if labels is None:
                labels = []
            if not isinstance(labels, list) or any(not isinstance(label, str) for label in labels):
                raise ServiceError("GitLab 라벨 형식 오류")
            result.append(IssueInfo(self._number(row), self._text(row, "title"), tuple(labels), self._created_at(row)))
        return result

    def list_open_pulls(self, owner: str, name: str) -> list[PullInfo]:
        result = []
        for row in self._open_mrs(owner, name):
            draft = row.get("draft")
            if draft is None:
                draft = False
            if not isinstance(draft, bool):
                raise ServiceError("GitLab 초안 형식 오류")
            result.append(PullInfo(self._number(row), self._text(row, "title"), draft, self._created_at(row)))
        return result
