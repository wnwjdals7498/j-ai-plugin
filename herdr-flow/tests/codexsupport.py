"""Codex(rust-v0.177.4)가 훅 결과를 판정하는 규칙의 흉내. `codex-rs/hooks/src/` 기준이다.

- SessionStart(`events/session_start.rs`의 `parse_completed`): 종료 코드 0에서 stdout이 비면 통과, 출력 형식에 맞는 JSON
  객체면 `hookSpecificOutput.additionalContext`가 문맥이 된다. 아니고 `{`·`[`로 시작하면 실패, 그 밖의 글은 그대로 문맥이다.
- 출력 형식(`schema.rs`의 `SessionStartCommandOutputWire`, `engine/output_parser.rs`): 모르는 필드는 거부한다.
- PreToolUse(`events/pre_tool_use.rs`): 종료 코드 0에 출력이 없으면 통과, 2에 stderr 사유가 있으면 차단, 나머지는 훅 실패다.
"""
import json

INVALID_SESSION_START = 'hook returned invalid session start JSON output'
NONE_TYPE = type(None)
UNIVERSAL = {'continue': bool, 'stopReason': (str, NONE_TYPE), 'suppressOutput': bool, 'systemMessage': (str, NONE_TYPE)}


def _looks_like_json(text):
    return text.lstrip().startswith(('{', '['))


def _parse_session_start(text):
    try:
        body = json.loads(text)
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    fields = dict(UNIVERSAL, hookSpecificOutput=(dict, NONE_TYPE))
    if any(key not in fields or not isinstance(value, fields[key]) for key, value in body.items()):
        return None
    special = body.get('hookSpecificOutput')
    if special is not None:
        if set(special) - {'hookEventName', 'additionalContext'} or special.get('hookEventName') != 'SessionStart':
            return None
        if not isinstance(special.get('additionalContext'), (str, NONE_TYPE)):
            return None
    return body


def session_start(returncode, stdout):
    """(상태, 오류 글, 모델 문맥에 들어가는 글 목록). 상태는 completed·stopped·failed."""
    if returncode != 0:
        return 'failed', 'hook exited with code %d' % returncode, []
    text = stdout.decode('utf-8', 'replace')
    if not text.strip():
        return 'completed', None, []
    body = _parse_session_start(text.strip())
    if body is not None:
        context = (body.get('hookSpecificOutput') or {}).get('additionalContext')
        status = 'completed' if body.get('continue', True) else 'stopped'
        return status, None, [] if context is None else [context]
    if _looks_like_json(text):
        return 'failed', INVALID_SESSION_START, []
    return 'completed', None, [text.strip()]


def pre_tool_use(returncode, stdout, stderr):
    """passed·blocked·failed. herdr-flow는 Codex에 출력 있는 성공을 내지 않으므로 그 갈래는 `output`으로 구분만 한다."""
    if returncode == 0:
        return 'output' if stdout.decode('utf-8', 'replace').strip() else 'passed'
    if returncode == 2 and stderr.decode('utf-8', 'replace').strip():
        return 'blocked'
    return 'failed'
