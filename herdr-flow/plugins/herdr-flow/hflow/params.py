"""튜닝 파라미터 기본값(설계서 13장)을 한 곳에 모은다.

덮어쓰는 순서: 이 파일의 기본값 < `<큐 폴더>/config.json` < 환경 변수 `HFLOW_<이름>`.
시간은 초, 한도는 %다. `BACKOFF`는 환경 변수에서 `60,300,900`처럼 쉼표로 적는다.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re

from . import context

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
    'MAX_REQUEUES': 3,       # 메인이 같은 실패 작업을 사람 결정 없이 다시 등록할 수 있는 횟수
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
    # 3단계(병합 관문·worktree)가 더한 값
    'ACCEPTANCE_TIMEOUT': 900,   # acceptance 한 번의 제한 시간(초). 넘으면 ACCEPTANCE_FAILED
    'MERGE_LOCK_TIMEOUT': 600,   # 병합 잠금을 기다리는 시간(초). 넘으면 보류
    'MERGE_ROUNDS': 3,           # 통합 브랜치가 그새 움직였을 때 rebase를 다시 하는 최대 횟수
    'GIT_TIMEOUT': 120,          # git 명령 한 번의 제한 시간(초)
    # 5단계(제어 데몬)가 더한 값
    'DAEMON_TICK': 2,            # 데몬 루프 한 바퀴의 간격(초)
    'REPORT_GRACE': 30,          # 서브가 종료 보고를 낸 뒤 스스로 끝나기를 기다리는 시간(초). 넘으면 강제 종료
    'GATE_RETRY': 60,            # 보류(DEFERRED)된 병합 관문을 다시 시도하는 간격(초)
    'GATE_DEFER_NOTIFY': 3,      # 같은 작업이 이 횟수만큼 연달아 보류되면 메인을 부른다(GATE_STUCK)
    'MAIN_MAX_RETRY': 3,         # 메인 호출이 이 횟수만큼 연달아 실패하면 묶음을 처리한 것으로 넘긴다
    'MAIN_RUN_LIMIT': 1800,      # 메인 세션 한 번의 최대 실행 시간(초)
    'MAIN_DONE_IDLE': 30,        # herdr 메인·권한 메인 패널이 일한 뒤 idle·done으로 이만큼(초) 가만히 있으면 `CREW-DONE` 없이도 끝난 것으로 본다
    'DECISIONS_TAIL': 20,        # 메인 입력에 넣는 decisions.log 줄 수
    'GUARD_CHECK_TTL': 300,      # L1 훅 배정 전 점검 결과를 재사용하는 시간(초)
    'LIMIT_COOLDOWN': 3600,      # 서브가 사용량 한도를 만났을 때 그 에이전트를 쉬게 하는 시간(초)
    'PLAN_SECTION_CHARS': 12000, # `hflow start`가 요구 문서를 나누는 구역 하나의 최대 글자 수
    'GATE_WORKERS': 2,           # 병합 관문을 동시에 돌리는 스레드 수(데몬 `run`)
    # 6단계(컨텍스트 측정·컨테이너)가 더한 값
    'CONTEXT_LIMIT': 200000,     # 모델 컨텍스트 한도(토큰). 사용률의 분모. 모델별 값은 CONTEXT_LIMITS
    'CONTEXT_FIRST_READ': 120,   # 세션을 띄운 뒤 이 시간(초) 안에 토큰 실측값이 없으면 "측정 불가"로 기록한다
    'CONTAINER_PIDS': 512,       # 컨테이너 프로세스 수 제한
}

# 문자열 설정. 빈 값은 "정하지 않음"(코드가 기본 규칙을 쓴다).
STRING_DEFAULTS = {
    'INTEGRATION_BRANCH': '',   # 병합 대상 브랜치. 비면 main, 없으면 master
    'WORKTREE_ROOT': '',        # 작업별 worktree를 두는 저장소 밖 폴더. 비면 `<저장소>.hflow-wt`(저장소 옆)
    'OUTPUTS_DIR': 'outputs',   # RESEARCH·PLAN 산출물 폴더(저장소 최상위 기준)
    'BACKEND': '',              # 세션 실행 백엔드. 비면 HERDR_ENV=1일 때 herdr, 아니면 headless
    'HEADLESS_COMMAND': '',     # headless 백엔드가 실행할 명령(시험·특수 설치용). 비면 에이전트 설정의 claude 명령
    'STALE_CATALOG': 'block',   # 카탈로그가 168시간 넘게 갱신되지 않았을 때: block(배정을 기다림) | allow(그대로 씀)
    'CONTAINER': '',            # 선택형 컨테이너(L0): 비면 꺼짐 | auto | docker | podman. 켜면 병합 관문의 acceptance를 컨테이너에서 돌린다
    'CONTAINER_STRICT': 'yes',  # yes: 켰는데 런타임을 쓸 수 없으면 관문을 보류한다(비격리로 내려가지 않는다) | no: 호스트에서 돌린다(기록을 남긴다)
    'CONTAINER_IMAGE': '',      # 미리 받아 둔 이미지(이미지는 내려받지 않는다). acceptance가 쓰는 도구가 들어 있어야 한다
    'CONTAINER_NETWORK': 'none',  # none: 네트워크 차단. 다른 값은 사용자가 만든 네트워크 이름(호스트 단위 허용 목록은 이 도구가 강제하지 못한다)
    'CONTAINER_CPUS': '2',      # CPU 제한(코어 수)
    'CONTAINER_MEMORY': '2g',   # 메모리 제한(예: 512m, 2g)
    'CONTEXT_LIMITS': '',       # 모델별 컨텍스트 한도. JSON 객체 {"모델 이름 조각": 토큰 수}. 처음 맞는 항목이 CONTEXT_LIMIT보다 우선
}
STRING_CHOICES = {'BACKEND': ('', 'herdr', 'headless'), 'STALE_CATALOG': ('block', 'allow'), 'CONTAINER': ('', 'auto', 'docker', 'podman'),
                  'CONTAINER_STRICT': ('yes', 'no')}

# 컨테이너 설정 값의 모양(명령 줄에 그대로 들어가므로 옵션 주입을 막는다). container.py도 이것을 쓴다.
CONTAINER_PATTERNS = {
    'CONTAINER_IMAGE': re.compile(r'^[A-Za-z0-9][A-Za-z0-9._/:@-]*$'),
    'CONTAINER_NETWORK': re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]*$'),
    'CONTAINER_CPUS': re.compile(r'^\d+(\.\d+)?$'),
    'CONTAINER_MEMORY': re.compile(r'^\d+[kKmMgG]?$'),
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


def _clean_string(name, value):
    if not isinstance(value, str):
        raise ParamsError('%s는 문자열이어야 한다: %r' % (name, value))
    text = value.strip()
    if name == 'CONTEXT_LIMITS' and text:
        try:
            context.parse_limits(text)
        except ValueError as exc:
            raise ParamsError('CONTEXT_LIMITS가 올바르지 않다: %s' % exc)
    if name in CONTAINER_PATTERNS and text and not CONTAINER_PATTERNS[name].match(text):
        raise ParamsError('%s 값이 올바르지 않다: %r' % (name, value))
    if name in STRING_CHOICES and text not in STRING_CHOICES[name]:
        raise ParamsError('%s는 %s 중 하나여야 한다: %r' % (name, ', '.join(repr(c) for c in STRING_CHOICES[name]), value))
    if name == 'OUTPUTS_DIR':
        if text.startswith(('/', '\\')):
            raise ParamsError('OUTPUTS_DIR는 저장소 안의 상대 경로여야 한다: %r' % value)
        text = text.replace('\\', '/').strip('/')
        if text and (text.startswith('~') or ':' in text or '..' in text.split('/') or '\0' in text):
            raise ParamsError('OUTPUTS_DIR는 저장소 안의 상대 경로여야 한다: %r' % value)
    elif name == 'INTEGRATION_BRANCH':
        if text and (text.startswith('-') or any(c in text for c in ' ~^:?*[\\\0') or '..' in text or text.endswith(('/', '.lock'))):
            raise ParamsError('INTEGRATION_BRANCH가 브랜치 이름으로 쓸 수 없는 값이다: %r' % value)
    return text


def _coerce(name, value):
    if name in STRING_DEFAULTS:
        return _clean_string(name, value)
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
    result.update(STRING_DEFAULTS)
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
                if key not in DEFAULTS and key not in STRING_DEFAULTS:
                    raise ParamsError('config.json에 알 수 없는 파라미터: %s' % key)
                result[key] = _coerce(key, value)
    for key in list(DEFAULTS) + list(STRING_DEFAULTS):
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
