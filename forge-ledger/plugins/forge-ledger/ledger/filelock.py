"""프로세스 사이 배타 잠금. POSIX는 flock, Windows는 msvcrt 바이트 잠금을 쓴다(D89).

잠금을 잡지 못한 OSError는 그대로 올린다. 잠금 없이 계속하지 않는다.
"""

from __future__ import annotations

import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from ledger import oscompat

POLL_SECONDS = 0.05  # Windows 대기 반복 간격

if sys.platform == "win32":  # pragma: no cover - Windows 전용(GitHub Actions)
    import errno
    import msvcrt

    def _acquire(fd: int, blocking: bool) -> bool:
        # LK_LOCK은 10초 뒤 포기하므로 쓰지 않고 LK_NBLCK를 되풀이한다.
        while True:
            os.lseek(fd, 0, os.SEEK_SET)  # msvcrt.locking은 현재 위치부터 잠근다
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EDEADLK):
                    raise
                if not blocking:
                    return False
                time.sleep(POLL_SECONDS)
            else:
                return True

    def _release(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _acquire(fd: int, blocking: bool) -> bool:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True

    def _release(fd: int) -> None:
        """닫으면 잠금도 풀린다."""


@contextmanager
def locked(path: Path, *, blocking: bool) -> Iterator[bool]:
    """path를 잠금 파일로 배타 잠금을 잡는다.

    blocking=True면 잡을 때까지 기다리고 늘 True, False면 이미 잠겨 있을 때 False를 낸다.
    """
    fd = os.open(path, os.O_CREAT | os.O_RDWR | oscompat.BINARY_FLAG, 0o600)
    try:
        acquired = _acquire(fd, blocking)
        try:
            yield acquired
        finally:
            if acquired:
                _release(fd)
    finally:
        os.close(fd)
