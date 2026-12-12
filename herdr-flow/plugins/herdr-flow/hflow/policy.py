"""L1 보안 훅의 판정 규칙(설계서 6장). 순수 함수 `decide`가 도구 호출 하나를 allow | escalate(L2) | deny(L3)로 가른다.

`decide(call, ctx)`는 큐 DB를 건드리지 않는다. 파일시스템은 경로 해소(심볼릭 링크·8.3 이름)와 삭제 개수 세기에만 읽는다.
입력이 이상하면 허용하지 않는다(fail-closed). 규칙 이름(`Verdict.rule`)은 시험과 결정 문서에 쓴다.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import namedtuple

from . import guard_allow, guard_secrets, guard_shell
from .guard_paths import parts_lower, protected_kind
from .guard_types import Access, Context, Verdict, allow, deny, escalate, worst  # noqa: F401 (재노출)

Call = namedtuple('Call', 'tool input')

BASH_TOOLS = frozenset(('bash', 'shell', 'exec_command', 'local_shell', 'shell_command', 'container.exec'))
PS_TOOLS = frozenset(('powershell',))
READ_TOOLS = frozenset(('read', 'notebookread'))
WRITE_TOOLS = {'write': 'write', 'edit': 'edit', 'multiedit': 'edit', 'notebookedit': 'edit'}
SEARCH_TOOLS = frozenset(('glob', 'grep'))
NET_TOOLS = frozenset(('webfetch', 'websearch'))
HARMLESS_TOOLS = frozenset(('todowrite', 'skill', 'toolsearch', 'taskcreate', 'taskupdate', 'tasklist', 'taskget', 'update_plan'))
PATCH_TOOLS = frozenset(('apply_patch', 'applypatch'))
PATCH_FILE = re.compile(r'^[ \t]*\*\*\* (Add|Update|Delete) File: (.+?)\s*$', re.M)
PATCH_MOVE = re.compile(r'^[ \t]*\*\*\* Move to: (.+?)\s*$', re.M)
TARGET_MAX = 180


def _fit(text):
    """L2 허용 범위 한 줄(200자 제한)에 들어가는 대상 문자열. 길면 앞부분 + 해시로 줄인다."""
    if len(text) <= TARGET_MAX:
        return text
    return text[:120] + '#' + hashlib.sha256(text.encode('utf-8', 'replace')).hexdigest()[:16]


def _content_texts(tool_input):
    texts = []
    for key in ('content', 'new_string', 'new_source', 'text'):
        value = tool_input.get(key)
        if isinstance(value, str):
            texts.append(value)
    edits = tool_input.get('edits')
    if isinstance(edits, list):
        for item in edits:
            if isinstance(item, dict) and isinstance(item.get('new_string'), str):
                texts.append(item['new_string'])
    return texts


def _secret_verdict(texts):
    strong, weak = [], []
    for text in texts:
        s, w = guard_secrets.scan(text)
        strong += s
        weak += w
    if strong:
        return deny('쓰려는 내용에 비밀 값(%s)이 있다' % ', '.join(sorted(set(strong))), 'secret_content')
    if weak:
        return escalate('쓰려는 내용에 비밀 값처럼 보이는 것(%s)이 있다' % ', '.join(sorted(set(weak))), 'secret_weak',
                        [('content', _fit(','.join(sorted(set(weak)))))])
    return None


def _dialects(call_tool, ctx):
    if ctx.shell in ('bash', 'powershell'):
        return [ctx.shell]
    if ctx.shell == 'both':
        return ['bash', 'powershell']
    if call_tool in PS_TOOLS:
        return ['powershell']
    return ['bash']


def _shell_command(tool_input):
    command = tool_input.get('command')
    if command is None:
        command = tool_input.get('cmd')
    if isinstance(command, list) and command and all(isinstance(item, str) for item in command):
        if len(command) == 3 and command[0] in ('bash', 'sh') and command[1] in ('-c', '-lc'):
            return command[2]  # Codex의 실행 형식: 셸이 셋째 인자를 그대로 실행한다
        command = ' '.join(_quote(item) for item in command)
    return command


def _quote(text):
    if text and re.fullmatch(r'[A-Za-z0-9_./:=@%+,-]+', text):
        return text
    return "'" + text.replace("'", "'\\''") + "'"


def _decide_shell(tool, tool_input, ctx, access):
    command = _shell_command(tool_input)
    if not isinstance(command, str) or not command.strip():
        return deny('셸 명령이 비어 있거나 문자열이 아니다', 'bad_input', human=False)
    verdicts = []
    for dialect in _dialects(tool, ctx):
        verdict = guard_shell.analyze_text(command, dialect, access)
        # 자동 허용은 좁은 목록만이다. 거부에 걸리지 않았어도 목록 밖이면 올린다.
        if verdict.kind == 'allow' and verdict.rule != 'acceptance' and not guard_allow.allowed(command, dialect, access):
            verdict = escalate('자동 허용 목록(acceptance·hflow·작은 읽기 명령) 밖의 명령', 'not_auto')
        verdicts.append(verdict)
    result = worst(verdicts)
    if result.kind == 'escalate':
        # 경로·범위 사유로 올라온 escalate도 셸에서는 명령 문자열 전체를 한 번 허용받는다.
        result = escalate(result.reason, result.rule, [('command', _command_target(command))])
    return result


def _command_target(command):
    """L2 허용 대상: 명령 원문(앞뒤 공백만 뺌). 여러 줄은 첫 줄과 해시로 적어 원문이 같을 때만 맞게 한다."""
    text = command.strip()
    if '\n' not in text and '\r' not in text:
        return _fit(text)
    first = text.splitlines()[0][:100]
    return '%s…#%s' % (first, hashlib.sha256(text.encode('utf-8', 'replace')).hexdigest()[:16])


def _decide_patch(tool_input, access):
    command = _shell_command(tool_input)
    if not isinstance(command, str):
        for key in ('patch', 'input'):
            if isinstance(tool_input.get(key), str):
                command = tool_input[key]
                break
    if not isinstance(command, str) or not command.strip():
        return deny('패치 내용이 비어 있거나 문자열이 아니다', 'bad_input', human=False)
    out = []
    secret = _secret_verdict([command])
    if secret:
        out.append(secret)
    found = PATCH_FILE.findall(command)
    moves = PATCH_MOVE.findall(command)
    if not found:
        out.append(escalate('패치에서 대상 파일을 찾지 못했다', 'unparsed_patch', [('command', _fit(guard_shell.normalize(command)[:200]))]))
    for kind, path in found:
        out.append(access.classify(path.strip(), 'delete' if kind == 'Delete' else ('write' if kind == 'Add' else 'edit')))
    for path in moves:
        out.append(access.classify(path.strip(), 'write'))
    deletes = sum(1 for kind, _ in found if kind == 'Delete')
    if deletes >= access.ctx.bulk_threshold:
        out.append(deny('파일 %d개 삭제(기준 %d개)' % (deletes, access.ctx.bulk_threshold), 'bulk_delete'))
    return worst(out)


def decide(call, ctx):
    """도구 호출 하나를 판정한다. 어떤 입력이든 Verdict를 돌려주고(예외는 호출한 쪽이 막는다) 모르면 허용하지 않는다."""
    tool, tool_input = call.tool, call.input
    if not isinstance(tool, str) or not tool:
        return deny('도구 이름이 없다', 'bad_input', human=False)
    if not isinstance(tool_input, dict):
        return deny('도구 입력이 객체가 아니다', 'bad_input', human=False)
    access = Access(ctx)
    low = tool.lower()
    if low in BASH_TOOLS or low in PS_TOOLS:
        return _decide_shell(low, tool_input, ctx, access)
    if low in PATCH_TOOLS:
        return _decide_patch(tool_input, access)
    if low in READ_TOOLS:
        path = tool_input.get('file_path') or tool_input.get('notebook_path') or tool_input.get('path')
        return access.classify(path, 'read')
    if low in WRITE_TOOLS:
        path = tool_input.get('file_path') or tool_input.get('notebook_path') or tool_input.get('path')
        out = [access.classify(path, WRITE_TOOLS[low])]
        secret = _secret_verdict(_content_texts(tool_input))
        if secret:
            out.append(secret)
        return worst(out)
    if low in SEARCH_TOOLS:
        base = tool_input.get('path') or '.'
        out = [access.classify(base, 'read')]
        pattern = tool_input.get('pattern') if low == 'glob' else tool_input.get('glob')
        if isinstance(pattern, str) and pattern:
            if pattern.replace('\\', '/').startswith('/') or re.match(r'^[A-Za-z]:', pattern):
                out.append(access.classify(pattern, 'read', glob=True))
            elif '..' in pattern:
                out.append(escalate('검색 패턴이 상위 폴더를 가리킬 수 있다', 'read_outside', [('read', _fit(pattern))]))
        if low == 'grep':  # Grep은 파일 내용을 읽는다(Glob은 이름만 낸다)
            if isinstance(pattern, str) and protected_kind(parts_lower(pattern)) == 'secret':
                out.append(deny('비밀 파일을 검색한다: %s' % pattern[:100], 'secret'))
            elif out[0].kind == 'allow' and not access.search_safe(base):
                out.append(escalate('작업 폴더 밖 폴더 또는 비밀 파일이 있는 폴더를 검색한다', 'search_secret',
                                    [('read', _fit(str(base).replace('\\', '/')))]))
        return worst(out)
    if low in NET_TOOLS:
        target = tool_input.get('url') or tool_input.get('query') or ''
        return escalate('외부 네트워크 요청(%s)' % tool, 'network_tool', [('network', _fit(str(target)))])
    if low in HARMLESS_TOOLS:
        return allow('작업 기록용 도구', 'harmless_tool')
    return escalate('처음 보는 도구(%s)' % tool, 'unknown_tool', [('tool:' + tool[:60], _fit(json.dumps(tool_input, ensure_ascii=False, sort_keys=True)))])
