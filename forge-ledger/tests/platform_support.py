from __future__ import annotations

import os
import sys
import unittest
from collections.abc import Mapping
from pathlib import Path
from typing import Any, ContextManager
from unittest.mock import patch

_CI_DIR = str(Path(__file__).resolve().parent.parent / "ci")
if _CI_DIR not in sys.path:
    sys.path.insert(0, _CI_DIR)

from install_smoke import WINDOWS_ENV_KEYS  # noqa: E402

IS_NT: bool = os.name == "nt"
posix_only = unittest.skipIf(IS_NT, "POSIX 전용")
windows_only = unittest.skipUnless(IS_NT, "Windows 전용(GitHub Actions에서 확인)")


def nt_rules() -> ContextManager[Any]:
    return patch("ledger.oscompat.IS_NT", True)


def child_env(extra: Mapping[str, str]) -> dict[str, str]:
    env = {"PATH": os.environ.get("PATH", "")}
    if IS_NT:
        env.update({key: os.environ[key] for key in WINDOWS_ENV_KEYS if key in os.environ})
    env.update(extra)
    return env


def make_executable(path: Path) -> None:
    """실행 비트를 준다. Windows에서는 무해하다."""
    os.chmod(path, path.stat().st_mode | 0o755)


def state_env(tmp: Path) -> dict[str, str]:
    """설정 변수 없이 부르는 시험이 더할 상태 폴더 변수. POSIX는 비어 있다(계정 홈으로 정한다).

    Windows는 `LOCALAPPDATA`·`USERPROFILE`이 둘 다 없으면 상태 폴더를 정하지 못해 오류다(D90).
    """
    return {"LOCALAPPDATA": str(tmp / "AppData" / "Local")} if IS_NT else {}


def home_env(tmp: Path) -> dict[str, str]:
    return {
        "HOME": str(tmp),
        "USERPROFILE": str(tmp),
        "APPDATA": str(tmp / "AppData" / "Roaming"),
        "LOCALAPPDATA": str(tmp / "AppData" / "Local"),
    }
