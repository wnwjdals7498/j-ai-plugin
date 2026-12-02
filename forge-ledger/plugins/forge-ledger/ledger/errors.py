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
    }
    urls = {env.get("FORGE_LEDGER_PLANE_URL", ""), env.get("FORGE_LEDGER_GITEA_URL", "")}
    for conn in connections:
        urls.add(conn.url)
        if conn.token_env:
            values.add(env.get(conn.token_env, ""))
    hosts = set()
    for url in urls:
        url = url.strip()
        if url:
            values.update((url, url.rstrip("/")))
            try:
                hosts.add(urlsplit(url).netloc)
            except ValueError:
                pass
    single = " ".join(message.splitlines()).strip()
    alternatives = [(v.strip(), False) for v in values if v.strip()]
    alternatives.extend((host, True) for host in hosts if host and host not in values)
    alternatives.sort(key=lambda item: len(item[0]), reverse=True)
    patterns = [
        rf"(?<![\w.-]){re.escape(value)}(?![\w-]|\.\w)" if is_host else re.escape(value)
        for value, is_host in alternatives
    ]
    if patterns:
        single = re.sub("|".join(patterns), "[REDACTED]", single)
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
