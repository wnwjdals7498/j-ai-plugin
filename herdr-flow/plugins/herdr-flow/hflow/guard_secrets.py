"""L1 훅이 도구 입력에서 비밀 값을 찾는 패턴.

플러그인은 단독 설치되므로 `forge-ledger`의 `ledger/secrets.py`를 import하지 않고, 필요한 패턴만 옮겨 왔다.
`STRONG`은 거의 확실한 비밀 값(거부), `WEAK`는 시험용 값일 수도 있어 L2로 올린다.
"""
from __future__ import annotations

import re

STRONG = {
    'plane_token': r'plane_api_[0-9a-f]{32}',
    'github_token': r'gh[pousr]_[A-Za-z0-9]{20,}',
    'gitlab_token': r'glpat-[A-Za-z0-9_-]{20,}',
    'figma_token': r'figd_[A-Za-z0-9_-]{20,}',
    'slack_token': r'xox[abprs]-[A-Za-z0-9-]{10,}',
    'aws_access_key': r'\b(?:AKIA|ASIA)[0-9A-Z]{16}\b',
    'telegram_bot_token': r'\b\d{8,10}:[A-Za-z0-9_-]{35}\b',
    'private_key': r'-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----',
}
WEAK = {
    'jwt': r'(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+',
}
ASSIGNMENT = re.compile(
    r'(?i)(?<![A-Za-z0-9_-])[A-Za-z0-9_-]*(?:token|password|passwd|secret|api[_-]?key)'
    r'(?:\\?["\'])?[ \t]*[:=](?!=)[ \t]*'
    r'(?:\\"(?P<escaped_double>.*?)\\"|\\\'(?P<escaped_single>.*?)\\\''
    r'|"(?P<double>(?:\\.|[^"\\])*)"|\'(?P<single>(?:\\.|[^\'\\])*)\''
    r'|(?P<bare>[^\s"\'`,;]*))')
MIN_ASSIGNED_LENGTH = 8
REFERENCE_PREFIXES = ('$', '<', '{{', '%', '${')
NAME_REFERENCE = re.compile(r'[A-Za-z_]+(?:\.[A-Za-z_]+)*(?:[(\[].*|(?:[)\]}.:]|</[A-Za-z]+>)*)')

_STRONG = {name: re.compile(pattern) for name, pattern in STRONG.items()}
_WEAK = {name: re.compile(pattern) for name, pattern in WEAK.items()}


def _assigned(match):
    quoted = None
    for key in ('escaped_double', 'escaped_single', 'double', 'single'):
        if match.group(key) is not None:
            quoted = match.group(key)
            break
    value = quoted if quoted is not None else (match.group('bare') or '')
    if len(value) < MIN_ASSIGNED_LENGTH:
        return False
    if quoted is None:
        if value.startswith(REFERENCE_PREFIXES):
            return False
        if value.isascii() and not any(ch.isdigit() for ch in value) and NAME_REFERENCE.fullmatch(value):
            return False
    elif value.startswith(REFERENCE_PREFIXES):
        return False
    return True


def scan(text):
    """`(강한 항목 이름들, 약한 항목 이름들)`을 돌려준다. 값 자체는 돌려주지 않는다."""
    if not isinstance(text, str) or not text:
        return [], []
    strong = [name for name, regex in _STRONG.items() if regex.search(text)]
    weak = [name for name, regex in _WEAK.items() if regex.search(text)]
    if any(_assigned(match) for match in ASSIGNMENT.finditer(text)):
        weak.append('secret_assignment')
    return strong, weak


def redact(text):
    """결정 문서에 넣기 전에 비밀 값처럼 보이는 부분을 가린다."""
    if not isinstance(text, str):
        return text
    for regex in list(_STRONG.values()) + list(_WEAK.values()):
        text = regex.sub('[가림]', text)

    return re.sub(r'(?i)((?:token|password|passwd|secret|api[_-]?key)["\']?\s*[:=]\s*["\']?)([^\s"\'`,;]{8,})',
                  lambda m: m.group(1) + '[가림]' if not m.group(2).startswith(REFERENCE_PREFIXES) else m.group(0), text)
