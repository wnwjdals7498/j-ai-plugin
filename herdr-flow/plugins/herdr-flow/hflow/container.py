"""선택형 컨테이너(L0 샌드박스) 어댑터(설계서 6장). 기본은 꺼져 있다(`CONTAINER` 설정이 비어 있음).

**이 어댑터가 하는 일은 병합 관문의 `acceptance` 실행을 컨테이너에 가두는 것이다.** 후보 코드(서브가 쓴 `conftest.py`·`Makefile`·테스트)가
호스트에서 그대로 실행되는 것을 막는다. 컨테이너 규칙:
- 작업 폴더(worktree)만 읽기·쓰기로 마운트한다. 저장소 본체(`.herdr-flow` 큐·사용자 파일·홈·SSH 키·도커 소켓)는 마운트하지 않는다.
  git이 worktree의 `.git` 링크를 따라가도록 POSIX에서는 저장소의 `.git` 폴더만 같은 경로에 읽기 전용으로 마운트한다.
- 네트워크는 기본 차단(`--network none`). 다른 값은 사용자가 만든 네트워크 이름으로 보고 그대로 쓴다(호스트 단위 허용 목록은 이 어댑터가 강제하지 못한다).
- 비밀 값은 넣지 않는다: 호스트 환경 변수를 넘기지 않고 컨테이너에 줄 변수는 아래 `SAFE_ENV`뿐이다.
- 루트 파일시스템은 읽기 전용, 권한 전부 제거, `no-new-privileges`, CPU·메모리·프로세스 수 제한, 시간 제한은 `ACCEPTANCE_TIMEOUT`(넘으면 컨테이너를 강제로 지운다).
- 이미지는 내려받지 않는다(`--pull never`). 이미지는 사용자가 미리 준비해 `CONTAINER_IMAGE`로 알려 준다.

서브 세션을 컨테이너에서 띄우는 것은 **만들지 않았다**(이유는 `docs/decisions.md` 6단계와 `security.md`).
엄격 모드(`CONTAINER_STRICT=yes`, 기본)에서 런타임을 쓸 수 없으면 비격리로 내려가지 않고 관문을 보류한다(`SANDBOX_UNAVAILABLE`).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from pathlib import Path

from . import gitutil
from .params import CONTAINER_PATTERNS
from .merge_gate import AcceptanceResult, SandboxRefused, _kill_tree

RUNTIMES = ('docker', 'podman')
WORKDIR = '/work'
GIT_ROOT = '/repo-git'       # POSIX가 아닐 때(경로를 그대로 쓸 수 없을 때)의 읽기 전용 git 폴더 위치(참고용, 링크는 따라가지 못한다)
SAFE_ENV = (('HOME', '/tmp'), ('TMPDIR', '/tmp'), ('HFLOW_CONTAINER', '1'), ('PYTHONDONTWRITEBYTECODE', '1'))
RUNTIME_ERROR_CODE = 125     # `docker run`·`podman run` 자신의 실패(이미지 없음·데몬 오류) 종료 코드
CLIENT_ENV = ('PATH', 'PATHEXT', 'SYSTEMROOT', 'SYSTEMDRIVE', 'TEMP', 'TMP', 'TMPDIR', 'HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA',
              'XDG_RUNTIME_DIR', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'DBUS_SESSION_BUS_ADDRESS', 'DOCKER_HOST', 'DOCKER_CONTEXT',
              'DOCKER_CONFIG', 'CONTAINER_HOST', 'CONTAINER_CONNECTION', 'REGISTRY_AUTH_FILE')
OUTPUT_LIMIT = 200000


class ContainerError(ValueError):
    """설정이나 경로가 컨테이너 명령으로 만들 수 없는 값이다."""


# ---- 설정 ---------------------------------------------------------------------------------

class Settings:
    """`params`의 CONTAINER* 값. 값이 이상하면 명령을 만들기 전에 ContainerError."""

    def __init__(self, params):
        self.choice = params.get('CONTAINER', '')
        self.strict = params.get('CONTAINER_STRICT', 'yes') != 'no'
        self.image = params.get('CONTAINER_IMAGE', '')
        self.network = params.get('CONTAINER_NETWORK', 'none') or 'none'
        self.cpus = params.get('CONTAINER_CPUS', '2')
        self.memory = params.get('CONTAINER_MEMORY', '2g')
        self.pids = int(params.get('CONTAINER_PIDS', 512))

    @property
    def enabled(self):
        return bool(self.choice)

    def validate(self):
        for name, value in (('CONTAINER_IMAGE', self.image), ('CONTAINER_NETWORK', self.network),
                            ('CONTAINER_CPUS', self.cpus), ('CONTAINER_MEMORY', self.memory)):
            if value or name != 'CONTAINER_IMAGE':
                if not CONTAINER_PATTERNS[name].match(str(value)):
                    raise ContainerError('%s 값이 올바르지 않다: %r' % (name, value))
        return self


# ---- 런타임 탐지 --------------------------------------------------------------------------

class Runtime:
    def __init__(self, name, path):
        self.name = name
        self.path = path

    def __repr__(self):
        return 'Runtime(%s, %s)' % (self.name, self.path)


def find_runtime(choice, which=shutil.which):
    """`choice`(auto|docker|podman)에 맞는 런타임 실행 파일. 없으면 None."""
    names = RUNTIMES if choice == 'auto' else (choice,)
    for name in names:
        path = which(name)
        if path:
            return Runtime(name, path)
    return None


def probe(runtime, run=subprocess.run, timeout=30):
    """런타임이 실제로 응답하는가(데몬이 떠 있는가). (되는가, 사유)."""
    try:
        done = run([runtime.path, 'info'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, timeout=timeout,
                   env=client_env())
    except (OSError, subprocess.SubprocessError) as exc:
        return False, '%s info를 실행하지 못했다: %s' % (runtime.name, exc)
    if done.returncode != 0:
        tail = (done.stdout or b'').decode('utf-8', errors='replace').strip().splitlines()[-1:] or ['']
        return False, '%s info가 실패했다(코드 %s): %s' % (runtime.name, done.returncode, tail[0][:200])
    return True, ''


def client_env(env=None):
    """런타임 CLI 프로세스에 주는 환경: 접속에 필요한 것만. 호스트의 토큰·키 변수는 넘기지 않는다."""
    source = os.environ if env is None else env
    return {key: source[key] for key in CLIENT_ENV if key in source}


# ---- 명령 구성 ----------------------------------------------------------------------------

def _mount(source, target, readonly=False):
    text = str(source)
    if any(c in text for c in ',"\n\r\0'):
        raise ContainerError('마운트 경로에 쓸 수 없는 글자가 있다: %r' % text)
    return 'type=bind,source=%s,target=%s%s' % (text, target, ',readonly' if readonly else '')


def container_name():
    return 'hflow-acc-%s' % uuid.uuid4().hex[:12]


def run_argv(runtime, settings, worktree, command, name, git_dir=None, posix=None, uid=None):
    """`acceptance` 한 번을 가두는 `<런타임> run ...` 인자 목록.

    마운트: 작업 폴더만 읽기·쓰기(`/work`). `git_dir`(저장소의 `.git`)는 POSIX에서 같은 경로에 읽기 전용으로 붙인다.
    """
    settings.validate()
    if not settings.image:
        raise ContainerError('CONTAINER_IMAGE가 비어 있다')
    posix = (os.name != 'nt') if posix is None else posix
    argv = [runtime.path, 'run', '--rm', '--name', name,
            '--pull', 'never',
            '--network', settings.network,
            '--cpus', settings.cpus, '--memory', settings.memory, '--memory-swap', settings.memory,
            '--pids-limit', str(settings.pids),
            '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
            '--read-only', '--tmpfs', '/tmp:rw,nosuid,size=512m',
            '--mount', _mount(worktree, WORKDIR),
            '--workdir', WORKDIR]
    if git_dir and posix:
        argv += ['--mount', _mount(git_dir, str(git_dir), readonly=True)]
    if posix and runtime.name == 'docker':
        ids = uid if uid is not None else (os.getuid(), os.getgid())
        argv += ['--user', '%d:%d' % ids]
    for key, value in SAFE_ENV:
        argv += ['--env', '%s=%s' % (key, value)]
    argv += ['--entrypoint', '/bin/sh', settings.image, '-c', command]
    return argv


# ---- 실행기 -------------------------------------------------------------------------------

class ContainerRunner:
    """병합 관문의 `runner(command, cwd, timeout) -> AcceptanceResult`를 컨테이너로 바꿔 끼운 것."""

    def __init__(self, runtime, settings, popen=subprocess.Popen, run=subprocess.run, name_factory=container_name):
        self.runtime = runtime
        self.settings = settings
        self._popen = popen
        self._run = run
        self._name = name_factory

    def argv(self, command, cwd, name):
        git_dir = None
        try:
            found = gitutil.out(cwd, 'rev-parse', '--git-common-dir', check=False)
            if found:
                git_dir = Path(found if os.path.isabs(found) else os.path.join(str(cwd), found)).resolve()
        except Exception:  # noqa: BLE001 - git 정보가 없어도 컨테이너는 돈다(git 명령만 안 된다)
            git_dir = None
        return run_argv(self.runtime, self.settings, Path(cwd).resolve(), command, name, git_dir=git_dir)

    def __call__(self, command, cwd, timeout):
        name = self._name()
        try:
            argv = self.argv(command, cwd, name)
        except ContainerError as exc:
            raise SandboxRefused(str(exc))
        kwargs = {'stdout': subprocess.PIPE, 'stderr': subprocess.STDOUT, 'stdin': subprocess.DEVNULL, 'env': client_env()}
        if os.name == 'nt':
            kwargs['creationflags'] = getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
        else:
            kwargs['start_new_session'] = True
        try:
            proc = self._popen(argv, **kwargs)
        except OSError as exc:
            raise SandboxRefused('%s를 실행하지 못했다: %s' % (self.runtime.name, exc))
        timed_out = False
        try:
            raw, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            self._remove(name)             # 클라이언트만 죽이면 컨테이너가 남는다
            _kill_tree(proc)
            try:
                raw, _ = proc.communicate(timeout=30)
            except subprocess.TimeoutExpired:
                raw = b''
        output = (raw or b'').decode('utf-8', errors='replace')[-OUTPUT_LIMIT:]
        if not timed_out and proc.returncode == RUNTIME_ERROR_CODE:
            self._remove(name)
            raise SandboxRefused('%s가 컨테이너를 실행하지 못했다(코드 %d): %s' % (self.runtime.name, RUNTIME_ERROR_CODE, output.strip()[-300:]))
        return AcceptanceResult(proc.returncode, output, timed_out)

    def _remove(self, name):
        try:
            self._run([self.runtime.path, 'rm', '-f', name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                      stdin=subprocess.DEVNULL, timeout=30, env=client_env())
        except (OSError, subprocess.SubprocessError):
            pass


# ---- 샌드박스(설정 + 런타임 확인 + 엄격 모드) -----------------------------------------------

class Sandbox:
    """데몬이 쓰는 한 덩어리. `run`이 병합 관문의 runner다. 상태: off | container | refused | fallback.

    - off: 컨테이너를 쓰지 않는다(호스트 실행).
    - container: 컨테이너에서 실행한다.
    - refused: 엄격 모드인데 런타임을 쓸 수 없다. `run`은 SandboxRefused를 일으켜 관문을 보류시킨다.
    - fallback: 엄격 모드가 아니고 런타임을 쓸 수 없어 호스트에서 실행한다(기록을 남긴다).
    런타임 확인 결과는 `ttl`초 동안 재사용한다(나중에 도커를 켜면 다시 확인해 container로 돌아온다).
    """

    def __init__(self, params, *, which=shutil.which, run=subprocess.run, clock=None, ttl=300, host_runner=None, on_event=None,
                 popen=subprocess.Popen):
        self.settings = Settings(params)
        self._which, self._run, self._popen = which, run, popen
        self._clock = clock
        self._ttl = ttl
        self._host_runner = host_runner
        self._on_event = on_event or (lambda kind, payload: None)
        self._checked = None
        self._runner = None
        self.state = 'off'
        self.reason = ''
        self.runtime = None

    def _now(self):
        import time
        return self._clock() if self._clock else time.time()

    def _age(self):
        if self._clock:
            return (self._now() - self._checked).total_seconds()
        return self._now() - self._checked

    def refresh(self, force=False):
        """런타임을 (다시) 확인해 상태를 정한다."""
        if not self.settings.enabled:
            self.state, self.reason = 'off', ''
            return self.state
        if self._checked is not None and not force and self._age() < self._ttl:
            return self.state
        self._checked = self._now()
        previous = self.state
        ok, reason, runtime = self._check()
        self.runtime = runtime
        if ok:
            self._runner = ContainerRunner(runtime, self.settings, popen=self._popen, run=self._run)
            self.state, self.reason = 'container', ''
        else:
            self._runner = None
            self.state, self.reason = ('refused' if self.settings.strict else 'fallback'), reason
        if self.state != previous:
            self._on_event('sandbox_state', {'state': self.state, 'reason': self.reason, 'runtime': runtime.name if runtime else None})
        return self.state

    def _check(self):
        try:
            self.settings.validate()
        except ContainerError as exc:
            return False, str(exc), None
        if not self.settings.image:
            return False, 'CONTAINER_IMAGE가 비어 있다(미리 받아 둔 이미지의 이름을 적는다)', None
        runtime = find_runtime(self.settings.choice, self._which)
        if runtime is None:
            return False, '컨테이너 런타임(%s)을 찾을 수 없다' % ('docker 또는 podman' if self.settings.choice == 'auto' else self.settings.choice), None
        ok, reason = probe(runtime, self._run)
        return ok, reason, runtime

    def run(self, command, cwd, timeout):
        """병합 관문 runner. 컨테이너가 안 되면 엄격 모드는 거부, 아니면 호스트 실행."""
        state = self.refresh()
        if state == 'container':
            return self._runner(command, cwd, timeout)
        if state == 'refused':
            raise SandboxRefused('컨테이너 격리가 필요한데 쓸 수 없다: %s' % self.reason)
        from .merge_gate import default_runner
        return (self._host_runner or default_runner)(command, cwd, timeout)

    def describe(self):
        """`hflow status`·상태 파일에 보일 요약."""
        return {'state': self.state, 'reason': self.reason, 'runtime': self.runtime.name if self.runtime else None,
                'image': self.settings.image or None, 'network': self.settings.network, 'strict': self.settings.strict}


def runner_for(params, **kwargs):
    """컨테이너가 켜져 있으면 그 샌드박스의 `run`, 꺼져 있으면 None(= 병합 관문의 기본 호스트 실행기)."""
    if not params.get('CONTAINER'):
        return None
    return Sandbox(params, **kwargs).run
