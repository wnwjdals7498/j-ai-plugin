"""L1 훅의 경로 판정: 작업 폴더 안팎, 보호 경로(큐·.git·비밀·훅 설정)를 가른다.

경로는 `ntpath`/`posixpath` 중 `flavor`에 맞는 쪽으로 어휘적으로 정규화하고, flavor가 실행 중인 OS와 같을 때만
`realpath`로 심볼릭 링크·8.3 짧은 이름·대소문자를 실제 파일시스템 기준으로 푼다. 판정할 수 없는 경로는 `invalid`로
돌려 호출한 쪽이 거부하게 한다(fail-closed).
"""
from __future__ import annotations

import ntpath
import os
import posixpath
import re
from collections import namedtuple

MAX_PATH_TEXT = 4096
GLOB_CHARS = '*?['
NT_BAD_CHARS = '<>|"'
SHORT_NAME = re.compile(r'^[^.~]{1,8}~\d+(\.[^.]{0,3})?$')

QUEUE_DIR = '.herdr-flow'
GIT_DIR = '.git'
FLOW_DOC_DIR = '.hflow'                       # 서브가 문서를 쓰는 worktree 안 폴더(항상 허용)
HOOK_CONFIG_DIRS = ('.claude', '.codex', '.gemini', '.agents', '.githooks', '.husky')
HOOK_CONFIG_FILES = ('.mcp.json', '.pre-commit-config.yaml', '.pre-commit-config.yml', 'lefthook.yml', 'lefthook.yaml')
# 비밀 값이 들어 있기 쉬운 파일·폴더 이름(소문자 비교)
SECRET_DIRS = ('.ssh', '.aws', '.gnupg', '.kube', '.azure', '.config/gcloud', '.docker')
SECRET_NAMES = ('.netrc', '.npmrc', '.pypirc', '.git-credentials', '.credentials.json', 'credentials', 'credentials.json',
                'kubeconfig', 'id_rsa', 'id_dsa', 'id_ecdsa', 'id_ed25519', 'secrets.json', 'secrets.yml', 'secrets.yaml',
                'secrets.toml', 'secrets.env', 'secrets.txt', 'terraform.tfvars')
SECRET_SUFFIXES = ('.pem', '.key', '.p12', '.pfx', '.jks', '.keystore', '.tfstate', '.ppk', '.kdbx')
ENV_OK_SUFFIXES = ('.example', '.sample', '.template', '.dist')

Resolved = namedtuple('Resolved', 'path rel inside invalid')


def mod_for(flavor):
    return ntpath if flavor == 'nt' else posixpath


def _components(text):
    return [part for part in re.split(r'[\\/]+', text) if part]


def _is_glob(text):
    return any(ch in text for ch in GLOB_CHARS)


def _bad(reason):
    return Resolved(None, None, False, reason)


def lexical(raw, base, flavor, glob=False):
    """어휘적 정규화. `(경로, 사유)` — 판정할 수 없으면 경로가 None이다."""
    mod = mod_for(flavor)
    if not isinstance(raw, str) or not raw.strip():
        return None, '경로가 비어 있거나 문자열이 아니다'
    if '\0' in raw or len(raw) > MAX_PATH_TEXT:
        return None, '경로에 널 문자가 있거나 너무 길다'
    text = raw
    if text.startswith('~'):
        return None, '`~` 경로는 해석하지 않는다'
    if flavor == 'nt':
        text = text.replace('/', '\\')
        if text.startswith('\\\\?\\UNC\\'):
            text = '\\\\' + text[8:]
        elif text.startswith('\\\\?\\') and len(text) > 5 and text[5] == ':':
            text = text[4:]
        elif text.startswith('\\\\?\\') or text.startswith('\\\\.\\'):
            return None, '장치 경로(\\\\?\\, \\\\.\\)는 해석하지 않는다'
        drive, tail = ntpath.splitdrive(text)
        if drive.startswith('\\\\'):
            pass  # UNC: 어휘 비교에서 작업 폴더 밖이 된다
        elif drive and not tail.startswith('\\'):
            return None, '드라이브 상대 경로(C:foo)는 해석하지 않는다'
        elif not drive and tail.startswith('\\'):
            base_drive = ntpath.splitdrive(base)[0] if base else ''
            text = base_drive + tail
        if ':' in ntpath.splitdrive(text)[1]:
            return None, 'NTFS 대체 데이터 스트림(`:`)은 해석하지 않는다'
        for comp in _components(ntpath.splitdrive(text)[1]):
            if comp in ('.', '..'):
                continue
            if comp != comp.rstrip(' .'):
                return None, '끝이 점·공백인 이름은 Windows가 다르게 해석한다: %r' % comp
            if any(ch in comp for ch in NT_BAD_CHARS):
                return None, '경로에 쓸 수 없는 문자가 있다: %r' % comp
    if not mod.isabs(text):
        if not base:
            return None, '기준 폴더가 없어 상대 경로를 풀 수 없다'
        text = mod.join(base, text)
    return mod.normpath(text), None


def contains(root, path, flavor):
    mod = mod_for(flavor)
    a, b = mod.normcase(mod.normpath(root)), mod.normcase(mod.normpath(path))
    try:
        return mod.commonpath([a, b]) == a
    except ValueError:
        return False


def real(path, flavor):
    """flavor가 실행 중인 OS와 같을 때만 실제 파일시스템 기준으로 푼다."""
    if flavor != os.name:
        return path
    if flavor == 'nt' and path.startswith('\\\\'):
        return path  # UNC는 realpath가 네트워크를 조회해 오래 멈출 수 있다. 어휘로만 판정한다
    return os.path.realpath(path)


def resolve(raw, base, root, flavor=None, glob=False):
    """`raw`를 `base` 기준으로 풀어 작업 폴더 `root`와 견준다.

    glob이면 첫 와일드카드 칸 앞까지(고정 접두)만 푼다. 결과의 `rel`은 작업 폴더 안일 때만 `/` 구분 상대 경로다.
    """
    flavor = flavor or os.name
    mod = mod_for(flavor)
    text = raw
    if glob and isinstance(raw, str):
        parts = re.split(r'([\\/]+)', raw)
        fixed = []
        for part in parts:
            if _is_glob(part):
                break
            fixed.append(part)
        text = ''.join(fixed).rstrip('\\/') or ('.' if not raw.startswith(('/', '\\')) else raw[:1])
    path, why = lexical(text, base, flavor, glob=False)
    if path is None:
        return _bad(why)
    resolved = real(path, flavor)
    if flavor == 'nt':
        resolved = lexical(resolved, base, flavor)[0] or resolved
    for comp in _components(mod.splitdrive(resolved)[1]):
        if SHORT_NAME.match(comp):
            return _bad('8.3 짧은 이름을 실제 이름으로 풀지 못했다: %r' % comp)
    root_real = real(mod.normpath(root), flavor) if root else None
    inside = bool(root_real) and contains(root_real, resolved, flavor)
    rel = None
    if inside:
        rel = mod.relpath(resolved, root_real).replace('\\', '/')
        rel = '' if rel == '.' else rel
    return Resolved(resolved, rel, inside, None)


def parts_lower(text):
    return [part.lower() for part in _components(text)]


def protected_kind(parts, flow_dir_hit=False):
    """경로 칸 목록(소문자)에서 보호 종류를 돌려준다: queue | git | secret | hookcfg | None."""
    if flow_dir_hit or QUEUE_DIR in parts:
        return 'queue'
    if GIT_DIR in parts:
        return 'git'
    if _secret(parts):
        return 'secret'
    if any(part in HOOK_CONFIG_DIRS for part in parts) or (parts and parts[-1] in HOOK_CONFIG_FILES):
        return 'hookcfg'
    return None


def _secret(parts):
    if not parts:
        return False
    joined = '/'.join(parts)
    if any(('/' + d + '/') in ('/' + joined + '/') for d in SECRET_DIRS):
        return True
    name = parts[-1]
    if name in SECRET_NAMES or name.endswith(SECRET_SUFFIXES):
        return True
    if name == '.env' or (name.startswith('.env.') and not name.endswith(ENV_OK_SUFFIXES)):
        return True
    return False
