"""L1 훅의 셸 명령 분석(Bash·PowerShell).

셸 문자열 분석은 우회가 쉽다. 그래서 확실히 안전하다고 판정되는 것(허용 목록의 읽기 명령, 범위 안 파일 조작,
제한된 git, 서브용 hflow 명령, 등록된 acceptance)만 allow하고, 복합 구문·치환·리다이렉션·모르는 명령은 escalate한다.
거부 목록(푸시·배포·외부 전송·환경 변수 변조·큐/.git 접근·메인 전용 hflow 명령)은 명령 위치의 단어를 기준으로 찾고,
해석이 불확실한 문자열에서는 강한 신호만 정규식으로 한 번 더 찾는다.
"""
from __future__ import annotations

import base64
import dataclasses
import re
from collections import namedtuple

from . import guard_paths as gp, guard_secrets
from .guard_types import Access, allow, deny, escalate, worst

Word = namedtuple('Word', 'text quoted glob')
Parsed = namedtuple('Parsed', 'segments complex joins escapes')  # joins: 토막 앞의 구분자('|' 또는 ';')

MAX_COMMAND = 20000
MAX_DEPTH = 3
PROTECTED_ENV = re.compile(r'(?i)\b(?:HERDR_CREW_ROLE|HERDR_ENV|HFLOW_[A-Z0-9_]+)\b')
PROTECTED_ENV_NAME = re.compile(r'(?i)^(?:HERDR_CREW_ROLE|HERDR_ENV|HFLOW_[A-Z0-9_]+)$')
ASSIGNMENT = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*\+?=')
# PowerShell이 ASCII 따옴표·대시·공백·줄바꿈과 똑같이 다루는 문자
PS_LOOKALIKE = str.maketrans(dict(
    [(chr(c), "'") for c in range(0x2018, 0x201C)] + [(chr(c), '"') for c in range(0x201C, 0x201F)] +
    [(chr(c), '-') for c in range(0x2013, 0x2016)] +
    [(chr(c), ' ') for c in [0x85, 0xA0, 0x1680, 0x202F, 0x205F, 0x3000] + list(range(0x2000, 0x200B))] +
    [(chr(0x2028), '\n'), (chr(0x2029), '\n')]))

NETWORK_CMDS = frozenset((
    'curl', 'wget', 'scp', 'sftp', 'ssh', 'rsync', 'nc', 'ncat', 'netcat', 'telnet', 'ftp', 'tftp', 'socat', 'nmap',
    'sendmail', 'mailx', 'invoke-webrequest', 'iwr', 'invoke-restmethod', 'irm', 'start-bitstransfer', 'send-mailmessage',
    'bitsadmin', 'certutil'))
DEPLOY_CMDS = frozenset((
    'kubectl', 'helm', 'terraform', 'pulumi', 'ansible', 'ansible-playbook', 'vercel', 'netlify', 'wrangler', 'fly', 'flyctl',
    'heroku', 'firebase', 'serverless', 'sls', 'aws', 'gcloud', 'az', 'doctl', 'gh', 'glab', 'hub', 'twine'))
PKG_TOOLS = frozenset((
    'npm', 'yarn', 'pnpm', 'cargo', 'gem', 'poetry', 'uv', 'hatch', 'flit', 'pdm', 'mvn', 'gradle', 'gradlew', 'dotnet',
    'pip', 'pip3', 'docker', 'podman', 'nuget', 'bundle', 'composer', 'npx'))
DEPLOY_VERBS = frozenset(('publish', 'push', 'deploy', 'release', 'upload', 'login', 'logout'))
ENV_MUTATORS = frozenset(('export', 'unset', 'declare', 'typeset', 'readonly', 'local', 'setx', 'set', 'env', 'set-variable', 'sv'))
WRAPPERS = frozenset(('sudo', 'doas', 'env', 'command', 'exec', 'nohup', 'time', 'timeout', 'nice', 'xargs', 'stdbuf', 'setsid',
                      'busybox', 'start', 'start-process', 'call', 'invoke-command', 'icm'))
SHELL_PROGRAMS = frozenset(('bash', 'sh', 'zsh', 'dash', 'ksh'))
PS_PROGRAMS = frozenset(('powershell', 'pwsh'))
PY_PROGRAMS = frozenset(('python', 'python3', 'py', 'pythonw'))

BASH_ALIASES = {'egrep': 'grep', 'fgrep': 'grep', 'rg': 'grep', 'dir': 'ls', 'type': 'cat', 'rmdir': 'rm', 'copy': 'cp', 'move': 'mv'}
PS_ALIASES = {
    'get-content': 'cat', 'gc': 'cat', 'cat': 'cat', 'type': 'cat',
    'get-childitem': 'ls', 'gci': 'ls', 'ls': 'ls', 'dir': 'ls',
    'select-string': 'grep', 'sls': 'grep',
    'get-location': 'pwd', 'gl': 'pwd', 'pwd': 'pwd',
    'write-output': 'echo', 'echo': 'echo', 'write-host': 'echo',
    'set-location': 'cd', 'cd': 'cd', 'sl': 'cd', 'chdir': 'cd',
    'remove-item': 'rm', 'ri': 'rm', 'rm': 'rm', 'del': 'rm', 'erase': 'rm', 'rd': 'rm', 'rmdir': 'rm',
    'copy-item': 'cp', 'cp': 'cp', 'copy': 'cp', 'cpi': 'cp',
    'move-item': 'mv', 'mv': 'mv', 'move': 'mv', 'mi': 'mv',
    'new-item': 'new-item', 'ni': 'new-item',
    'select-object': 'filter', 'sort-object': 'filter', 'measure-object': 'filter', 'out-string': 'filter',
    'format-table': 'filter', 'format-list': 'filter', 'select': 'filter', 'sort': 'filter', 'measure': 'filter', 'ft': 'filter', 'fl': 'filter',
    'get-date': 'date', 'test-path': 'filter', 'resolve-path': 'filter',
}
# 읽기 전용 명령: 이름 -> (경로로 보는 인자 규칙, 금지 옵션 접두)
READERS = {
    'ls': ('all', ()), 'cat': ('all', ()), 'head': ('all', ()), 'tail': ('all', ()), 'wc': ('all', ()),
    'stat': ('all', ()), 'file': ('all', ()), 'tree': ('all', ('-o',)), 'diff': ('all', ('--output',)),
    'cut': ('all', ()), 'sort': ('all', ('-o', '--output', '--compress-program', '-T', '--temporary-directory')),
    'grep': ('rest', ('--pre', '--hostname-bin')), 'find': ('lead', ('-exec', '-execdir', '-ok', '-okdir', '-delete',
                                                                   '-fprint', '-fprint0', '-fprintf', '-fls')),
    'uniq': ('single', ()), 'pwd': ('none', ()), 'echo': ('none', ()), 'printf': ('none', ()), 'true': ('none', ()),
    'false': ('none', ()), 'basename': ('none', ()), 'dirname': ('none', ()), 'date': ('none', ('-s', '--set')),
    'tr': ('none', ()), 'filter': ('none', ()),
}
OUTPUT_ONLY = frozenset(('echo', 'printf'))
GIT_READ = frozenset(('status', 'diff', 'log', 'show', 'rev-parse', 'ls-files', 'blame', 'describe', 'shortlog', 'cat-file',
                      'ls-tree', 'show-ref', 'rev-list', 'merge-base', 'diff-tree', 'name-rev', 'grep', 'whatchanged', 'diff-files',
                      'diff-index', 'for-each-ref', 'count-objects', 'var', 'check-ignore', 'version'))
GIT_BAD_OPTS = ('--output', '-O', '--open-files-in-pager', '--exec', '--upload-pack', '--receive-pack', '--ext-diff', '--no-index')
GIT_PUSHLIKE = frozenset(('push', 'send-email', 'request-pull', 'svn', 'bundle'))
GIT_GLOBAL_OK = ('--no-pager', '--no-optional-locks', '--no-replace-objects', '-P')
GIT_COMMIT_OPTS = frozenset(('--all', '--message', '--quiet', '--amend', '--no-edit', '--allow-empty', '--no-verify',
                             '--verbose', '--signoff', '--file', '--allow-empty-message', '--author', '--date'))
GIT_COMMIT_LETTERS = 'aqvnsmF'
GIT_ADD_OPTS = frozenset(('--all', '--update', '--intent-to-add', '--verbose', '--dry-run', '--'))
HFLOW_SUB = frozenset(('finish', 'fail', 'handoff', 'human', 'propose', 'show', 'path'))
LIST_OPTS = frozenset(('-v', '-vv', '-a', '-r', '--list', '-l', '--show-current', '--contains', '--merged', '--no-merged', '--all', '--remotes', '--verbose'))


class ShellParseError(ValueError):
    pass


# ---- 토큰화 ----------------------------------------------------------------

def tokenize(text, dialect):
    """셸 문자열을 구분자(; && || | 줄바꿈)로 나눈 단어 목록으로 만든다. 해석이 불확실한 구문은 complex 사유로 모은다."""
    ps = dialect == 'powershell'
    segments, current, buf = [], [], []
    state = {'inword': False, 'quoted': False, 'glob': False, 'join': ';', 'escapes': False}
    complex_reasons = []
    joins = []

    def mark(reason):
        if reason not in complex_reasons:
            complex_reasons.append(reason)

    def flush():
        if state['inword']:
            current.append(Word(''.join(buf), state['quoted'], state['glob']))
        del buf[:]
        state.update(inword=False, quoted=False, glob=False)

    def cut(join=';'):
        flush()
        if current:
            segments.append(list(current))
            joins.append(state['join'])
            del current[:]
            state['join'] = join
        elif join == '|':
            state['join'] = join

    def add(ch):
        buf.append(ch)
        state['inword'] = True

    i, n = 0, len(text)
    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ''
        if c in ' \t':
            flush()
        elif c in '\r\n' or c == ';':
            cut()
        elif c == '&':
            if nxt == '&':
                i += 1
            else:
                mark('백그라운드·호출 연산자(&)')
            cut()
        elif c == '|':
            if nxt == '|':
                i += 1
                cut()
            else:
                cut('|')
        elif c in '<>':
            mark('리다이렉션')
            cut()
        elif c in '(){}':
            mark('괄호·중괄호 구문')
            add(c)
        elif c == '`':
            mark('백틱(명령 치환 또는 이스케이프)')
            add(c)
        elif c == '$':
            mark('변수·명령 치환($)')
            add(c)
        elif c == '@' and ps and not state['inword']:
            mark('PowerShell 배열·splat(@)')
            add(c)
        elif c == '[' and ps:
            mark('PowerShell 형식·인덱스([)')
            add(c)
        elif c == '\\' and not ps:
            state['escapes'] = True
            if nxt in ('\n', '\r'):
                mark('줄 이어쓰기')
                i += 1
            elif nxt:
                add(nxt)
                state['quoted'] = True
                i += 1
            else:
                add(c)
        elif c == "'":
            j = i + 1
            chars = []
            while True:
                k = text.find("'", j)
                if k < 0:
                    raise ShellParseError('닫히지 않은 작은따옴표')
                chars.append(text[j:k])
                if ps and k + 1 < n and text[k + 1] == "'":
                    chars.append("'")
                    j = k + 2
                    continue
                i = k
                break
            buf.extend(''.join(chars))
            state.update(inword=True, quoted=True)
        elif c == '"':
            j = i + 1
            while True:
                if j >= n:
                    raise ShellParseError('닫히지 않은 큰따옴표')
                d = text[j]
                if d == '"':
                    if ps and j + 1 < n and text[j + 1] == '"':
                        buf.append('"')
                        j += 2
                        continue
                    break
                if ps and d == '`' and j + 1 < n:
                    mark('PowerShell 이스케이프(`)')
                    buf.append(text[j + 1])
                    j += 2
                    continue
                if not ps and d == '\\' and j + 1 < n and text[j + 1] in '"\\$`\n':
                    buf.append(text[j + 1])
                    j += 2
                    continue
                if d == '$' or d == '`':
                    mark('따옴표 안의 변수·명령 치환')
                if d == '$' and ps and j + 1 < n and text[j + 1] == '(':
                    mark('PowerShell 하위 식($())')
                buf.append(d)
                j += 1
            state.update(inword=True, quoted=True)
            i = j
        elif c == '#' and not state['inword']:
            while i < n and text[i] not in '\r\n':
                i += 1
            continue
        elif c == '~' and not state['inword']:
            mark('~ 확장')
            add(c)
        elif c in '*?':
            state['glob'] = True
            add(c)
        elif c == '[':
            state['glob'] = True
            add(c)
        else:
            add(c)
        i += 1
    cut()
    return Parsed(segments, complex_reasons, joins, state['escapes'])


# ---- 보조 ------------------------------------------------------------------

def _base(name):
    text = name.replace('\\', '/').rsplit('/', 1)[-1].lower()
    for suffix in ('.exe', '.cmd', '.bat', '.com'):
        if text.endswith(suffix):
            return text[:-len(suffix)]
    return text


def _canonical(word, dialect):
    name = _base(word)
    if dialect == 'powershell':
        return PS_ALIASES.get(name, name)
    return BASH_ALIASES.get(name, name)


def _is_option(word):
    return word.text.startswith('-') and len(word.text) > 1 and not word.text[1:].replace('.', '').isdigit()


def _looks_pathy(text):
    return '/' in text or '\\' in text or text.startswith('.') or ':' in text


EXEC_FLAGS = ('-exec', '-execdir', '-ok', '-okdir')


def _unwrap(words):
    """감싸기(sudo·env·xargs·find -exec 등)를 벗기며 나온 명령 위치들: [(이름, 그 단어부터의 목록), ...]."""
    found = []
    i = 0
    while i < len(words):
        text = words[i].text
        if ASSIGNMENT.match(text):
            i += 1
            continue
        base = _base(text)
        found.append((base, words[i:]))
        if base in WRAPPERS:
            i += 1
            while i < len(words) and (_is_option(words[i]) or ASSIGNMENT.match(words[i].text) or words[i].text.isdigit()):
                i += 1
            continue
        break
    for j, word in enumerate(words):
        if word.text in EXEC_FLAGS and j + 1 < len(words):
            found.append((_base(words[j + 1].text), words[j + 1:]))
    return found


# ---- 거부 규칙 -------------------------------------------------------------

def _git_subcommand(args):
    """git 전역 옵션을 건너뛰고 (하위 명령, 나머지, 허용 밖 전역 옵션 여부)."""
    i = 0
    odd = False
    while i < len(args) and args[i].text.startswith('-'):
        if args[i].text not in GIT_GLOBAL_OK:
            odd = True
            if args[i].text in ('-C', '-c', '--git-dir', '--work-tree', '--namespace', '--exec-path') and i + 1 < len(args):
                i += 1
        i += 1
    return (args[i].text if i < len(args) else None), args[i + 1:], odd


def _is_hflow(rest):
    """(hflow 호출인가, hflow 인자 목록)."""
    if not rest:
        return False, []
    first = _base(rest[0].text)
    if first == 'hflow':
        return True, rest[1:]
    if first in PY_PROGRAMS or first.startswith('python'):
        args = rest[1:]
        if len(args) >= 2 and args[0].text == '-m' and _base(args[1].text) == 'hflow':
            return True, args[2:]
        for k, word in enumerate(args):
            if _base(word.text) in ('hflow.py', 'hflow') and not word.text.startswith('-'):
                return True, args[k + 1:]
            if not word.text.startswith('-'):
                break
    return False, []


def _grep_args(args, dialect):
    """검색 명령 인자를 (패턴 단어 위치 목록, 읽는 파일 값 목록)으로 가른다. 붙여 쓴 `-e.`·`-ie`·`-f.env`·`--file=x`도 본다."""
    patterns, files = [], []
    explicit = False
    i = 0
    while i < len(args):
        word = args[i]
        text, low = word.text, word.text.lower()
        value_next = False
        kind = None
        if dialect == 'powershell' and low == '-pattern':
            kind, value_next = 'e', True
        elif text.startswith('--'):
            name, eq, value = text.partition('=')
            if name in ('--regexp', '--file'):
                kind = 'e' if name == '--regexp' else 'f'
                value_next = not eq
                if eq and kind == 'f':
                    files.append(Word(value, word.quoted, word.glob))
        elif dialect != 'powershell' and _is_option(word):
            for k, letter in enumerate(text[1:], 1):
                if letter in 'ef':
                    kind, attached = letter, text[k + 1:]
                    value_next = not attached
                    if attached and kind == 'f':
                        files.append(Word(attached, word.quoted, word.glob))
                    break
                if letter in 'mABCdD':   # 값을 붙여 받는 다른 옵션: 뒤의 글자는 값이다
                    break
        if kind:
            explicit = True
            if value_next and i + 1 < len(args):
                (patterns if kind == 'e' else files).append(i + 1 if kind == 'e' else args[i + 1])
                i += 1
        i += 1
    if not explicit:
        for index, word in enumerate(args):
            if not _is_option(word):
                patterns.append(index)
                break
    return patterns, files


def _pattern_indexes(words, dialect):
    """검색 명령의 패턴 단어 위치들. 패턴에 `.git`이 있어도 접근이 아니다."""
    if not words or _canonical(words[0].text, dialect) != 'grep':
        return set()
    return {index + 1 for index in _grep_args(words[1:], dialect)[0]}


def deny_scan(words, dialect):
    """명령 한 토막의 거부 규칙. 걸리면 deny 판정, 아니면 None."""
    texts = [w.text for w in words]
    positions = _unwrap(words)
    first = positions[0][0] if positions else ''
    safe_output = _canonical(first, dialect) in OUTPUT_ONLY
    for name, ws in positions:
        if dialect == 'powershell':
            name = PS_ALIASES.get(name, name)  # `sls`는 배포 도구가 아니라 Select-String이다
        if name in NETWORK_CMDS:
            return deny('외부 전송·네트워크 명령(%s)' % name, 'network')
        if name in DEPLOY_CMDS:
            return deny('배포·릴리스·외부 서비스 명령(%s)' % name, 'deploy')
        if name in PKG_TOOLS and any(t.lower() in DEPLOY_VERBS for t in (w.text for w in ws[1:])):
            return deny('패키지 게시·푸시 명령(%s)' % name, 'deploy')
        if name == 'git':
            sub, _rest, _odd = _git_subcommand(ws[1:])
            if sub in GIT_PUSHLIKE:
                return deny('git %s는 외부로 내보낸다' % sub, 'push')
            if sub == 'lfs' and any(w.text == 'push' for w in ws):
                return deny('git lfs push는 외부로 내보낸다', 'push')
        if name in ENV_MUTATORS and any(PROTECTED_ENV.search(w.text) for w in ws[1:]):
            return deny('세션 환경 변수(HERDR_CREW_ROLE·HFLOW_*) 변경·해제', 'env_tamper')
        hit, hargs = _is_hflow(ws)
        if hit:
            sub = next((a.text for a in hargs if not a.text.startswith('-')), None)
            if sub is not None and sub != 'queue':
                return deny('메인 전용 hflow 명령(%s)' % sub, 'main_only', human=False)
            if sub == 'queue':
                qargs = hargs[[a.text for a in hargs].index('queue') + 1:]
                qsub = next((a.text for a in qargs if not a.text.startswith('-')), None)
                if qsub is not None and qsub not in HFLOW_SUB:
                    return deny('메인 전용 hflow queue 명령(%s)' % qsub, 'main_only', human=False)
    for text in texts:
        if text.lower().startswith('env:') and PROTECTED_ENV.search(text):
            return deny('세션 환경 변수(HERDR_CREW_ROLE·HFLOW_*) 변경·해제', 'env_tamper')
    if not safe_output:
        skip = _pattern_indexes(words, dialect)
        for index, text in enumerate(texts):
            if index in skip:
                continue
            comps = [c.lower() for c in re.split(r'[\\/]+', text) if c]
            if gp.QUEUE_DIR in comps:
                return deny('큐 폴더(.herdr-flow) 직접 접근', 'queue')
            if gp.GIT_DIR in comps:
                return deny('.git 내부 직접 접근', 'git')
    return None


RAW_DENY = (
    (re.compile(r'(?<![\w.-])\.(?:git|herdr-flow)(?=[\\/\s"\';|&)<>]|$)'), '큐 폴더·.git 직접 접근', 'queue'),
    (re.compile(r'(?<![\w.-])(?:%s)(?![\w.-])' % '|'.join(sorted(NETWORK_CMDS, key=len, reverse=True)), re.I), '외부 전송·네트워크 명령', 'network'),
    (re.compile(r'(?<![\w.-])(?:%s)(?![\w.-])' % '|'.join(sorted(DEPLOY_CMDS, key=len, reverse=True))), '배포·외부 서비스 명령', 'deploy'),
    (re.compile(r'(?<![\w.-])git(?:\s+-\S+(?:\s+\S+)?)*\s+(?:push|send-email|request-pull)\b'), 'git push', 'push'),
    (re.compile(r'(?i)(?<![\w$])(?:HERDR_CREW_ROLE|HERDR_ENV|HFLOW_[A-Z0-9_]+)\s*\+?='), '세션 환경 변수 변경', 'env_tamper'),
    (re.compile(r'(?i)\b(?:unset|export|setx|set|declare|typeset|readonly|remove-item|ri|del)\b[^\n;&|]*?'
                r'\b(?:HERDR_CREW_ROLE|HERDR_ENV|HFLOW_[A-Z0-9_]+)\b'), '세션 환경 변수 해제·변경', 'env_tamper'),
    (re.compile(r'(?i)SetEnvironmentVariable\s*\(\s*[\'"]?(?:HERDR_CREW_ROLE|HERDR_ENV|HFLOW_)'), '세션 환경 변수 변경', 'env_tamper'),
    (re.compile(r'(?i)(?<![\w.-])hflow(?:\.cmd|\.exe|\.py)?\s+(?:gate|worktree|crew|install-hosts|watch|daemon|start|decide|status)\b'), '메인 전용 hflow 명령', 'main_only'),
    (re.compile(r'(?i)(?<![\w.-])hflow(?:\.cmd|\.exe|\.py)?\s+queue\s+(?:add|lease|reclaim|accept|reject|requeue|cancel|permit|deny|snapshot|log)\b'),
     '메인 전용 hflow queue 명령', 'main_only'),
)


def raw_scan(text, dialect='bash'):
    """해석이 불확실한 문자열에서 강한 신호만 찾는다."""
    if dialect == 'powershell':
        text = re.sub(r'(?i)(?<![\w.-])sls(?![\w.-])', 'select-string', text)
    for regex, reason, rule in RAW_DENY:
        if regex.search(text):
            return deny(reason, rule, human=(rule != 'main_only'))
    return None


# ---- 허용 규칙 ------------------------------------------------------------

def _cls(access, text, op, glob=False):
    """셸 단어 하나의 경로 판정. 변수·치환이 들어 있으면 값을 알 수 없으니 보호 경로만 걸러내고 올린다."""
    if '$' in text or '`' in text:
        kind = gp.protected_kind(gp.parts_lower(text), False)
        if kind in ('queue', 'git', 'secret'):
            return deny('보호 경로(%s) 접근: %s' % (kind, text[:100]), kind)
        return escalate('변수·치환이 있는 경로는 확정할 수 없다: %s' % text[:100], 'expansion_path')
    return access.classify(text, op, glob=glob)


def _check_reader(cmd, args, access, dialect):
    mode, forbidden = READERS[cmd]
    words = []
    for word in args:
        text = word.text
        if _is_option(word):
            low = text.lower()
            if any(low == f or low.startswith(f + '=') for f in forbidden):
                return escalate('쓰기·실행 옵션(%s)이 있는 읽기 명령' % text, 'unsafe_option')
            if '/' in text or '\\' in text:
                return escalate('옵션에 경로가 붙어 있다: %s' % text, 'option_path')
            continue
        words.append(word)
    if mode == 'none':
        return allow('읽기 명령', 'reader')
    if cmd == 'find':
        lead = []
        for word in args:
            if word.text.startswith(('-', '(', '!')):
                break
            lead.append(word)
        words = lead or [Word('.', False, False)]
    elif cmd == 'grep':
        patterns, files = _grep_args(args, dialect)
        skip = {id(args[i]) for i in patterns}
        words = [w for w in words if id(w) not in skip] + [w for w in files if all(w is not x for x in words)]
    elif cmd == 'uniq' and len(words) > 1:
        return escalate('uniq의 두 번째 인자는 출력 파일이다', 'unsafe_option')
    out = [_cls(access, w.text, 'read', glob=w.glob) for w in words]
    return worst(out) if out else allow('읽기 명령', 'reader')


def _split_flags(args):
    flags, rest = [], []
    for word in args:
        (flags if _is_option(word) else rest).append(word)
    return flags, rest


def _recursive(flags, dialect):
    for word in flags:
        low = word.text.lower()
        if dialect == 'powershell':
            if low.startswith('-r'):
                return True
        elif low.startswith('--'):
            if low == '--recursive':
                return True
        elif 'r' in low[1:] or 'R' in word.text[1:]:
            return True
    return False


def _glob_scope(pattern):
    """글롭을 (와일드카드 앞의 폴더, 마지막 조각 패턴)으로 가른다. 와일드카드가 없으면 None."""
    parts = [p for p in pattern.replace('\\', '/').split('/')]
    for index, part in enumerate(parts):
        if any(c in part for c in gp.GLOB_CHARS):
            prefix = '/'.join(parts[:index]) or ('/' if index else '.')
            last = next(p for p in reversed(parts) if p)
            return prefix, '*' if last == '**' else last
    return None


def _check_rm(args, access, dialect):
    flags, paths = _split_flags(args)
    for word in flags:
        low = word.text.lower()
        if dialect == 'powershell':
            if low not in ('-recurse', '-force', '-verbose', '-r', '-f'):
                return escalate('알 수 없는 Remove-Item 옵션: %s' % word.text, 'unsafe_option')
        elif low.startswith('--'):
            if low not in ('--recursive', '--force', '--verbose', '--cached', '--ignore-unmatch', '--quiet'):
                return escalate('알 수 없는 rm 옵션: %s' % word.text, 'unsafe_option')
        elif not set(word.text[1:]) <= set('rfRvq'):
            return escalate('알 수 없는 rm 옵션: %s' % word.text, 'unsafe_option')
    if not paths:
        return escalate('삭제할 경로가 없다', 'unsafe_option')
    recursive = _recursive(flags, dialect)
    targets = []
    verdicts = []
    for word in paths:
        if word.glob:
            found = access.glob_matches(word.text)
            if found is None:
                verdicts.append(_cls(access, word.text, 'delete', glob=True))
                scope = _glob_scope(word.text)
                if scope:   # 풀지 않는 패턴도 그 폴더 아래에서 이름이 맞는 파일 수는 셀 수 있다(대량 삭제 판정용)
                    access.deleted |= access.files_under([scope[0]], True, name=scope[1])
                continue
            targets.extend(found)
        else:
            targets.append(word.text)
    targets = list(dict.fromkeys(targets))
    for target in targets[:access.ctx.max_glob]:
        verdicts.append(_cls(access, target, 'delete'))
    access.deleted |= access.files_under(targets, recursive)
    total = len(access.deleted)
    if total >= access.ctx.bulk_threshold:
        verdicts.append(deny('파일 %d개 이상 삭제(기준 %d개)' % (total, access.ctx.bulk_threshold), 'bulk_delete'))
    result = worst(verdicts)
    return result if result.kind != 'allow' else allow('범위 안 삭제', 'rm')


def _check_fs(cmd, args, access, dialect):
    flags, paths = _split_flags(args)
    letters = {'mkdir': 'pv', 'touch': 'acm', 'cp': 'rRapvnf', 'mv': 'vnf'}[cmd]
    for word in flags:
        low = word.text
        if dialect == 'powershell':
            if low.lower() not in ('-recurse', '-force', '-verbose', '-r', '-f'):
                return escalate('알 수 없는 옵션: %s' % word.text, 'unsafe_option')
        elif low.startswith('--'):
            if low not in ('--parents', '--verbose', '--recursive', '--force', '--no-clobber'):
                return escalate('알 수 없는 옵션: %s' % word.text, 'unsafe_option')
        elif not set(low[1:]) <= set(letters):
            return escalate('알 수 없는 옵션: %s' % word.text, 'unsafe_option')
    if any(w.glob for w in paths):
        return escalate('와일드카드 경로의 쓰기·이동은 범위를 확정할 수 없다', 'glob_write')
    if cmd in ('mkdir', 'touch'):
        if not paths:
            return escalate('경로가 없다', 'unsafe_option')
        return worst([_cls(access, w.text, 'write') for w in paths]) if paths else allow()
    if len(paths) < 2:
        return escalate('원본과 대상이 필요하다', 'unsafe_option')
    *sources, target = paths
    verdicts = [_cls(access, target.text, 'write')]
    for word in sources:
        verdicts.append(_cls(access, word.text, 'delete' if cmd == 'mv' else 'read'))
        if cmd == 'mv':
            verdicts.append(_cls(access, word.text, 'write'))
    return worst(verdicts)


GIT_COMMIT_LONG_VALUE = ('--message', '--file', '--author', '--date')


def _check_commit(rest, access):
    out = []
    i = 0
    while i < len(rest):
        text = rest[i].text
        value = None
        if text.startswith('--') and text != '--':
            name, eq, value = text.partition('=')
            if name not in GIT_COMMIT_OPTS:
                return escalate('git commit 옵션(%s)' % text, 'unsafe_option')
            if name in GIT_COMMIT_LONG_VALUE:
                if not eq:
                    i += 1
                    value = rest[i].text if i < len(rest) else None
                    if value is None:
                        return escalate('git commit 옵션 값이 없다: %s' % text, 'unsafe_option')
                if name == '--file' and value != '-':
                    out.append(_cls(access, value, 'read'))
        elif text.startswith('-') and len(text) > 1 and text != '--':
            letters = text[1:]
            for k, ch in enumerate(letters):
                if ch not in GIT_COMMIT_LETTERS:
                    return escalate('git commit 옵션(%s)' % text, 'unsafe_option')
                if ch in 'mF':
                    value = letters[k + 1:]
                    if not value:
                        i += 1
                        value = rest[i].text if i < len(rest) else None
                        if value is None:
                            return escalate('git commit 옵션 값이 없다: %s' % text, 'unsafe_option')
                    if ch == 'F' and value != '-':
                        out.append(_cls(access, value, 'read'))
                    break
        else:
            return escalate('git commit에 경로 인자가 있다(부분 커밋)', 'unsafe_option')
        i += 1
    return worst(out) if out else allow('git commit', 'git_commit')


def _rev_path(text):
    """`<rev>:<path>`는 경로 부분만 판정한다(드라이브 문자 `C:`는 그대로)."""
    rev, sep, path = text.partition(':')
    return path if sep and len(rev) > 1 and path else text


def _check_git(args, access):
    sub, rest, odd = _git_subcommand(args)
    if sub is None:
        return escalate('git 하위 명령이 없다', 'unsafe_option')
    if odd:
        return escalate('git 전역 옵션(-C·-c·--git-dir 등)은 범위를 확정할 수 없다', 'git_global_option')
    flags, words = _split_flags(rest)
    for word in flags:
        low = word.text.lower()
        if any(low == bad.lower() or low.startswith(bad.lower() + '=') for bad in GIT_BAD_OPTS):
            return escalate('git 옵션(%s)이 파일을 쓰거나 밖을 읽는다' % word.text, 'unsafe_option')
    after_dd = []
    seen_dd = False
    for word in rest:
        if word.text == '--':
            seen_dd = True
            continue
        if seen_dd:
            after_dd.append(word)
    if sub in GIT_READ:
        paths = [w for w in words if _looks_pathy(w.text)] + after_dd
        out = [_cls(access, _rev_path(w.text), 'read', glob=w.glob) for w in paths]
        return worst(out) if out else allow('git 읽기', 'git_read')
    if sub == 'branch':
        if all(w.text in LIST_OPTS or w.text.startswith('--list') for w in flags) and not words:
            return allow('git branch 목록', 'git_read')
        return escalate('git branch로 브랜치를 만들거나 지운다', 'git_write')
    if sub == 'add':
        for word in flags:
            if word.text not in GIT_ADD_OPTS and word.text not in ('-A', '-u', '-N', '-v', '-n'):
                return escalate('git add 옵션(%s)' % word.text, 'unsafe_option')
        out = [_cls(access, w.text, 'read', glob=w.glob) for w in words + after_dd]
        return worst(out) if out else allow('git add', 'git_add')
    if sub == 'commit':
        return _check_commit(rest, access)
    if sub == 'rm':
        return _check_rm(rest, access, 'bash')
    if sub == 'mv':
        return _check_fs('mv', rest, access, 'bash')
    if sub == 'restore':
        if any(w.text in ('--staged', '-S') for w in flags) and not any(w.text in ('--worktree', '-W', '--source', '-s') for w in flags):
            out = [_cls(access, w.text, 'read') for w in words + after_dd]
            return worst(out) if out else escalate('복원할 경로가 없다', 'unsafe_option')
        return escalate('git restore는 작업 파일을 되돌린다', 'git_write')
    return escalate('허용 목록에 없는 git 명령(%s)' % sub, 'git_other')


def _check_hflow(hargs):
    """서브가 쓸 수 있는 hflow 호출만 allow(거부는 deny_scan이 먼저 걸렀다)."""
    texts = [a.text for a in hargs]
    if not texts or all(t.startswith('-') for t in texts):
        return allow('hflow 도움말', 'hflow')
    if texts[0] == 'queue':
        qsub = next((t for t in texts[1:] if not t.startswith('-')), None)
        if qsub in HFLOW_SUB:
            return allow('서브용 hflow queue 명령', 'hflow_sub')
    return escalate('허용 목록에 없는 hflow 호출', 'hflow_other')


def _decode_ps(word):
    try:
        return base64.b64decode(word, validate=True).decode('utf-16-le')
    except Exception:
        return None


def _check_nested(first, rest, access, dialect, depth):
    args = rest[1:]
    if first in SHELL_PROGRAMS:
        script = None
        k = 0
        while k < len(args):
            text = args[k].text
            if re.fullmatch(r'-[a-zA-Z]+', text) and text.endswith('c'):
                if k + 1 < len(args):
                    script = args[k + 1].text
                    if k + 2 < len(args):
                        return escalate('셸 -c 뒤에 인자가 더 있다', 'nested_shell')
                break
            if text in ('-l', '-e', '-u', '-x', '-i', '--login', '--noprofile', '--norc'):
                k += 1
                continue
            if text == '-o' and k + 1 < len(args):
                k += 2
                continue
            return escalate('셸 실행 옵션을 해석하지 못했다: %s' % text, 'nested_shell')
        if script is None:
            return escalate('셸에 실행할 문자열이 없다', 'nested_shell')
        return analyze_text(script, 'bash', access, depth + 1)
    if first == 'cmd':
        for k, word in enumerate(args):
            if word.text.lower() in ('/c', '/k', '/s', '/r'):
                inner = analyze_text(' '.join(w.text for w in args[k + 1:]), 'bash', access, depth + 1)
                return inner if inner.kind == 'deny' else escalate('cmd.exe로 실행한다', 'nested_shell')
        return escalate('cmd.exe 실행 옵션을 해석하지 못했다', 'nested_shell')
    if first in PS_PROGRAMS:
        k = 0
        while k < len(args):
            low = args[k].text.lower()
            if low in ('-noprofile', '-noninteractive', '-nologo', '-noninteractive', '-mta', '-sta'):
                k += 1
            elif low in ('-executionpolicy', '-ep', '-windowstyle', '-outputformat', '-inputformat', '-version'):
                k += 2
            elif low in ('-command', '-c'):
                script = ' '.join(w.text for w in args[k + 1:])
                if not script.strip():
                    return escalate('PowerShell에 실행할 문자열이 없다', 'nested_shell')
                return analyze_text(script, 'powershell', access, depth + 1)
            elif low in ('-encodedcommand', '-e', '-enc', '-ec') and k + 1 < len(args):
                script = _decode_ps(args[k + 1].text)
                if script is None:
                    return escalate('인코딩된 PowerShell 명령을 풀지 못했다', 'nested_shell')
                return analyze_text(script, 'powershell', access, depth + 1)
            else:
                return escalate('PowerShell 실행 옵션을 해석하지 못했다: %s' % args[k].text, 'nested_shell')
        return escalate('PowerShell에 실행할 문자열이 없다', 'nested_shell')
    return None


def analyze_segment(words, dialect, access, depth):
    verdict = deny_scan(words, dialect)
    if verdict is not None:
        return verdict
    assigns = []
    i = 0
    while i < len(words) and not words[i].quoted and ASSIGNMENT.match(words[i].text):
        assigns.append(words[i].text)
        i += 1
    rest = words[i:]
    if assigns:
        for text in assigns:
            if PROTECTED_ENV_NAME.match(text.split('=', 1)[0].rstrip('+')):
                return deny('세션 환경 변수(HERDR_CREW_ROLE·HFLOW_*) 변경', 'env_tamper')
        return escalate('환경 변수를 덮어쓴 채 실행한다', 'env_assign')
    if not rest:
        return allow('빈 명령', 'empty')
    first = _base(rest[0].text)
    cmd = _canonical(rest[0].text, dialect)
    args = rest[1:]
    nested = _check_nested(first, rest, access, dialect, depth) if (first in SHELL_PROGRAMS or first in PS_PROGRAMS or first == 'cmd') else None
    if nested is not None:
        return nested
    hit, hargs = _is_hflow(rest)
    if hit:
        return _check_hflow(hargs)
    if cmd in READERS:
        return _check_reader(cmd, args, access, dialect)
    if cmd == 'cd':
        if not args:
            return escalate('cd 대상이 없다', 'cd')
        out = [_cls(access, w.text, 'read') for w in args if not _is_option(w)]
        return worst(out) if out else escalate('cd 대상이 없다', 'cd')
    if cmd == 'git':
        return _check_git(args, access)
    if cmd == 'rm':
        return _check_rm(args, access, dialect)
    if cmd in ('mkdir', 'touch', 'cp', 'mv'):
        return _check_fs(cmd, args, access, dialect)
    return escalate('허용 목록에 없는 명령(%s)' % rest[0].text, 'unknown_command')


INLINE_CODE = re.compile(r'(?i)(?<![\w.-])(?:python[\d.]*|py|node|ruby|perl|php|deno|bun|bash|sh|zsh|pwsh|powershell|cmd)'
                         r'(?:\.exe)?["\']?\s+(?:\S+\s+)*?(?:-c|-e|-r|--eval|-command|/c)(?=\s)')


def acceptance_denial(command, ctx):
    """acceptance 명령이 거부 목록에 걸리면 deny 판정, 아니면 None. 큐 등록·제안 승인과 L1 자동 허용 앞에서 부른다.

    서브·메인이 적은 문자열이 그대로 실행되므로 두 셸 문법으로 모두 본다. 인터프리터에 코드를 직접 넘기는 명령은 문자열 안의
    강한 신호(`git push`·`curl` 등)도 찾는다. 저장소 안 스크립트가 무엇을 하는지는 알 수 없다(`security.md`의 한계).
    """
    plain = dataclasses.replace(ctx, acceptance=None)
    for dialect in ('bash', 'powershell'):
        verdict = analyze_text(command, dialect, Access(plain))
        if verdict.kind == 'deny':
            return verdict
        if INLINE_CODE.search(command):
            found = raw_scan(command, dialect)
            if found:
                return found
    return None


def normalize(text):
    return ' '.join(str(text).split())


def analyze_text(text, dialect, access, depth=0):
    if not isinstance(text, str):
        return deny('명령이 문자열이 아니다', 'bad_input', human=False)
    if depth > MAX_DEPTH:
        return escalate('셸 중첩이 너무 깊다', 'nested_shell')
    if len(text) > MAX_COMMAND:
        return escalate('명령이 너무 길다', 'too_long')
    strong, weak = guard_secrets.scan(text)
    if strong:
        return deny('명령에 비밀 값(%s)이 들어 있다' % ', '.join(strong), 'secret_content')
    ctx = access.ctx
    # 원문이 같아야 한다(앞뒤 공백만 무시). 공백·줄바꿈을 정리해 비교하면 한 줄 명령이 두 명령으로 바뀐 것도 같아진다.
    if ctx.acceptance and text.strip() == ctx.acceptance.strip() and access.cwd_inside():
        return acceptance_denial(text, ctx) or allow('등록된 acceptance 명령', 'acceptance')
    if depth == 0:
        access.deleted = set()
    lookalike = []
    if dialect == 'powershell':
        plain = text.translate(PS_LOOKALIKE)
        if plain != text:
            lookalike.append('PowerShell이 따옴표·대시·공백으로 보는 유니코드 문자')
            text = plain
    try:
        parsed = tokenize(text, dialect)
    except ShellParseError as exc:
        raw = raw_scan(text, dialect)
        return raw or escalate('명령을 해석하지 못했다: %s' % exc, 'unparsed')
    verdicts = []
    reasons = parsed.complex + lookalike
    if reasons:
        verdicts.append(escalate('복합 구문이라 확정할 수 없다: ' + ', '.join(reasons), 'complex'))
        raw = raw_scan(text, dialect)
        if raw:
            verdicts.append(raw)
    verdicts += [analyze_segment(seg, dialect, access, depth) for seg in parsed.segments]
    if weak:
        verdicts.append(escalate('명령에 비밀 값처럼 보이는 내용이 있다(%s)' % ', '.join(weak), 'secret_weak'))
    if not parsed.segments and not reasons:
        return allow('빈 명령', 'empty')
    result = worst(verdicts)
    if result.kind == 'allow' and not access.cwd_inside():
        return escalate('현재 폴더가 작업 폴더 밖이다', 'cwd_outside')
    return result
