"""프로세스 생성의 유일한 통로. 이 플러그인의 모든 코드와 시험은 `subprocess`를 직접 부르지 않고 여기를 거친다.

Windows에서 콘솔 창이 뜨는 원인: 콘솔이 없는 프로세스(`DETACHED_PROCESS`로 띄운 데몬 등)가 콘솔 프로그램(git·claude·taskkill·cmd)을
띄우면 그 자식마다 새 콘솔 창이 생긴다. `CREATE_NO_WINDOW`는 `DETACHED_PROCESS`와 함께 쓰면 무시된다. 그래서
- 모든 자식은 `CREATE_NO_WINDOW`(+ `SW_HIDE`)로 띄워 창 없는 콘솔을 받게 하고,
- 분리 데몬은 `DETACHED_PROCESS` 없이 `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`로 띄운다. 데몬은 자기 소유의 보이지 않는 콘솔을
  가지므로 터미널을 닫아도 살아 있고, 데몬이나 그 자식(claude 등)이 이 모듈 밖에서 콘솔 자식을 띄워도 그 숨은 콘솔을 물려받아
  새 창이 생기지 않는다.
POSIX에서는 `start_new_session`으로 분리하고 나머지는 그대로 둔다.

Windows의 `CreateProcess`와 `shutil.which`는 맨이름(`git`)을 현재 폴더에서도 찾는다. 현재 폴더는 남이 파일을 둘 수 있는 작업 폴더라
여기서 맨이름을 PATH의 절대 경로 항목에서만 찾아 넘긴다. 실행할 경로가 필요하면 `shutil.which` 대신 `which`를 쓴다.
"""
from __future__ import annotations

import os
import shutil
import subprocess

WINDOWS = os.name == 'nt'

# 상수는 Windows가 아닌 곳에서도 같은 값으로 쓴다(시험·문서용).
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
DETACHED_PROCESS = 0x00000008
CREATE_NEW_CONSOLE = 0x00000010
_FORBIDDEN_FLAGS = DETACHED_PROCESS | CREATE_NEW_CONSOLE   # 콘솔이 없거나 보이는 새 콘솔이 생긴다

# 자식 프로세스 인자로 그대로 넘겨 쓰는 표준 상수(호출하는 쪽이 `subprocess`를 가져오지 않게 한다)
PIPE = subprocess.PIPE
DEVNULL = subprocess.DEVNULL
STDOUT = subprocess.STDOUT
CompletedProcess = subprocess.CompletedProcess
SubprocessError = subprocess.SubprocessError
TimeoutExpired = subprocess.TimeoutExpired
CalledProcessError = subprocess.CalledProcessError


def list2cmdline(argv):
    return subprocess.list2cmdline(argv)


def _startupinfo(existing):
    info = existing if existing is not None else subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = 0   # SW_HIDE
    return info


def spawn_kwargs(kwargs=None, group=False, detach=False, windows=None):
    """`Popen`·`run`에 줄 인자를 만든다: Windows는 창 없이, POSIX는 필요하면 새 세션으로.

    group: 나중에 트리째 끊을 수 있게 새 프로세스 그룹(POSIX는 새 세션)으로 띄운다.
    detach: 부모·터미널이 끝나도 살아 있게 띄운다(group을 포함한다).
    windows: 시험용. None이면 이 컴퓨터의 OS를 따른다.
    """
    kw = dict(kwargs or {})
    windows = WINDOWS if windows is None else windows
    if windows:
        flags = int(kw.pop('creationflags', 0) or 0)
        if flags & _FORBIDDEN_FLAGS:
            raise ValueError('DETACHED_PROCESS·CREATE_NEW_CONSOLE은 쓸 수 없다(콘솔 창이 생긴다): 0x%x' % flags)
        flags |= CREATE_NO_WINDOW
        if group or detach:
            flags |= CREATE_NEW_PROCESS_GROUP
        kw['creationflags'] = flags
        kw['startupinfo'] = _startupinfo(kw.get('startupinfo')) if hasattr(subprocess, 'STARTUPINFO') else kw.get('startupinfo')
        if kw['startupinfo'] is None:
            del kw['startupinfo']
    elif group or detach:
        kw['start_new_session'] = True
    return kw


def _rooted(path):
    return path.startswith(('/', '\\')) or os.path.isabs(path)


def which(name, windows=None):
    """`shutil.which`에서 현재 폴더(와 상대 PATH 항목)의 결과를 뺀다. POSIX와 경로가 든 이름은 그대로다."""
    found = shutil.which(name)
    windows = WINDOWS if windows is None else windows
    if not windows or found is None or os.path.dirname(name) or _rooted(found):
        return found
    extensions = [e for e in os.environ.get('PATHEXT', '.COM;.EXE;.BAT;.CMD').split(';') if e]
    if os.path.splitext(name)[1].upper() in [e.upper() for e in extensions]:
        extensions = ['']
    for folder in os.environ.get('PATH', '').split(os.pathsep):
        folder = folder.strip('"')
        if not _rooted(folder):
            continue
        for extension in extensions:
            candidate = os.path.join(folder, name + extension)
            if os.path.isfile(candidate):
                return candidate
    return None


def _argv(args, kwargs, windows=None):
    """Windows에서 첫 인자가 맨이름이면 PATH에서 찾은 경로로 바꾼다. 명령 문자열·`shell=True`는 셸이 해석하므로 그대로다."""
    windows = WINDOWS if windows is None else windows
    if not windows or kwargs.get('shell') or kwargs.get('executable') or isinstance(args, (str, bytes, os.PathLike)):
        return args
    args = list(args)
    name = os.fspath(args[0])
    if os.path.dirname(name) or os.path.splitdrive(name)[0]:
        return args
    # 못 찾으면 System32 경로를 준다. 맨이름 그대로 넘기면 CreateProcess가 현재 폴더를 뒤진다(없으면 FileNotFoundError).
    args[0] = which(name, windows) or os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', name)
    return args


def run(args, group=False, **kwargs):
    """`subprocess.run`과 같다. Windows에서 콘솔 창을 만들지 않는다."""
    return subprocess.run(_argv(args, kwargs), **spawn_kwargs(kwargs, group=group))


def popen(args, group=False, **kwargs):
    """`subprocess.Popen`과 같다. `group=True`면 트리째 끊을 수 있게 새 그룹으로 띄운다."""
    return subprocess.Popen(_argv(args, kwargs), **spawn_kwargs(kwargs, group=group))


def spawn_detached(args, **kwargs):
    """부모와 터미널이 끝나도 살아 있는 프로세스를 띄운다. Windows에서도 창이 없다."""
    return subprocess.Popen(_argv(args, kwargs), **spawn_kwargs(kwargs, detach=True))


def kill_tree(pid, group=True, windows=None):
    """pid의 프로세스 트리를 강제로 끝낸다. 끝내기를 시도했으면 True, 시도조차 못 했으면 False(예외는 던지지 않는다).

    POSIX에서 group이면 프로세스 그룹을 끊고, 아니면 그 프로세스만 끊는다. 다음은 신호를 보내지 않는다.
    - pid가 1 이하(init·전체 그룹을 가리키는 값): 보내지 않고 False.
    - pid가 호출자 자신: 보내지 않고 False.
    - group이어도 대상의 그룹이 1 이하이거나 호출자 자신의 그룹이면 `killpg` 대신 그 pid에만 보낸다
      (분리하지 않고 띄운 자식을 그룹째 끊으면 호출자와 그 부모 셸까지 죽는다).
    """
    windows = WINDOWS if windows is None else windows
    try:
        if windows:
            run(['taskkill', '/F', '/T', '/PID', str(int(pid))], capture_output=True, timeout=30)
        else:
            import signal
            target = int(pid)
            if target <= 1 or target == os.getpid():
                return False
            if group:
                pgid = os.getpgid(target)
                if pgid > 1 and pgid != os.getpgrp():
                    os.killpg(pgid, signal.SIGKILL)
                    return True
            os.kill(target, signal.SIGKILL)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return True
