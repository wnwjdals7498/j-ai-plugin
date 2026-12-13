"""agy·여러 Claude 계정(필요하면 Codex·opencode)에 스킬 링크와 세션 시작 안내를 등록한다. 옛 herdr-crew 해제는 따로 지시할 때만 한다.

사용: hflow install-hosts [--apply] [--host claude|codex|agy|opencode]... [--python 경로] [--plugin-root 폴더] [--legacy-only | --remove]

- 기본은 dry-run이다. 바꿀 내용만 출력하고 아무것도 쓰지 않는다. `--apply`가 있어야 바꾼다.
- 설치 대상 기본값은 Claude 계정(`local.json`까지 반영)과 agy다. Claude·Codex 마켓플레이스로 플러그인을 설치한 호스트는 훅이
  이미 있으므로 대상에서 뺀다(중복 훅 방지). Codex가 필요하면 `--host codex`, opencode는 `--host opencode`.
- `hflow crew agents disable`로 끈 Claude 계정에는 설치·갱신하지 않고 이유를 적는다. 옛 것을 지우는 동작(`--legacy-only`)은 그대로 한다.
  `agents.json`이 깨져 있으면 STOP한다.
- opencode는 세션 시작 훅이 없어 `<설정 폴더>/plugins/herdr-flow.js`를 만든다(`hooks/opencode_plugin.js`). 설정 JSON은 고치지 않는다.
- `--remove --host opencode`는 이 명령이 만든 opencode 스킬 링크와 플러그인 파일만 지운다(다른 호스트의 제거는 없다). 링크는
  이 플러그인 폴더나 플러그인 파일에 적힌 폴더의 스킬을 가리킬 때만 지우고, 스킬 폴더를 다른 호스트와 함께 쓰면 지우지 않는다.
- **agy는 링크(junction)로 건 스킬 폴더를 읽지 않아** 스킬을 복사한다. 복사본에는 표지 파일(`.herdr-flow-copy.json`: 파일별
  sha256)을 남기고 다음 설치 때 갱신한다. 표지가 없는 같은 이름 폴더나 손댄 복사본이 있으면 STOP한다. 예전 설치가 만든
  링크는 링크만 지우고 복사본으로 바꾼다(링크 대상은 그대로). agy 스킬 폴더가 다른 호스트의 스킬 폴더와 같은 곳이면 그 호스트의
  링크를 지키려고 복사하지 않고 알린다.
- `--plugin-root`는 스킬과 `session_start.py`를 가져올 플러그인 폴더다(기본: 이 코드가 있는 폴더).
- **설치는 옛 herdr-crew를 건드리지 않는다.** `--legacy-only`를 주면 새로 설치하지 않고 옛 herdr-crew의 스킬 링크(`herdr-crew`,
  `herdr-crew-claude|codex|agy`)와 세션 시작 훅만 해제한다(`--host`가 없으면 설치된 모든 호스트). 링크는 링크 자체만 지운다. 링크가 가리키는 원본 폴더는 지우지 않는다. 링크가 아닌 실제 폴더는 건드리지 않고 알린다.
- 훅 명령은 기록하기 전에 이 컴퓨터의 셸(Windows: Git Bash·cmd·PowerShell, 그 밖: sh)로 실제로 실행해 확인한다. 하나라도
  실패하면 아무것도 바꾸지 않고 STOP한다.
- 바꾸는 설정 파일은 먼저 `<파일>.bak-<시각>-herdr-flow`로 백업한다.
- 모든 대상의 링크·설정 파일·쓰기 가능 여부를 먼저 검사해 하나라도 걸리면 아무것도 바꾸지 않고 STOP한다.
- Windows: 심볼릭 링크 권한이 없으면 디렉터리 연결(junction)을 쓴다.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time

from . import agent_settings, models, proc
from .util import WINDOWS, expand

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
HOOK_SCRIPT = PLUGIN_ROOT / 'hooks' / 'session_start.py'
OPENCODE_TEMPLATE = PLUGIN_ROOT / 'hooks' / 'opencode_plugin.js'
OPENCODE_MARK = 'herdr-flow:opencode-plugin'  # 이 표지가 있는 파일만 덮어쓰거나 지운다
SKILL_NAMES = ('herdr-flow-main', 'herdr-flow-sub')
LEGACY_LINKS = ('herdr-crew', 'herdr-crew-claude', 'herdr-crew-codex', 'herdr-crew-agy')
HOST_CHOICES = ('claude', 'codex', 'agy', 'opencode')
DEFAULT_HOSTS = ('claude', 'agy')
COPY_HOSTS = ('agy',)  # 링크로 건 스킬 폴더를 읽지 않는 호스트
COPY_MARK = '.herdr-flow-copy.json'
OWN_HOOK_ARG = '--herdr-flow'  # 스크립트 경로에 herdr-flow가 없을 때 우리 훅임을 남기는 인자(session_start.py는 무시한다)
NEW_HOOK_RE = re.compile(r'herdr-flow.*session_start\.py|session_start\.py.*\s--herdr-flow(?=$|\s)')
LEGACY_HOOK_RE = re.compile(
    r'(?:^|[\s"\'/\\])'
    r'(?:herdr-crew|herdr-crew-core|herdr-crew-(?:claude|codex|agy)[/\\]core)'
    r'[/\\]hooks[/\\]session-start\.(?:py|sh)'
    r'(?=$|[\s"\'])'
)


class Stop(Exception):
    pass


def is_legacy_hook_cmd(cmd):
    return isinstance(cmd, str) and bool(LEGACY_HOOK_RE.search(cmd))


def is_new_hook_cmd(cmd):
    return isinstance(cmd, str) and bool(NEW_HOOK_RE.search(cmd))


# 따옴표 없이 bash·cmd·PowerShell이 같은 뜻으로 읽는 단어(`~`는 8.3 짧은 이름 때문에 단어 중간에만)
PLAIN_WORD = re.compile(r'[\w./:+-][\w./:+~-]*')
VERIFY_TIMEOUT = 60


def _short_path(path):
    """Windows 8.3 짧은 경로. 없는 경로이거나 볼륨에서 짧은 이름이 꺼져 있으면 None."""
    try:
        import ctypes
        buffer = ctypes.create_unicode_buffer(1024)
        length = ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, len(buffer))
    except (AttributeError, OSError):
        return None
    return buffer.value if 0 < length < len(buffer) else None


def _command_word(python):
    """명령 자리의 단어. PowerShell은 따옴표로 시작하는 명령을 실행하지 않으므로 따옴표 없이 적을 수 있어야 한다."""
    text = python.replace('\\', '/')
    if not PLAIN_WORD.fullmatch(text):
        text = (_short_path(python) or python).replace('\\', '/')
    if not PLAIN_WORD.fullmatch(text):
        raise Stop(f'Python 경로를 모든 셸에서 쓸 수 있게 적을 수 없다(공백·특수 문자): {python}. --python으로 공백 없는 경로를 준다')
    return text


def _argument(text):
    if PLAIN_WORD.fullmatch(text):
        return text
    if any(c in text for c in '"$`%!'):
        raise Stop(f'셸마다 다르게 읽는 글자가 든 경로다: {text}')
    return f'"{text}"'


def hook_cmd(python, host, script=None):
    script = script or HOOK_SCRIPT
    if not WINDOWS:
        cmd = shlex.join([python, str(script), host])
    else:
        cmd = ' '.join([_command_word(python), _argument(script.as_posix()), host])
    return cmd if NEW_HOOK_RE.search(cmd) else f'{cmd} {OWN_HOOK_ARG}'


def own_hook_matcher(script):
    """설치할 때 같은 훅으로 볼 명령인지: herdr-flow 표지가 있거나 지금 설치하는 스크립트를 실행한다."""
    text = script.as_posix()
    return lambda cmd: isinstance(cmd, str) and (is_new_hook_cmd(cmd) or text in cmd.replace('\\', '/'))


def plugin_file_root(path):
    """우리가 만든 opencode 플러그인 파일에 적힌 플러그인 폴더. 없으면 None."""
    if not is_own_plugin(path):
        return None
    found = re.search(r'^const SCRIPT = (".*")\r?$', path.read_text(encoding='utf-8'), re.M)
    try:
        return Path(json.loads(found.group(1))).parent.parent if found else None
    except ValueError:
        return None


def _git_bash():
    """Claude Code가 Windows에서 훅을 실행하는 Git Bash. WSL의 System32\\bash.exe는 쓰지 않는다."""
    candidates = [os.environ.get('CLAUDE_CODE_GIT_BASH_PATH')]
    for folder in os.environ.get('PATH', '').split(os.pathsep):
        if folder and os.path.isfile(os.path.join(folder, 'git.exe')):
            candidates.append(os.path.join(folder, '..', 'bin', 'bash.exe'))
            candidates.append(os.path.join(folder, '..', '..', 'bin', 'bash.exe'))
    for base, tail in (('ProgramFiles', 'Git'), ('LOCALAPPDATA', os.path.join('Programs', 'Git'))):
        if os.environ.get(base):
            candidates.append(os.path.join(os.environ[base], tail, 'bin', 'bash.exe'))
    return next((c for c in candidates if c and os.path.isfile(c)), None)


def _shell_runs(cmd):
    """이 컴퓨터의 셸마다 `cmd`를 실행하는 subprocess 인자: [(셸 이름, args, shell)]."""
    if not WINDOWS:
        return [('sh', ['/bin/sh', '-c', cmd], False)]
    runs = [('cmd', cmd, True)]
    bash = _git_bash()
    if bash:
        runs.append(('Git Bash', [bash, '-c', cmd], False))
    powershell = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
    if os.path.isfile(powershell):
        runs.append(('PowerShell', [powershell, '-NoProfile', '-NonInteractive', '-Command', cmd], False))
    return runs


def _verify_run(args, shell, where, cmd):
    """서브 세션 환경으로 실제로 실행해 안내 문구가 나오는지 본다. 실패하면 Stop."""
    env = {k: v for k, v in os.environ.items() if not k.startswith('HFLOW_')}
    env.update(HERDR_ENV='1', HERDR_CREW_ROLE='sub')
    try:
        result = proc.run(args, shell=shell, capture_output=True, env=env, stdin=subprocess.DEVNULL,
                          timeout=VERIFY_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Stop(f'훅 명령을 {where}에서 실행하지 못했다: {cmd} ({exc})') from exc
    if result.returncode != 0 or b'[herdr-flow]' not in result.stdout:
        detail = result.stderr.decode('utf-8', 'replace').strip()[:300]
        raise Stop(f'훅 명령이 {where}에서 동작하지 않는다(종료 코드 {result.returncode}): {cmd} {detail}')


def verify_hook_cmd(cmd):
    """설정 파일에 적을 훅 명령을 이 컴퓨터의 셸마다 실행해 본다."""
    for name, args, shell in _shell_runs(cmd):
        _verify_run(args, shell, name, cmd)


def opencode_plugin_text(python, script=None):
    """opencode 플러그인 파일 내용. 플러그인은 셸 없이 `python session_start.py opencode`를 실행한다."""
    text = OPENCODE_TEMPLATE.read_text(encoding='utf-8')
    return (text.replace('__HFLOW_PYTHON__', json.dumps(Path(python).as_posix()))
            .replace('__HFLOW_SCRIPT__', json.dumps((script or HOOK_SCRIPT).as_posix())))


def is_own_plugin(path):
    try:
        return path.is_file() and OPENCODE_MARK in path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError):
        return False


class Installer:
    def __init__(self, apply=False, hosts=DEFAULT_HOSTS, python=None, install=True, legacy=False, remove=False,
                 plugin_root=None):
        self.apply = apply
        self.hosts = tuple(hosts)
        self.python = python or sys.executable
        self.install = install
        self.legacy = legacy
        self.remove = remove
        self.root = Path(plugin_root).expanduser().resolve() if plugin_root else PLUGIN_ROOT
        self.hook_script = self.root / 'hooks' / 'session_start.py' if plugin_root else HOOK_SCRIPT
        self.ts = time.strftime('%Y%m%d-%H%M%S')
        self.home = Path.home()
        self.verified = set()

    def say(self, *parts):
        print(('' if self.apply else '[dry-run] ') + ' '.join(str(p) for p in parts), flush=True)

    # ---- 파일·권한 ----
    def backup(self, path):
        if not path.exists():
            return
        dest = path.with_name(path.name + f'.bak-{self.ts}-herdr-flow')
        n = 1
        while dest.exists():
            dest = path.with_name(path.name + f'.bak-{self.ts}-{n}-herdr-flow')
            n += 1
        if self.apply:
            shutil.copy2(path, dest)
        self.say('backup', dest)

    @staticmethod
    def load(path, default):
        if path.exists():
            try:
                raw = path.read_text(encoding='utf-8')
            except (OSError, UnicodeDecodeError) as exc:
                raise Stop(f'설정 파일 읽기 실패 {path}: {exc}') from exc
            if raw.strip():
                try:
                    data = json.loads(raw)
                except ValueError as exc:
                    raise Stop(f'설정 JSON 오류 {path}: {exc}') from exc
                if not isinstance(data, dict):
                    raise Stop(f'설정 파일 최상위가 JSON 객체가 아님 {path}')
                return data
        return json.loads(json.dumps(default))

    def save(self, path, data):
        if not self.apply:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')

    @staticmethod
    def nearest_existing(path):
        cur = Path(path)
        while not cur.exists():
            if cur.parent == cur:
                break
            cur = cur.parent
        return cur

    def check_dir_writable(self, path):
        cur = self.nearest_existing(path)
        if not cur.is_dir():
            raise Stop(f'디렉터리가 아님 {cur}')
        if not os.access(cur, os.W_OK):
            raise Stop(f'쓰기 권한 없음 {cur}')

    def check_file_writable(self, path):
        self.check_dir_writable(path.parent)
        if path.exists():
            if not path.is_file():
                raise Stop(f'파일이 아님 {path}')
            if not os.access(path, os.W_OK):
                raise Stop(f'쓰기 권한 없음 {path}')
            try:  # os.access는 Windows 읽기 전용 속성을 놓치므로 실제로 열어 본다
                with open(path, 'r+b'):
                    pass
            except OSError as exc:
                raise Stop(f'쓰기 권한 없음 {path}: {exc}') from exc

    # ---- 링크 ----
    @staticmethod
    def same(a, b):
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))

    @staticmethod
    def is_link(path):
        if os.path.islink(path):
            return True
        isjunction = getattr(os.path, 'isjunction', None)
        if isjunction and isjunction(path):
            return True
        if WINDOWS:
            try:
                st = os.lstat(path)
            except OSError:
                return False
            tag = getattr(st, 'st_reparse_tag', 0)
            if tag and tag == getattr(stat, 'IO_REPARSE_TAG_MOUNT_POINT', -1):
                return True
        return False

    @staticmethod
    def path_basename(raw):
        cleaned = str(raw).rstrip('/\\')
        return re.split(r'[\\/]', cleaned)[-1] if cleaned else ''

    @staticmethod
    def remove_link(path):
        try:
            os.unlink(path)
        except PermissionError:
            if not WINDOWS:
                raise
            os.rmdir(path)  # junction은 rmdir로 링크만 지운다

    def make_dir_link(self, dst, src):
        try:
            os.symlink(src, dst, target_is_directory=True)
            return 'symlink'
        except OSError:
            if not WINDOWS:
                raise
        done = proc.run(['cmd', '/c', 'mklink', '/J', str(dst), str(src)],
                              capture_output=True, text=True, errors='replace', check=False)
        if done.returncode or not self.same(dst, src):
            raise Stop(f'junction 생성 실패 {dst}: {done.stdout.strip()} {done.stderr.strip()}')
        return 'junction'

    def plan_new_links(self, skills_dir):
        plans = []
        for name in SKILL_NAMES:
            dst, src = skills_dir / name, self.root / 'skills' / name
            if os.path.lexists(dst):
                if not self.same(dst, src):
                    raise Stop(f'다른 대상이 이미 있음 {dst} -> {os.path.realpath(dst)}')
                plans.append({'dst': dst, 'src': src, 'action': 'ok'})
            else:
                self.check_dir_writable(skills_dir)
                plans.append({'dst': dst, 'src': src, 'action': 'create'})
        return plans

    # ---- 복사(링크를 읽지 않는 호스트) ----
    def tree_hashes(self, folder):
        """{상대 경로: sha256}. 표지 파일은 뺀다. 안에 링크·junction이 있으면 None."""
        found, pending = {}, [Path(folder)]
        while pending:
            with os.scandir(pending.pop()) as scan:
                entries = list(scan)
            for entry in entries:
                if entry.name == '__pycache__':
                    continue
                if self.is_link(entry.path):
                    return None
                path = Path(entry.path)
                if entry.is_dir():
                    pending.append(path)
                elif path != Path(folder) / COPY_MARK:
                    found[path.relative_to(folder).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        return found

    @staticmethod
    def copy_record(folder):
        """복사본 표지에 적힌 {상대 경로: sha256}. 우리가 만든 복사본이 아니면 None."""
        try:
            files = json.loads((folder / COPY_MARK).read_text(encoding='utf-8'))['files']
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return files if isinstance(files, dict) else None

    def is_skill_link(self, path, name, src):
        """`path`가 herdr-flow 스킬(`…/skills/<name>`)을 가리키는 링크인지."""
        if self.same(path, src):
            return True
        try:
            parts = re.split(r'[\\/]', os.readlink(path).rstrip('/\\'))
        except OSError:
            return False
        return [os.path.normcase(p) for p in parts[-2:]] == [os.path.normcase(p) for p in ('skills', name)]

    def copy_action(self, dst, name, src, wanted):
        """`create`·`replace-link`·`update`·`ok`. 사용자의 것을 덮어쓰게 되면 Stop."""
        if not os.path.lexists(dst):
            return 'create'
        if self.is_link(dst):
            if not self.is_skill_link(dst, name, src):
                raise Stop(f'다른 대상이 이미 있음 {dst} -> {os.path.realpath(dst)}')
            return 'replace-link'
        recorded = self.copy_record(dst) if dst.is_dir() else None
        if recorded is None:
            raise Stop(f'herdr-flow가 만든 복사본이 아닌 것이 이미 있음 {dst}')
        current = self.tree_hashes(dst)
        if current != recorded and current != wanted:
            raise Stop(f'복사본이 바뀌어 있어 덮어쓰지 않는다. 옮기거나 지운 뒤 다시 실행: {dst}')
        return 'ok' if current == wanted == recorded else 'update'

    def plan_copies(self, skills_dir):
        plans = []
        for name in SKILL_NAMES:
            dst, src = skills_dir / name, self.root / 'skills' / name
            wanted = self.tree_hashes(src)
            if not wanted:
                raise Stop(f'복사할 수 없는 스킬 폴더(비었거나 링크가 들어 있음) {src}')
            action = self.copy_action(dst, name, src, wanted)
            if action != 'ok':
                self.check_dir_writable(skills_dir)
            plans.append({'dst': dst, 'src': src, 'name': name, 'files': wanted, 'action': action})
        return plans

    def apply_copy(self, plan):
        dst, src = plan['dst'], plan['src']
        if plan['action'] == 'ok':
            self.say('copy ok', dst)
            return
        if not self.apply:
            self.say('copy ' + plan['action'], dst, '<-', src)
            return
        dst.parent.mkdir(parents=True, exist_ok=True)
        # 스킬 폴더 밖에서 다 만든 뒤 옮긴다(반쯤 만든 폴더가 스킬로 읽히지 않게). 스킬 폴더가 링크여도 같은 볼륨에 만든다.
        staging = Path(tempfile.mkdtemp(prefix='.herdr-flow-staging-', dir=Path(os.path.realpath(dst.parent)).parent))
        try:
            staged = staging / plan['name']
            shutil.copytree(src, staged, ignore=shutil.ignore_patterns('__pycache__'), copy_function=shutil.copyfile)
            (staged / COPY_MARK).write_text(json.dumps({'source': src.as_posix(), 'files': plan['files']}, indent=2) + '\n',
                                            encoding='utf-8')
            action = self.copy_action(dst, plan['name'], src, plan['files'])  # 계획 뒤에 바뀌었을 수 있다
            if action == 'replace-link':
                self.remove_link(dst)  # 링크만 지운다. 대상 폴더는 건드리지 않는다
                shutil.move(str(staged), str(dst))
            elif os.path.lexists(dst):
                self.swap_copy(staged, dst, staging / 'old')  # 표지가 있고 손대지 않은(링크도 없는) 우리 복사본
            else:
                shutil.move(str(staged), str(dst))
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        self.say('copied', f"({plan['action']})", dst, '<-', src)

    @staticmethod
    def swap_copy(staged, dst, old):
        """옛 복사본을 통째로 옮긴 뒤 새것을 놓는다. 안의 파일이 열려 있으면 아무것도 지우지 않고 멈춘다."""
        try:
            os.rename(dst, old)
        except OSError as exc:
            raise Stop(f'옛 복사본을 옮기지 못했다. 안의 파일을 연 프로그램을 닫고 다시 실행: {dst} ({exc})') from exc
        try:
            shutil.move(str(staged), str(dst))
        except BaseException:
            os.rename(old, dst)
            raise

    def shared_skills_dir(self, skills_dir, host, targets):
        """`skills_dir`가 다른 호스트의 스킬 폴더와 같은 곳이면 그 호스트 이름. 아니면 None."""
        others = [(t['host'], t['skills']) for t in targets if 'host' in t]
        others += [('claude', self.home / '.claude' / 'skills'), ('codex', self.home / '.codex' / 'skills'),
                   ('agy', self.home / '.gemini' / 'config' / 'skills'), ('opencode', self.opencode_dir() / 'skills')]
        return next((name for name, folder in others if name != host and self.same(skills_dir, folder)), None)

    def is_our_copy(self, path):
        return not self.is_link(path) and path.is_dir() and self.copy_record(path) is not None

    def plan_unlinks(self, skills_dir, names, prefix=''):
        """지울 링크를 찾는다. (제거할 링크, 알릴 말) 목록. 링크가 아니거나 대상 이름이 다르면 건드리지 않는다."""
        remove, notes = [], []
        for name in names:
            path = skills_dir / name
            if not os.path.lexists(path):
                continue
            if not self.is_link(path):
                notes.append(f'{prefix}링크가 아니라 건드리지 않음 {path}')
                continue
            try:
                target = os.readlink(path)
            except OSError as exc:
                notes.append(f'링크 대상을 읽을 수 없어 건드리지 않음 {path}: {exc}')
                continue
            if os.path.normcase(self.path_basename(target)) != os.path.normcase(name):
                notes.append(f'링크 대상 이름이 달라 건드리지 않음 {path} -> {target}')
                continue
            self.check_dir_writable(skills_dir)
            remove.append((path, target))
        return remove, notes

    # ---- opencode 플러그인 파일 ----
    def plan_opencode_plugin(self, path):
        content = opencode_plugin_text(self.python, self.hook_script)
        state = 'added'
        if os.path.lexists(path):
            if not is_own_plugin(path):
                raise Stop(f'herdr-flow가 만든 파일이 아닌 것이 이미 있음 {path}')
            state = 'ok' if path.read_text(encoding='utf-8') == content else 'updated'
        if state != 'ok':
            self.check_file_writable(path)
        return {'path': path, 'content': content, 'state': state}

    def apply_opencode_plugin(self, plan):
        path = plan['path']
        if plan['state'] != 'ok':
            self.backup(path)
            if self.apply:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(plan['content'], encoding='utf-8')
        self.say('plugin ' + plan['state'], path)

    def apply_plugin_removal(self, path):
        self.backup(path)
        if self.apply:
            path.unlink()
        self.say('plugin removed' if self.apply else 'plugin remove', path)

    # ---- 훅 ----
    @staticmethod
    def strip_nested(starts, matcher):
        """중첩 형식(claude·codex)에서 matcher에 맞는 훅을 뺀다. 빈 항목은 지운다. 뺀 개수를 돌려준다."""
        removed = 0
        for entry in list(starts):
            hooks = entry.get('hooks') if isinstance(entry, dict) else None
            if not isinstance(hooks, list):
                continue
            kept = [h for h in hooks if not (isinstance(h, dict) and matcher(h.get('command')))]
            if len(kept) != len(hooks):
                removed += len(hooks) - len(kept)
                if kept:
                    entry['hooks'] = kept
                else:
                    starts.remove(entry)
        return removed

    @classmethod
    def sync_nested(cls, starts, cmd, new_entry, ours):
        """우리 훅은 하나만 남기고 `cmd`로 맞춘다. 예전 실행이 늘려 놓은 중복은 뺀다."""
        seen = []

        def duplicate(command):
            if not ours(command):
                return False
            seen.append(command)
            return len(seen) > 1

        changed = bool(cls.strip_nested(starts, duplicate))
        if not seen:
            starts.append(new_entry)
            return 'added'
        for entry in starts:
            for hook in (entry.get('hooks') if isinstance(entry, dict) and isinstance(entry.get('hooks'), list) else []):
                if isinstance(hook, dict) and ours(hook.get('command')) and hook['command'] != cmd:
                    hook['command'] = cmd
                    changed = True
        return 'updated' if changed else 'ok'

    def plan_nested_hook(self, path, default, host, cmd, install, legacy):
        data = self.load(path, default)
        if 'hooks' in data and not isinstance(data['hooks'], dict):
            raise Stop(f'hooks 항목이 JSON 객체가 아님 {path}')
        hooks = data.setdefault('hooks', {})
        if 'SessionStart' in hooks and not isinstance(hooks['SessionStart'], list):
            raise Stop(f'SessionStart 항목이 배열이 아님 {path}')
        starts = hooks.setdefault('SessionStart', [])
        removed = self.strip_nested(starts, is_legacy_hook_cmd) if legacy else 0
        state = None
        if install:
            entry = {'hooks': [{'type': 'command', 'command': cmd, 'timeout': 5}]}
            if host == 'claude':
                entry = {'matcher': '^(startup|resume|clear|compact)$', **entry}
            state = self.sync_nested(starts, cmd, entry, own_hook_matcher(self.hook_script))
        return self.finish_hook_plan(path, data, state, removed, cmd)

    def plan_agy_hook(self, path, cmd, install, legacy):
        data = self.load(path, {})
        removed = 0
        if legacy and 'herdr-crew' in data:
            old = data['herdr-crew']
            if not isinstance(old, dict):
                raise Stop(f'herdr-crew 항목이 JSON 객체가 아님 {path}')
            starts = old.get('SessionStart')
            if starts is not None:
                if not isinstance(starts, list):
                    raise Stop(f'SessionStart 항목이 배열이 아님 {path}')
                kept = [h for h in starts if not (isinstance(h, dict) and is_legacy_hook_cmd(h.get('command')))]
                removed = len(starts) - len(kept)
                if removed:
                    if kept:
                        old['SessionStart'] = kept
                    else:
                        del old['SessionStart']
                    if not old:
                        del data['herdr-crew']
        state = None
        if install:
            entry = data.setdefault('herdr-flow', {})
            if not isinstance(entry, dict):
                raise Stop(f'herdr-flow 항목이 JSON 객체가 아님 {path}')
            starts = entry.setdefault('SessionStart', [])
            if not isinstance(starts, list):
                raise Stop(f'SessionStart 항목이 배열이 아님 {path}')
            new_hook = {'type': 'command', 'command': cmd, 'timeout': 5}
            ours = own_hook_matcher(self.hook_script)
            existing = [h for h in starts if isinstance(h, dict) and ours(h.get('command'))]
            if not existing:
                starts.append(new_hook)
                state = 'added'
            else:
                state = 'updated' if len(existing) > 1 or existing[0]['command'] != cmd else 'ok'
                existing[0]['command'] = cmd
                starts[:] = [h for h in starts if not any(h is extra for extra in existing[1:])]
        return self.finish_hook_plan(path, data, state, removed, cmd)

    def finish_hook_plan(self, path, data, state, removed, cmd):
        changed = state in ('added', 'updated') or removed
        if changed:
            self.check_file_writable(path)
        return {'path': path, 'data': data, 'state': state, 'removed': removed, 'cmd': cmd, 'changed': bool(changed)}

    def apply_hook(self, plan):
        path = plan['path']
        if plan['state'] == 'ok' and not plan['removed']:
            self.say('hook ok', path)
            return
        if plan['changed']:
            self.backup(path)
            self.save(path, plan['data'])
        if plan['state'] in ('added', 'updated'):
            self.say('hook ' + plan['state'], path, '->', plan['cmd'])
        elif plan['state'] == 'ok':
            self.say('hook ok', path)
        if plan['removed']:
            self.say('old hook removed', path, f"({plan['removed']})")

    # ---- 계획 ----
    def targets(self):
        """(이름, 호스트, 스킬 폴더, 설정 파일 경로, 기본 JSON) 목록. 설치된 도구만."""
        found, claude = [], []  # claude: 설정 폴더가 같은 계정을 한 대상으로 묶는다
        tiers = models.load_tiers()
        for agent, config in models.claude_agents(tiers).items():
            exe_name = models.launch_spec(config)[1][0]
            if not config.get('config_dir') or not shutil.which(exe_name):
                found.append({'note': f'{agent}: 실행 파일 없음, 건너뜀 {exe_name}'})
                continue
            folder = expand(config['config_dir'])
            if not folder.is_dir():
                found.append({'note': f'{agent}: 설정 폴더 없음, 건너뜀 {folder}'})
                continue
            known = next((t for t in claude if self.same(folder, t['folder'])), None)
            if known:
                known['agents'].append(agent)
                continue
            claude.append({'label': f'{agent}: 설정 폴더 {folder}', 'host': 'claude', 'skills': folder / 'skills',
                           'settings': folder / 'settings.json', 'default': {}, 'folder': folder, 'agents': [agent]})
            found.append(claude[-1])
        if shutil.which('codex'):
            found.append({'label': 'codex', 'host': 'codex', 'skills': self.home / '.codex' / 'skills',
                          'settings': self.home / '.codex' / 'hooks.json', 'default': {'hooks': {}}})
        else:
            found.append({'note': 'codex 없음, 건너뜀'})
        if shutil.which('agy'):
            found.append({'label': 'agy', 'host': 'agy', 'skills': self.home / '.gemini' / 'config' / 'skills',
                          'settings': self.home / '.gemini' / 'config' / 'hooks.json', 'default': {}})
        else:
            found.append({'note': 'agy 없음, 건너뜀'})
        if 'opencode' in self.hosts:
            # 제거는 opencode를 먼저 지운 뒤에도 할 수 있어야 한다.
            if self.remove or shutil.which('opencode'):
                folder = self.opencode_dir()
                found.append({'label': f'opencode: 설정 폴더 {folder}', 'host': 'opencode', 'skills': folder / 'skills',
                              'settings': folder / 'plugins' / 'herdr-flow.js', 'default': {}})
            else:
                found.append({'note': 'opencode 없음, 건너뜀'})
        return found

    def opencode_dir(self):
        """OpenCode 1·2의 전역 설정 폴더. Windows에서도 `~/.config`를 쓴다."""
        base = os.environ.get('XDG_CONFIG_HOME')
        return (Path(base) if base else self.home / '.config') / 'opencode'

    def plan(self):
        actions = []
        targets = self.targets()
        disabled = None
        for target in targets:
            if 'note' in target:
                if not self.remove or 'opencode' in target['note']:
                    actions.append({'kind': 'note', 'parts': (target['note'],)})
                continue
            if target['host'] not in self.hosts:
                if self.install:
                    self.note_leftovers(actions, target)
                continue
            if self.install and target['host'] == 'claude':
                if disabled is None:
                    disabled = agent_settings.disabled_agents()  # 깨진 파일은 ValueError -> STOP
                # 같은 설정 폴더를 켜 둔 계정도 쓰면 설치한다.
                if all(agent in disabled for agent in target['agents']):
                    names = ' '.join(target['agents'])
                    actions.append({'kind': 'note', 'parts': (
                        f"{target['label']}: 꺼 둔 에이전트라 설치·갱신을 건너뜀(켜기: `hflow crew agents enable {names}`)",)})
                    continue
            action = {'kind': 'target', 'label': target['label'], 'links': [], 'legacy_links': [], 'notes': [], 'hook': None,
                      'copies': [], 'plugin': None, 'plugin_removal': None, 'removed_links': []}
            if self.remove:
                self.plan_removal(action, target, targets)
                actions.append(action)
                continue
            if self.install:
                if target['host'] in COPY_HOSTS:
                    shared = self.shared_skills_dir(target['skills'], target['host'], targets)
                    found = [target['skills'] / name for name in SKILL_NAMES if os.path.lexists(target['skills'] / name)]
                    if shared and not (found and all(self.is_our_copy(path) for path in found)):
                        action['notes'].append(
                            f"{target['host']} 스킬 폴더가 {shared} 스킬 폴더와 같은 곳이다. 그 호스트의 링크를 지키려고 복사하지 않는다. "
                            f"{target['host']}는 링크를 읽지 않으므로 스킬 폴더를 따로 두고 다시 실행: {target['skills']}")
                    else:
                        action['copies'] = self.plan_copies(target['skills'])
                else:
                    action['links'] = self.plan_new_links(target['skills'])
            if self.legacy:
                action['legacy_links'], notes = self.plan_unlinks(target['skills'], LEGACY_LINKS, '옛 이름이지만 ')
                action['notes'] += notes
            if target['host'] == 'opencode':
                if self.install:
                    _verify_run([self.python, str(self.hook_script), 'opencode'], False, 'opencode 플러그인 방식',
                                f'{self.python} {self.hook_script} opencode')
                    action['plugin'] = self.plan_opencode_plugin(target['settings'])
            else:
                cmd = hook_cmd(self.python, target['host'], self.hook_script) if self.install else ''
                if self.install and cmd not in self.verified:
                    verify_hook_cmd(cmd)
                    self.verified.add(cmd)
                if target['host'] == 'agy':
                    action['hook'] = self.plan_agy_hook(target['settings'], cmd, self.install, self.legacy)
                else:
                    action['hook'] = self.plan_nested_hook(target['settings'], target['default'], target['host'], cmd,
                                                           self.install, self.legacy)
            actions.append(action)
            if self.install:
                self.note_leftovers(actions, target)
                if target['host'] == 'opencode':
                    actions.append({'kind': 'note', 'parts': (
                        '주의: OpenCode 2의 공유 백그라운드 서비스에서는 안내를 넣지 않는다. herdr 패널에서는 `opencode --standalone`으로 띄운다',)})
        return actions

    def plan_removal(self, action, target, targets):
        """이 명령이 만든 것만 고른다: 스킬 링크는 우리 플러그인 폴더를 가리킬 때만, 스킬 폴더를 함께 쓰면 지우지 않는다."""
        skills_dir, path = target['skills'], target['settings']
        roots = [r for r in (self.root, plugin_file_root(path)) if r]
        shared = self.shared_skills_dir(skills_dir, target['host'], targets)
        links, action['notes'] = self.plan_unlinks(skills_dir, SKILL_NAMES)
        for link, pointed in links:
            if shared:
                action['notes'].append(f'{shared}와 함께 쓰는 스킬 폴더라 지우지 않음 {link}')
            elif not any(self.same(link, root / 'skills' / link.name) for root in roots):
                action['notes'].append(f'이 명령이 만든 링크가 아니라 건드리지 않음 {link} -> {pointed}')
            else:
                action['removed_links'].append((link, pointed))
        if not os.path.lexists(path):
            return
        if is_own_plugin(path):
            self.check_file_writable(path)
            action['plugin_removal'] = path
        else:
            action['notes'].append(f'herdr-flow가 만든 파일이 아니라 건드리지 않음 {path}')

    def note_leftovers(self, actions, target):
        """설치할 때 옛 herdr-crew가 남아 있으면 알리기만 한다(세션 시작 지시가 둘 다 들어간다)."""
        left = [name for name in LEGACY_LINKS if os.path.lexists(target['skills'] / name)]
        try:
            text = target['settings'].read_text(encoding='utf-8') if target['settings'].is_file() else ''
        except (OSError, UnicodeDecodeError):
            text = ''
        if left or re.search(r'herdr-crew[^"\n]*session-start\.(?:py|sh)', text):
            actions.append({'kind': 'note', 'parts': (
                f"주의: 옛 herdr-crew가 남아 있다({target['label']}). 그대로 두었다. 해제는 `hflow install-hosts --legacy-only`",)})

    def check_root(self):
        missing = [str(p) for p in [self.hook_script, *(self.root / 'skills' / n / 'SKILL.md' for n in SKILL_NAMES)]
                   if not p.is_file()]
        if missing:
            raise Stop(f'--plugin-root가 herdr-flow 플러그인 폴더가 아니다. 없는 파일: {missing[0]}')

    def resolve_python(self):
        """Windows에서 맨이름·상대 경로를 절대 경로로 바꾼다. 그대로 적으면 훅을 실행하는 셸이 작업 폴더의 파일을 먼저 집는다."""
        if not WINDOWS:
            return
        if os.path.dirname(self.python):
            self.python = os.path.abspath(self.python)
            return
        found = proc.which(self.python)
        if not found:
            raise Stop(f'PATH에 없는 Python이다: {self.python}')
        self.python = found

    def run(self):
        if self.install:
            self.check_root()
            self.resolve_python()
        # 1단계(사전 검사): 어떤 링크·파일도 바꾸기 전에 모든 대상을 검사한다.
        actions = self.plan()
        # 2단계(적용): 새 링크 → 훅 → 옛 링크 순서. 새 것이 자리 잡은 뒤에 옛 것을 지운다.
        for action in actions:
            if action['kind'] == 'note':
                self.say(*action['parts'])
                continue
            self.say(action['label'])
            for link in action['links']:
                self.apply_new_link(link)
            for copy in action['copies']:
                self.apply_copy(copy)
            if action['hook']:
                self.apply_hook(action['hook'])
            if action['plugin']:
                self.apply_opencode_plugin(action['plugin'])
            for note in action['notes']:
                self.say('주의:', note)
            for path, target in action['legacy_links']:
                self.apply_unlink(path, target, 'old link')
            # 제거는 안내(플러그인)를 먼저 끄고 스킬 링크를 지운다.
            if action['plugin_removal']:
                self.apply_plugin_removal(action['plugin_removal'])
            for path, target in action['removed_links']:
                self.apply_unlink(path, target, 'link')
        if not self.apply:
            self.say('실제로 바꾸려면 --apply를 붙인다.')

    def apply_new_link(self, link):
        dst, src = link['dst'], link['src']
        if link['action'] == 'ok':
            self.say('link ok', dst)
        elif not self.apply:
            self.say('link create', dst, '->', src)
        elif os.path.lexists(dst):
            if not self.same(dst, src):
                raise Stop(f'다른 대상이 이미 있음 {dst} -> {os.path.realpath(dst)}')
            self.say('link ok', dst)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            kind = self.make_dir_link(dst, src)
            self.say('link created', f'({kind})', dst, '->', src)

    def apply_unlink(self, path, target, what):
        if not self.apply:
            self.say(what + ' remove', path, '->', target)
        elif os.path.lexists(path):
            self.remove_link(path)
            self.say(what + ' removed', path, '->', target, '(원본 폴더는 그대로)')


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(prog='hflow install-hosts', description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--apply', action='store_true', help='실제로 바꾼다(없으면 dry-run)')
    parser.add_argument('--host', action='append', choices=HOST_CHOICES, help='설치할 호스트(여러 번 가능). 기본: claude, agy')
    parser.add_argument('--remove', action='store_true', help='설치한 스킬 링크·플러그인을 제거한다(--host opencode만)')
    parser.add_argument('--python', help='훅이 쓸 Python 실행 파일(기본: 지금 실행 중인 것)')
    parser.add_argument('--plugin-root', help='스킬·훅을 가져올 플러그인 폴더(기본: 이 코드가 있는 폴더)')
    parser.add_argument('--legacy-only', action='store_true',
                        help='새로 설치하지 않고 옛 herdr-crew 링크·훅만 해제한다(--host가 없으면 모든 호스트)')
    args = parser.parse_args(argv)
    if args.remove and (args.legacy_only or set(args.host or ()) != {'opencode'}):
        print('STOP: --remove는 `--host opencode`만 지원한다(--legacy-only와 함께 쓰지 않는다)', flush=True)
        return 2
    hosts = args.host or (HOST_CHOICES if args.legacy_only else DEFAULT_HOSTS)
    installer = Installer(args.apply, hosts, args.python, install=not (args.legacy_only or args.remove),
                          legacy=args.legacy_only, remove=args.remove, plugin_root=args.plugin_root)
    try:
        installer.run()
    except (Stop, ValueError, OSError) as exc:
        print('STOP:', exc, flush=True)
        return 2
    return 0
