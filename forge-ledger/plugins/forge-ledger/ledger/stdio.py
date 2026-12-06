"""진입점의 표준 입출력과 래퍼가 바꾼 환경 변수를 맞춘다(D91, D98)."""

from __future__ import annotations

import sys
from collections.abc import MutableMapping
from typing import Any, Optional

from ledger import oscompat

_MSYS_SWITCHES = ("MSYS2_ARG_CONV_EXCL", "MSYS_NO_PATHCONV")


def configure(*, streams: Optional[Any] = None) -> None:
    """Windows에서 표준 입출력을 UTF-8·LF로 바꾼다. 첫 읽기·쓰기 전에 부른다.

    입력은 `utf-8-sig`라 앞에 붙은 BOM을 떼고 읽는다(BOM이 없으면 `utf-8`과 같다).
    `reconfigure`가 없는 스트림(없거나 `StringIO`로 바꾼 경우)은 그대로 둔다.
    """
    if not oscompat.IS_NT:
        return
    target = sys if streams is None else streams
    output: dict[str, str] = {"encoding": "utf-8", "errors": "replace", "newline": "\n"}
    for name, options in (
        ("stdin", {"encoding": "utf-8-sig", "errors": "strict"}),
        ("stdout", output),
        ("stderr", output),
    ):
        reconfigure = getattr(getattr(target, name), "reconfigure", None)
        if reconfigure is not None:
            reconfigure(**options)


def restore_wrapper_env(env: MutableMapping[str, str]) -> None:
    """`scripts/py.sh`가 끈 MSYS 인자 변환 변수를 원래 값으로 되돌린다. 자식 프로세스를 띄우기 전에 부른다."""
    if env.pop("FORGE_LEDGER_WRAPPED", None) is None:
        return
    for name in _MSYS_SWITCHES:
        saved = env.pop("FORGE_LEDGER_SAVED_" + name, None)
        if saved is None:
            env.pop(name, None)
        else:
            env[name] = saved
