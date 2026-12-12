"""여러 프로세스가 함께 쓰는 파일 잠금. POSIX는 flock, Windows는 msvcrt.locking을 쓴다.

forge-ledger의 `ledger/filelock.py`와 같은 방식이다(플러그인끼리 import하지 않으려고 따로 둔다).
프로세스가 죽으면 OS가 잠금을 풀어서 낡은 잠금 파일이 남아도 막히지 않는다.
"""
from __future__ import annotations

import contextlib
import os
from pathlib import Path
import sys
import time

_POLL_SECONDS = 0.05


class LockTimeout(Exception):
    """제한 시간 안에 잠금을 잡지 못했다."""


def _acquire(fd, blocking):
    if sys.platform == 'win32':
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)  # msvcrt는 현재 위치부터 잠근다. 0번 바이트 하나로 통일한다
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise BlockingIOError(str(exc)) from exc
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))


def _release(fd):
    try:
        if sys.platform == 'win32':
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass  # fd를 닫으면 풀린다


@contextlib.contextmanager
def locked(path, timeout=None, clock=time.monotonic, sleep=time.sleep):
    """`path` 파일에 배타 잠금을 잡고 with 블록을 실행한다. `timeout`초 안에 못 잡으면 `LockTimeout`."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if os.fstat(fd).st_size == 0:
            os.write(fd, b'\0')  # 잠글 바이트가 실제로 있게 한다
        deadline = None if timeout is None else clock() + timeout
        while True:
            try:
                _acquire(fd, False)
                break
            except (BlockingIOError, PermissionError):
                if deadline is not None and clock() >= deadline:
                    raise LockTimeout('잠금을 기다리다 시간이 지났다: %s' % path)
                sleep(_POLL_SECONDS)
        try:
            yield
        finally:
            _release(fd)
    finally:
        os.close(fd)
