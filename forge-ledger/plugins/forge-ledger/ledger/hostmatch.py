"""설정된 서버 호스트를 텍스트에서 찾는 공용 규칙. 커밋 트레일러 검사·오류 가리기·훅이 같이 쓴다."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from urllib.parse import unquote, urlsplit

# 공개 저장소에 적어도 되는 호스트. 같은 컴퓨터와 공개 서비스는 노출로 보지 않는다.
SAFE_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "github.com", "gitlab.com"})
SAFE_HOST_SUFFIXES: tuple[str, ...] = (".localhost", ".github.com", ".gitlab.com")


def is_safe_host(host: str) -> bool:
    lower = host.strip().lower().rstrip(".")
    return lower in SAFE_HOSTS or lower.endswith(SAFE_HOST_SUFFIXES)


def host_regex(host: str) -> str:
    """호스트 경계 정규식. 앞뒤가 호스트 이름의 일부(`wikipedia`, `wiki.com`, `documentId`)면 걸리지 않는다."""
    return rf"(?<![\w.-])(?i:{re.escape(host)})(?![\w-]|\.\w)"


def contains_host(text: str, host: str) -> bool:
    """`text` 또는 퍼센트 디코딩한 `text`에 `host`가 경계를 지켜 들어 있으면 참. 빈 호스트는 찾지 않는다."""
    host = host.strip()
    if not host:
        return False
    pattern = re.compile(host_regex(host))
    return pattern.search(text) is not None or pattern.search(unquote(text)) is not None


def extract_hosts(urls: Iterable[str]) -> tuple[str, ...]:
    """주소 목록에서 검사할 호스트(포트 없는 이름, 포트가 있으면 `이름:포트`도)를 소문자로 모은다.

    스킴 없는 주소(`wiki.example/x`)도 읽는다. 같은 컴퓨터·공개 서비스 호스트와 비어 있는 값은 뺀다.
    """
    hosts: list[str] = []
    for raw in urls:
        cleaned = raw.strip()
        if not cleaned:
            continue
        try:
            parsed = urlsplit(cleaned if "://" in cleaned or cleaned.startswith("//") else "//" + cleaned)
            hostname = (parsed.hostname or "").strip().lower()
        except ValueError:
            continue
        if not hostname or is_safe_host(hostname):
            continue
        netloc = parsed.netloc.rpartition("@")[2].strip().lower()
        for item in (hostname, netloc):
            if item and item not in hosts and not is_safe_host(item):
                hosts.append(item)
    return tuple(hosts)


def any_host_in(text: str, hosts: Sequence[str]) -> bool:
    return any(contains_host(text, host) for host in hosts)
