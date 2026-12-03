"""서비스 종류와 무관한 오류 계층."""

import re
from typing import Mapping, Sequence
from urllib.parse import urlsplit

from ledger.profiles import Connection
from ledger.secrets import find_secrets


def redact_connection_error(message: str, env: Mapping[str, str], connections: Sequence[Connection]) -> str:
    values = {
        env.get("FORGE_LEDGER_PLANE_TOKEN", ""),
        env.get("FORGE_LEDGER_GITEA_TOKEN", ""),
        env.get("FORGE_LEDGER_GITLAB_TOKEN", ""),
    }
    urls = {
        env.get("FORGE_LEDGER_PLANE_URL", ""),
        env.get("FORGE_LEDGER_GITEA_URL", ""),
        env.get("FORGE_LEDGER_GITLAB_URL", ""),
    }
    for conn in connections:
        urls.add(conn.url)
        if conn.token_env:
            values.add(env.get(conn.token_env, ""))
    hosts: set[str] = set()
    addresses: set[str] = set()
    for url in urls:
        url = url.strip()
        if url:
            addresses.update((url, url.rstrip("/")))
            try:
                parsed = urlsplit(url)
                hosts.add(parsed.netloc)
                if parsed.hostname:
                    hosts.add(parsed.hostname)
            except ValueError:
                pass
    single = " ".join(message.splitlines()).strip()
    alternatives = [(len(value.strip()), re.escape(value.strip())) for value in values if value.strip()]
    alternatives.extend((len(url), rf"(?i:{re.escape(url)})") for url in addresses if url)
    alternatives.extend((len(host), rf"(?<![\w.-])(?i:{re.escape(host)})(?![\w-]|\.\w)") for host in hosts if host)
    if alternatives:
        pattern = "|".join(expr for _, expr in sorted(alternatives, reverse=True))
        single = re.sub(pattern, "[REDACTED]", single)
    if find_secrets(single):
        return "오류 메시지에 민감 정보가 포함되어 생략함"
    return single or "알 수 없는 오류"


class ServiceError(Exception):
    """서비스 요청 실패. 문구에 주소·토큰을 넣지 않는다."""


class AuthError(ServiceError):
    """인증 또는 권한 실패."""


class UnavailableError(ServiceError):
    """서비스 연결 실패."""


class ConflictError(ServiceError):
    """수정 충돌."""


class DuplicateError(ServiceError):
    """중복 항목."""

    existing_id: str


class UnsupportedError(ServiceError):
    """지원하지 않는 기능."""


class WorklogProjectMissing(ServiceError):
    """작업 일지 프로젝트가 없음."""


class FlowError(Exception):
    """작업 흐름 규칙 위반 또는 상태 오류."""


class SecretFound(FlowError):
    """문서 본문에서 비밀값 패턴이 감지되었을 때 발생한다."""


class WorkError(Exception):
    """작업 명령의 규칙 위반."""
