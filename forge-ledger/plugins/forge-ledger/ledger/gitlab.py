"""GitLab 프로젝트와 인증 정보의 읽기 경계."""

from __future__ import annotations

import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional

from ledger.adapters import RepoInfo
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
