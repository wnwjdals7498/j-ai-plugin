"""튜닝 파라미터 기본값(설계서 13장)을 한 곳에 모은다.

덮어쓰는 순서: 이 파일의 기본값 < `<큐 폴더>/config.json` < 환경 변수 `HFLOW_<이름>`.
시간은 초, 한도는 %다. `BACKOFF`는 환경 변수에서 `60,300,900`처럼 쉼표로 적는다.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULTS = {
    # 13장 표 그대로
    'SUB_SOFT_LIMIT': 60,
    'SUB_HARD_LIMIT': 80,
    'SUB_KILL_LIMIT': 90,
    'MAIN_LIMIT': 60,
    'IDLE_TIMEOUT': 600,
    'LEASE_TTL': 900,
    'MAX_ATTEMPTS': 3,
    'MAX_HANDOFFS': 2,
    'BACKOFF': [60, 300, 900],
    'MAIN_PERMISSION_WAIT': 300,
    'SUMMARY_MAX': 30,
    'PROPOSAL_BATCH': 5,
    'EVENT_COALESCE': 120,
    'MAX_WORKERS': 3,
    'BULK_DELETE_THRESHOLD': 20,
    # 설계서 밖에서 2단계가 더한 값
    'REASON_MAX': 60,       # proposals.reason 글자 수(스키마 CHECK와 같다)
    'DECISION_MAX': 200,    # decisions.log 한 줄·취소/반려 사유 글자 수
    'PERMIT_TTL': 900,      # 일회성 허용 토큰 유효 시간
    'BUSY_TIMEOUT': 30,     # SQLite 쓰기 잠금 대기
    'REPEAT_FATAL': 2,      # ACCEPTANCE_FAILED·SCOPE_VIOLATION이 이 횟수째 연속이면 치명
}

# 스키마 CHECK가 30·60자로 고정이라 이 값은 낮출 수만 있다.
HARD_CEILING = {'SUMMARY_MAX': 30, 'REASON_MAX': 60}
PERCENT_KEYS = ('SUB_SOFT_LIMIT', 'SUB_HARD_LIMIT', 'SUB_KILL_LIMIT', 'MAIN_LIMIT')


class ParamsError(ValueError):
    pass


def _positive_int(name, value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value or value < 1:
        raise ParamsError('%s는 1 이상의 정수여야 한다: %r' % (name, value))
    return int(value)


def _coerce(name, value):
    if name == 'BACKOFF':
        if isinstance(value, str):
            value = [part for part in value.replace(' ', '').split(',') if part]
            try:
                value = [int(part) for part in value]
            except ValueError:
                raise ParamsError('BACKOFF는 쉼표로 구분한 정수여야 한다')
        if not isinstance(value, list) or not value:
            raise ParamsError('BACKOFF는 비어 있지 않은 정수 목록이어야 한다')
        return [_positive_int('BACKOFF', item) for item in value]
    if isinstance(value, str):
        try:
            value = int(value.strip())
        except ValueError:
            raise ParamsError('%s는 정수여야 한다: %r' % (name, value))
    return _positive_int(name, value)


def load(flow_dir=None, env=None):
    """기본값에 config.json과 환경 변수를 덮어 검증한 딕셔너리를 돌려준다."""
    env = os.environ if env is None else env
    result = {key: (list(value) if isinstance(value, list) else value) for key, value in DEFAULTS.items()}
    if flow_dir is not None:
        path = Path(flow_dir) / 'config.json'
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError) as exc:
                raise ParamsError('config.json을 읽을 수 없다: %s' % exc)
            if not isinstance(data, dict):
                raise ParamsError('config.json은 객체여야 한다')
            for key, value in data.items():
                if key not in DEFAULTS:
                    raise ParamsError('config.json에 알 수 없는 파라미터: %s' % key)
                result[key] = _coerce(key, value)
    for key in DEFAULTS:
        raw = env.get('HFLOW_' + key)
        if raw not in (None, ''):
            result[key] = _coerce(key, raw)
    for key, ceiling in HARD_CEILING.items():
        if result[key] > ceiling:
            raise ParamsError('%s는 %d 이하여야 한다(스키마 제약)' % (key, ceiling))
    for key in PERCENT_KEYS:
        if result[key] > 100:
            raise ParamsError('%s는 100 이하여야 한다' % key)
    if not result['SUB_SOFT_LIMIT'] <= result['SUB_HARD_LIMIT'] <= result['SUB_KILL_LIMIT']:
        raise ParamsError('SUB_SOFT_LIMIT <= SUB_HARD_LIMIT <= SUB_KILL_LIMIT 이어야 한다')
    return result
