"""운영체제 차이를 한 곳에서 알려 준다. 다른 모듈은 `from ledger import oscompat` 뒤 `oscompat.IS_NT`로 읽는다."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Callable, Optional, Union

IS_NT: bool = os.name == "nt"
BINARY_FLAG: int = getattr(os, "O_BINARY", 0)
NONBLOCK_FLAG: int = getattr(os, "O_NONBLOCK", 0)
REPLACE_DELAYS: tuple[float, ...] = (0.05, 0.1, 0.2, 0.25, 0.4)


def write_text_lf(path: Path, text: str) -> None:
    """줄바꿈을 번역하지 않고 UTF-8 바이트로 쓴다(D91)."""
    path.write_bytes(text.encode("utf-8"))


def ledger_command(root: str) -> str:
    """안내문에 넣는 ledger 실행 명령. Windows는 Python 실행 래퍼를 거친다(D88)."""
    if IS_NT:
        return f'sh "{root}/scripts/py.sh" "{root}/scripts/ledger.py"'
    return f'python3 "{root}/scripts/ledger.py"'


def text_encoding() -> Optional[str]:
    """문자 모드 입출력에 줄 인코딩. Windows가 아니면 None(기본값 유지)."""
    return "utf-8" if IS_NT else None


def replace_file(
    src: Union[Path, str], dst: Union[Path, str], *, sleep: Optional[Callable[[float], None]] = None
) -> None:
    """바꿔치기. Windows는 다른 프로세스가 대상을 잠깐 열어 둔 경우 최대 1초 다시 시도한다(6.6)."""
    if not IS_NT:
        os.replace(src, dst)
        return
    wait = time.sleep if sleep is None else sleep
    for delay in REPLACE_DELAYS:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            wait(delay)
    os.replace(src, dst)


def discard_temp(path: Path) -> None:
    """임시 파일 정리. Windows의 PermissionError는 원래 오류를 덮지 않게 삼킨다."""
    try:
        path.unlink(missing_ok=True)
    except PermissionError:
        if not IS_NT:
            raise
