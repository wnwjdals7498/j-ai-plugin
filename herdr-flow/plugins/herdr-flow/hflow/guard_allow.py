"""셸 명령의 자동 허용 목록(fail-closed).

`guard_shell`은 거부 규칙과 "올려야 하는 이유"를 찾고, 자동 허용은 여기에서만 정한다. 거부에 걸리지 않았어도 이 목록에
맞지 않으면 L2(메인의 일회성 허용)로 올린다. 허용은 셋뿐이다.
  (가) 원문이 등록된 acceptance와 같은 명령(`guard_shell.analyze_text`가 판정)
  (나) 플러그인의 실제 경로로 부르는 서브용 `hflow queue` 명령
  (다) 경로 없는 이름의 작은 읽기 전용 명령과 아래에 적힌 옵션
파일 쓰기·편집은 파일 도구가 훅에서 직접 판정하므로 셸로 바꾸는 명령은 자동 허용에 넣지 않는다.
"""
from __future__ import annotations

import os
import re
import sys
from collections import namedtuple
from pathlib import Path

from . import guard_shell
from .guard_types import ALLOW

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
HFLOW_SCRIPT = str(PLUGIN_ROOT / 'scripts' / 'hflow.py')
HFLOW_BINS = (str(PLUGIN_ROOT / 'bin' / 'hflow'), str(PLUGIN_ROOT / 'bin' / 'hflow.cmd'))
BARE_PYTHON = ('python', 'python3', 'py')
# 셸(특히 PowerShell)이 따옴표·대시·공백·줄바꿈으로 볼 수 있는 문자. 하나라도 있으면 자동 허용하지 않는다.
UNSAFE_CHARS = re.compile('[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\x85\xa0  -‏–-―‘-‟'
                          ' -  ⁠　﻿]|\r(?!\n)')
GLOB_CHARS = '*?['


# ---- bash: 이름 -> 옵션 ------------------------------------------------------

Opts = namedtuple('Opts', 'flags values long_flags long_values number')


def _opts(flags='', values='', long_flags=(), long_values=(), number=False):
    return Opts(flags, values, frozenset(long_flags), frozenset(long_values), number)


BASH = {
    'ls': _opts('laA1hRrtSd', long_flags=('--all', '--almost-all', '--color=never', '--color=auto')),
    'cat': _opts('nbsAvET', long_flags=('--number', '--show-all')),
    'head': _opts('qv', 'nc', long_values=('--lines', '--bytes'), number=True),
    'tail': _opts('qv', 'nc', long_values=('--lines', '--bytes'), number=True),
    'wc': _opts('lwcmL', long_flags=('--lines', '--words', '--bytes', '--chars')),
    'grep': _opts('nrilLHhcoqsvwxEFGPI', 'eABCm',
                  ('--recursive', '--line-number', '--ignore-case', '--files-with-matches', '--fixed-strings',
                   '--extended-regexp', '--count', '--word-regexp', '--invert-match', '--no-messages', '--only-matching',
                   '--quiet'),
                  ('--include', '--exclude', '--exclude-dir', '--max-count', '--context', '--after-context',
                   '--before-context', '--color', '--regexp'), number=True),
    'pwd': _opts('LP'),
}
ANY_ARGS = ('echo', 'true', 'false')

# ---- PowerShell: cmdlet -> {옵션: 값 종류} -----------------------------------

PS_CONTENT = {'-path': 'path', '-literalpath': 'path', '-totalcount': 'int', '-tail': 'int', '-raw': 'flag',
              '-encoding': 'value'}
PS_CHILD = {'-path': 'path', '-literalpath': 'path', '-filter': 'value', '-depth': 'int', '-recurse': 'flag',
            '-name': 'flag', '-file': 'flag', '-directory': 'flag', '-force': 'flag'}
PS_STRING = {'-pattern': 'value', '-path': 'path', '-literalpath': 'path', '-simplematch': 'flag',
             '-casesensitive': 'flag', '-list': 'flag', '-allmatches': 'flag', '-notmatch': 'flag', '-context': 'int'}
PS_SELECT = {'-first': 'int', '-last': 'int', '-skip': 'int'}
PS_NAMES = {'get-content': 'content', 'gc': 'content', 'cat': 'content', 'type': 'content',
            'get-childitem': 'child', 'gci': 'child', 'ls': 'child', 'dir': 'child',
            'select-string': 'string', 'sls': 'string', 'get-location': 'location', 'gl': 'location', 'pwd': 'location',
            'write-output': 'output', 'echo': 'output', 'select-object': 'select', 'select': 'select'}

# ---- git: 하위 명령 -> 허용 옵션 ----------------------------------------------

_STAT = r'--stat|--numstat|--shortstat|--name-only|--name-status|--no-color|--color=never|--no-ext-diff|--no-textconv'
GIT_OPTS = {
    'status': r'-s|-b|-sb|--short|--branch|--porcelain(=v[12])?|-u(no|normal|all)?|--untracked-files(=(no|normal|all))?',
    'diff': _STAT + r'|--cached|--staged|-p|--patch|-U\d+|--unified=\d+',
    'log': _STAT + r'|--oneline|-n\d*|-\d+|--max-count=\d+|-p|--patch|--graph|--decorate|--all|--no-merges|--reverse',
    'show': _STAT + r'|--oneline|-p|--patch|-s|--no-patch',
    'ls-files': r'-m|--modified|-o|--others|--exclude-standard|-c|--cached',
    'rev-parse': r'--abbrev-ref|--short(=\d+)?|--show-toplevel|--verify|--quiet',
    'branch': r'--show-current|--list|-a|-r|-v|-vv|--all|--remotes|--verbose',  # 이름 인자 없이(목록)만
}
GIT_GLOBAL = ('--no-pager', '-P', '--no-optional-locks', '--no-replace-objects')
DRIVE = re.compile(r'^[A-Za-z]:[\\/]')
ANCESTOR = re.compile(r'(?<=[\w}])(?:[~^]\d*)+(?=$|\.\.|:)')


def allowed(text, dialect, access):
    """이 셸 문자열을 L2 없이 실행해도 되는가. 해석이 조금이라도 불확실하면 False."""
    if UNSAFE_CHARS.search(text) or '--%' in text:  # `--%`는 PowerShell의 해석 중단 표식(따옴표가 무력해진다)
        return False
    try:
        parsed = guard_shell.tokenize(text, dialect)
    except guard_shell.ShellParseError:
        return False
    if parsed.complex or parsed.escapes:
        return False
    if not parsed.segments:
        return True
    if not access.cwd_inside():
        return False
    listed = []  # PowerShell 파이프라인 앞쪽 Get-ChildItem의 경로(뒤의 Select-String이 그 파일 내용을 읽는다)
    for words, join in zip(parsed.segments, parsed.joins):
        if words[0].glob or any(w.glob for w in words[1:]):
            return False
        if join != '|':
            listed = []
        args = _hflow_args(words, access)
        if args is not None:
            if not _hflow_ok(args) or (dialect == 'powershell' and join == '|'):
                return False
        elif words[0].text == 'git' or (dialect == 'powershell' and words[0].text.lower() == 'git'):
            if not _git_ok(words[1:], access) or (dialect == 'powershell' and join == '|'):
                return False
        elif dialect == 'powershell':
            if not _ps_ok(words, join, listed, access):
                return False
        elif not _bash_ok(words, access):
            return False
    return True


# ---- hflow -------------------------------------------------------------------

def _same_file(text, target):
    if not os.path.isabs(text):
        return False
    return os.path.normcase(os.path.realpath(text)) == os.path.normcase(os.path.realpath(target))


def _hflow_args(words, access):
    """플러그인의 실제 `hflow`를 부르는 토막이면 그 인자 목록, 아니면 None."""
    first = words[0].text
    trusted = (sys.executable,) + tuple(access.ctx.trusted_pythons)
    if first in BARE_PYTHON or any(os.path.isabs(p) and _same_file(first, p) for p in trusted if p):
        k = 2 if first == 'py' and len(words) > 1 and words[1].text == '-3' else 1
        if len(words) > k and _same_file(words[k].text, HFLOW_SCRIPT):
            return words[k + 1:]
        return None
    if any(_same_file(first, path) for path in HFLOW_BINS):
        return words[1:]
    return None


def _hflow_ok(args):
    texts = [a.text for a in args]
    if not texts or texts in (['--help'], ['-h']):
        return True
    return len(texts) >= 2 and texts[0] == 'queue' and texts[1] in guard_shell.HFLOW_SUB


# ---- 경로 --------------------------------------------------------------------

def _read_ok(access, text, inside_only=False):
    """글자 그대로의 파일 하나를 읽어도 되는가(와일드카드는 무엇이 걸릴지 알 수 없어 허용하지 않는다)."""
    if not text or any(c in text for c in GLOB_CHARS):
        return False
    if access.classify(text, 'read').kind != ALLOW:
        return False
    return not inside_only or access.resolve(text).inside


# ---- bash --------------------------------------------------------------------

def _parse_posix(args, opts):
    """(위치 인자, 쓰인 옵션 이름 집합). 모르는 옵션이 있으면 None."""
    rest, used = [], set()
    i = 0
    while i < len(args):
        text = args[i].text
        if text == '--':
            rest.extend(a.text for a in args[i + 1:])
            break
        if text.startswith('--'):
            name, eq, _value = text.partition('=')
            if not (text in opts.long_flags or (eq and name in opts.long_values)):
                return None
            used.add(name)
        elif text.startswith('-') and len(text) > 1:
            letters = text[1:]
            if not (opts.number and letters.isdigit()):
                for k, ch in enumerate(letters):
                    if ch in opts.values:
                        used.add('-' + ch)
                        if not letters[k + 1:]:
                            i += 1
                            if i >= len(args):
                                return None
                        break
                    if ch not in opts.flags:
                        return None
                    used.add('-' + ch)
        else:
            rest.append(text)
        i += 1
    return rest, used


def _bash_ok(words, access):
    name, args = words[0].text, words[1:]
    if name in ANY_ARGS:
        return True
    opts = BASH.get(name)
    if opts is None:
        return False
    parsed = _parse_posix(args, opts)
    if parsed is None:
        return False
    paths, used = parsed
    if name == 'pwd':
        return not paths
    if name == 'grep':
        if not used & {'-e', '--regexp'}:
            if not paths:
                return False
            paths = paths[1:]  # 첫 위치 인자는 패턴이다
        if used & {'-r', '--recursive'}:
            return all(access.search_safe(p) for p in (paths or ['.']))
    return all(_read_ok(access, p) for p in paths)


# ---- PowerShell --------------------------------------------------------------

def _parse_ps(args, table):
    """(위치 인자 문자열, {옵션: 값}). 모르는 옵션·배열(,)이 있으면 None."""
    rest, options = [], {}
    i = 0
    while i < len(args):
        word = args[i]
        if not word.quoted and ',' in word.text:
            return None
        if not word.quoted and word.text.startswith('-') and len(word.text) > 1:
            name = word.text.lower()
            kind = table.get(name)
            if kind is None:
                return None
            if kind == 'flag':
                options[name] = True
            else:
                i += 1
                if i >= len(args) or (not args[i].quoted and ',' in args[i].text):
                    return None
                if kind == 'int' and not args[i].text.isdigit():
                    return None
                options[name] = args[i].text
        else:
            rest.append(word.text)
        i += 1
    return rest, options


def _ps_path(access, text):
    # `Env:`·`HKLM:` 같은 PowerShell 공급자 경로와 쉼표 배열은 파일 경로가 아니다.
    if ',' in text or (':' in text and not DRIVE.match(text)):
        return False
    return _read_ok(access, text)


def _ps_ok(words, join, listed, access):
    kind = PS_NAMES.get(words[0].text.lower())
    if kind is None:
        return False
    if join == '|' and kind not in ('select', 'string'):
        return False
    if kind == 'output':
        return True
    table = {'content': PS_CONTENT, 'child': PS_CHILD, 'string': PS_STRING, 'select': PS_SELECT, 'location': {}}[kind]
    parsed = _parse_ps(words[1:], table)
    if parsed is None:
        return False
    rest, options = parsed
    paths = [v for k, v in options.items() if k in ('-path', '-literalpath')]
    if kind in ('location', 'select'):
        return not rest
    if kind == 'string':
        if '-pattern' not in options:
            if not rest:
                return False
            rest = rest[1:]
        paths += rest
        if join == '|':
            return not paths and all(access.search_safe(p) for p in listed)
        return all(_ps_path(access, p) for p in paths)
    paths += rest
    if kind == 'child':
        listed.extend(paths or ['.'])
    return all(_ps_path(access, p) for p in paths)


# ---- git ---------------------------------------------------------------------

def _git_ok(args, access):
    i = 0
    while i < len(args) and args[i].text in GIT_GLOBAL:
        i += 1
    if i >= len(args) or args[i].text not in GIT_OPTS:
        return False
    sub, rest = args[i].text, args[i + 1:]
    if sub == 'branch' and not all(w.text.startswith('-') for w in rest):
        return False  # 이름이 있으면 브랜치를 만든다
    pattern = re.compile(GIT_OPTS[sub])
    after = False
    k = 0
    while k < len(rest):
        text = rest[k].text
        if not after and text == '--':
            after = True
        elif not after and text.startswith('-') and len(text) > 1:
            if not pattern.fullmatch(text):
                return False
            if text == '-n':
                k += 1
                if k >= len(rest) or not rest[k].text.isdigit():
                    return False
        else:
            if not after:
                text = ANCESTOR.sub('', text)  # `HEAD~1`·`HEAD^`는 리비전 표기다(8.3 짧은 이름으로 읽지 않는다)
            rev, sep, path = text.partition(':')
            if sep and not DRIVE.match(text):
                if not rev or not path or not _read_ok(access, path, inside_only=True):
                    return False
            elif not _read_ok(access, text, inside_only=True):
                return False
        k += 1
    return True
