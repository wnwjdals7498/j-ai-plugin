"""작업 저장소 파일의 줄바꿈 규칙(D96). 비교할 때는 CRLF/LF 차이를 무시하고, 쓸 때는 기존 파일의 줄바꿈을 따른다.

새 파일은 LF다. 줄바꿈은 플랫폼이 아니라 파일의 상태를 따르므로 OS 분기가 없다.
"""

from __future__ import annotations

from pathlib import Path

from ledger import oscompat

_LF = b"\n"
_CRLF = b"\r\n"


def detect(data: bytes) -> bytes:
    """처음 나오는 줄 끝이 CRLF면 CRLF, 아니면(줄 끝이 없어도) LF."""
    end = data.find(_LF)
    return _CRLF if end > 0 and data[end - 1 : end] == b"\r" else _LF


def normalize(data: bytes) -> bytes:
    """비교와 해시에 쓰는 모양: CRLF를 LF로 바꾼다."""
    return data.replace(_CRLF, _LF)


def encode(text: str, newline: bytes) -> bytes:
    """LF 텍스트를 그 줄바꿈의 UTF-8 바이트로 바꾼다. LF면 받은 글을 그대로 낸다."""
    data = text.encode("utf-8")
    return normalize(data).replace(_LF, _CRLF) if newline == _CRLF else data


def append_text(path: Path, text: str) -> None:
    """기존 파일의 줄바꿈으로 덧붙인다. 끝 줄바꿈이 없으면 먼저 채운다. 파일이 없으면 LF로 새로 쓴다."""
    if not path.exists():
        oscompat.write_text_lf(path, text)
        return
    existing = path.read_bytes()
    prefix = "\n" if existing and not existing.endswith((_LF, b"\r")) else ""
    with path.open("ab") as handle:
        handle.write(encode(prefix + text, detect(existing)))


def write_like_existing(path: Path, text: str) -> None:
    """기존 파일이 있으면 그 줄바꿈으로, 없으면 LF로 통째로 쓴다."""
    newline = detect(path.read_bytes()) if path.exists() else _LF
    with path.open("wb") as handle:
        handle.write(encode(text, newline))


def all_crlf(data: bytes) -> bool:
    """줄 끝이 하나 이상 있고 모두 CRLF인지. 파일을 통째로 갈아 쓸 때 CRLF로 바꿀지 판정한다."""
    ends = data.count(_LF)
    return ends > 0 and data.count(_CRLF) == ends
