"""운영체제 차이를 한 곳에서 알려 준다. 다른 모듈은 `from ledger import oscompat` 뒤 `oscompat.IS_NT`로 읽는다."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

IS_NT: bool = os.name == "nt"
BINARY_FLAG: int = getattr(os, "O_BINARY", 0)
NONBLOCK_FLAG: int = getattr(os, "O_NONBLOCK", 0)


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
