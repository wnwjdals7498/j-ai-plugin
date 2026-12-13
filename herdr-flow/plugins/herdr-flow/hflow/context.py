"""컨텍스트 사용률 측정(설계서 5.1): 토큰 수는 모델 자기 보고가 아니라 실측값에서 읽는다.

- headless: `claude -p --output-format stream-json`의 `assistant` 줄에 든 `message.usage`.
- herdr 패널의 claude: 세션 transcript(JSONL)의 마지막 `assistant` 줄. 경로는 L1 훅이 받은 `transcript_path`를 데몬에 남긴 것이다.

사용률 = (마지막 한 턴의 입력 토큰 + 캐시 생성 + 캐시 읽기) / 모델 컨텍스트 한도. 누적 합이 아니라 마지막 요청 하나의 값이다
(요청마다 앞선 대화 전체가 다시 들어가므로 그 값이 곧 지금 컨텍스트 크기다). 서브에이전트(사이드체인)의 턴은 따로 센다.
"""
from __future__ import annotations

import json
from collections import namedtuple

Reading = namedtuple('Reading', 'tokens output')   # 컨텍스트 토큰, 마지막 턴의 출력 토큰

# 데몬과 L1 훅이 세션 폴더(`<큐 폴더>/runs/<세션 id>/`)로 주고받는 파일 이름
RUNS_DIR = 'runs'
TRANSCRIPT_FILE = 'transcript.path'   # 훅 -> 데몬: 훅 입력의 transcript_path
NOTICE_FILE = 'notice.json'           # 데몬 -> 훅: 도구 결과 옆에 붙일 안내 {"kind": ..., "text": ...}
NOTICE_SEEN = 'notice.seen'           # 훅 -> 데몬: 안내를 붙인 횟수

INPUT_KEYS = ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens')
TAIL_BYTES = 512 * 1024


def _count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _reading(entry):
    """`assistant` 줄 하나에서 Reading. 사용량이 없거나 0이면 None."""
    message = entry.get('message')
    usage = message.get('usage') if isinstance(message, dict) else None
    if not isinstance(usage, dict):
        return None
    tokens = sum(_count(usage.get(key)) for key in INPUT_KEYS)
    return Reading(tokens, _count(usage.get('output_tokens'))) if tokens else None


def from_stream_line(line):
    """stream-json 한 줄에서 Reading(주 대화의 assistant 줄만). 그 밖은 None."""
    try:
        entry = json.loads(line)
    except (TypeError, ValueError):
        return None
    if not isinstance(entry, dict) or entry.get('type') != 'assistant' or entry.get('parent_tool_use_id'):
        return None
    return _reading(entry)


def from_transcript(path, tail_bytes=TAIL_BYTES):
    """transcript 파일 끝부분에서 마지막 주 대화 `assistant` 줄의 Reading. 없거나 읽을 수 없으면 None."""
    try:
        with open(str(path), 'rb') as stream:
            stream.seek(0, 2)
            size = stream.tell()
            start = max(0, size - tail_bytes)
            stream.seek(start)
            raw = stream.read()
    except OSError:
        return None
    lines = raw.decode('utf-8', errors='replace').splitlines()
    if start > 0 and lines:
        lines = lines[1:]            # 잘린 첫 줄
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue                  # 쓰는 중이라 잘린 마지막 줄 등
        if not isinstance(entry, dict) or entry.get('type') != 'assistant' or entry.get('isSidechain'):
            continue
        reading = _reading(entry)
        if reading:
            return reading
    return None


def limit_for(model, params):
    """모델의 컨텍스트 한도(토큰). `CONTEXT_LIMITS`(모델 이름 조각 -> 한도)에서 처음 맞는 것, 없으면 `CONTEXT_LIMIT`."""
    table = parse_limits(params.get('CONTEXT_LIMITS'))
    name = model or ''
    for key, value in table.items():
        if key in name:
            return value
    return int(params['CONTEXT_LIMIT'])


def parse_limits(text):
    """`CONTEXT_LIMITS` 문자열(JSON 객체)을 {모델 이름 조각: 한도}로. 비면 {}, 형식이 틀리면 ValueError."""
    if not text:
        return {}
    data = json.loads(text) if isinstance(text, str) else text
    if not isinstance(data, dict):
        raise ValueError('CONTEXT_LIMITS는 {"모델 이름 조각": 토큰 수} 객체여야 한다')
    table = {}
    for key, value in data.items():
        if not isinstance(key, str) or not key or isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError('CONTEXT_LIMITS의 항목이 올바르지 않다: %r: %r' % (key, value))
        table[key] = value
    return table


def percent(tokens, limit):
    return round(100.0 * tokens / limit, 1)


def sub_stage(pct, params):
    """서브의 단계: kill(강제 종료) | hard(인계 지시) | soft(기록) | None."""
    if pct >= params['SUB_KILL_LIMIT']:
        return 'kill'
    if pct >= params['SUB_HARD_LIMIT']:
        return 'hard'
    if pct >= params['SUB_SOFT_LIMIT']:
        return 'soft'
    return None


def main_stage(pct, params):
    """메인의 단계: soft(마무리 뒤 종료 지시) | None."""
    return 'soft' if pct >= params['MAIN_LIMIT'] else None
