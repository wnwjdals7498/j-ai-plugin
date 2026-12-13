#!/usr/bin/env python3
"""Block secrets in `.ledger/` writes and protected MCP inputs."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, Optional, Sequence

_PLUGIN_ROOT = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _PLUGIN_ROOT:
    sys.path[:] = [_PLUGIN_ROOT, *(p for p in sys.path if p != _PLUGIN_ROOT)]

from ledger import hostmatch, oscompat, stdio  # noqa: E402
from ledger.secrets import find_secrets  # noqa: E402
from ledger.profiles import load_profiles  # noqa: E402

_FILE_WRITE_TOOLS = frozenset({"Write", "Edit", "MultiEdit"})
_DEFAULT_MCP_SERVERS = ("plane", "linear", "gitea", "gitlab", "outline")
# 설정된 Outline 주소 변수. 설치 옵션은 세션 시작 훅이 앞의 것으로 옮기지만, 훅 환경에는 둘 다 있을 수 있다.
_OUTLINE_URL_ENV = ("FORGE_LEDGER_OUTLINE_URL", "CLAUDE_PLUGIN_OPTION_OUTLINE_URL")
_HOST_PATTERN_NAME = "outline_host"
_UNDECODABLE_MESSAGE = "forge-ledger: 입력을 UTF-8로 읽지 못해 검사하지 못함"


def _is_ledger_path(file_path: str) -> bool:
    normalized = file_path.replace("\\", "/")
    return "/.ledger/" in normalized or normalized.startswith(".ledger/")


def _extract_file_texts(tool_input: dict[str, Any]) -> list[str]:
    texts: list[str] = []
    for key in ("content", "new_string"):
        val = tool_input.get(key)
        if isinstance(val, str):
            texts.append(val)
    edits = tool_input.get("edits")
    if isinstance(edits, list):
        for item in edits:
            if isinstance(item, dict):
                new_str = item.get("new_string")
                if isinstance(new_str, str):
                    texts.append(new_str)
    return texts


def _format_block_message(names: list[str]) -> str:
    return f"forge-ledger: 비밀값({', '.join(names)})이 있어 쓰기를 막았습니다"


def configured_outline_hosts(env: Mapping[str, str], profile_urls: Sequence[str] = ()) -> tuple[str, ...]:
    """설정된 Outline 주소에서 검사할 호스트를 모은다(포트 포함·제외). 같은 컴퓨터 주소와 빈 값은 뺀다."""
    return hostmatch.extract_hosts([*(env.get(name, "") for name in _OUTLINE_URL_ENV), *profile_urls])


def _string_values(value: Any) -> Iterator[str]:
    """JSON 값 안의 문자열만 차례로 낸다. 키 이름(`documentId` 같은 도구 스키마)은 검사하지 않는다."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _string_values(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _string_values(item)


def _mentions_host(texts: Iterator[str], hosts: Sequence[str]) -> bool:
    return any(hostmatch.contains_host(text, host) for text in texts for host in hosts)


def should_block(
    payload: dict[str, Any], extra_servers: Sequence[str] = (), outline_hosts: Sequence[str] = ()
) -> Optional[str]:
    """Return a block reason message if payload contains secrets in protected targets."""
    tool_name = payload.get("tool_name")
    tool_input = payload.get("tool_input")
    if not isinstance(tool_name, str) or not isinstance(tool_input, dict):
        return None

    found: set[str] = set()
    if tool_name in _FILE_WRITE_TOOLS:
        file_path = tool_input.get("file_path")
        if not isinstance(file_path, str) or not _is_ledger_path(file_path):
            return None
        texts = _extract_file_texts(tool_input)
        for text in texts:
            found.update(find_secrets(text))
        if _mentions_host(iter(texts), outline_hosts):
            found.add(_HOST_PATTERN_NAME)
    elif _matches_extra_server(tool_name, (*_DEFAULT_MCP_SERVERS, *extra_servers)):
        serialized = json.dumps(tool_input, ensure_ascii=False)
        found.update(find_secrets(serialized))
        if _mentions_host(_string_values(tool_input), outline_hosts):
            found.add(_HOST_PATTERN_NAME)
    else:
        return None

    if not found:
        return None
    return _format_block_message(sorted(found))


def _matches_extra_server(tool_name: str, extra_servers: Sequence[str]) -> bool:
    if not tool_name.startswith("mcp__"):
        return False
    server, _, _ = tool_name[5:].partition("__")
    return any(pattern and pattern.lower() in server.lower() for pattern in extra_servers)


def main() -> int:
    """Run PreToolUse hook; exit 2 when blocked, fail open (0) on any other error."""
    stdio.configure()
    stdio.restore_wrapper_env(os.environ)
    try:
        try:
            raw = sys.stdin.read()
        except UnicodeDecodeError:
            # Windows는 stdin을 UTF-8 strict로 읽는다. Linux는 지금처럼 말없이 통과한다.
            if oscompat.IS_NT:
                print(_UNDECODABLE_MESSAGE, file=sys.stderr)
            return 0
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            return 0
        extra_servers: Sequence[str] = ()
        profile_urls: Sequence[str] = ()
        tool_name = payload.get("tool_name")
        if isinstance(tool_name, str) and tool_name.startswith("mcp__"):
            try:
                loaded = load_profiles(os.environ)
                extra_servers = loaded.secret_check_mcp
                profile_urls = [
                    profile.docs_conn.url for profile in loaded.profiles.values() if profile.docs_conn.kind == "outline"
                ]
            except ValueError:
                pass
        reason = should_block(payload, extra_servers, configured_outline_hosts(os.environ, profile_urls))
    except Exception:
        return 0

    if reason is not None:
        print(reason, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
