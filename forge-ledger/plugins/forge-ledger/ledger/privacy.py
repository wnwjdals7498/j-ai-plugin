"""본인 전용 권한(D93). POSIX는 모드 인자만 쓰고, Windows는 상속을 끊은 본인 전용 DACL을 더 적용한다.

모든 함수는 호출 시점의 `oscompat.IS_NT`와 모듈 속성 `_windacl`을 쓴다. 적용·확인 실패는 쓰기를 막지 않는다.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Optional

from ledger import _windacl, locations, oscompat
from ledger.oscompat import BINARY_FLAG

_DIR_MODE = 0o700
_FILE_MODE = 0o600


def make_dir(path: Path, *, env: Optional[Mapping[str, str]] = None) -> None:
    """폴더를 0700으로 만든다. Windows는 이번에 새로 만든 폴더(없던 상위 포함)와 기본 위치만 좁힌다.

    변수로 지정한 이미 있는 폴더는 바꾸지 않는다(POSIX `mkdir(exist_ok=True)`가 기존 모드를 두는 것과 같다).
    """
    created = _missing_dirs(path) if oscompat.IS_NT else []
    path.mkdir(mode=_DIR_MODE, parents=True, exist_ok=True)
    if not oscompat.IS_NT:
        return
    for folder in created:
        protect(folder, is_dir=True)
    if not created and _is_default_location(path, os.environ if env is None else env):
        protect(path, is_dir=True)


def _missing_dirs(path: Path) -> list[Path]:
    """mkdir 전에 없던 폴더. 위에서 아래 순서다."""
    missing: list[Path] = []
    current = path
    while not current.exists() and current not in missing:
        missing.append(current)
        current = current.parent
    return missing[::-1]


def _is_default_location(path: Path, env: Mapping[str, str]) -> bool:
    try:
        root = locations.default_state_root(env)
    except ValueError:  # 상대 USERPROFILE: 기본 위치를 정할 수 없으니 기본 위치가 아닌 것으로 본다
        return False
    if root is None:
        return False
    key, base = locations.path_key(str(path)), locations.path_key(root).rstrip("\\")
    return key == base or key.startswith(base + "\\")


def open_file(path: Path, flags: int) -> int:
    """0600으로 연다. Windows는 이미 있던 파일도 본인 전용으로 좁힌다(실패해도 쓰기는 계속)."""
    fd = os.open(path, flags | BINARY_FLAG, _FILE_MODE)
    if oscompat.IS_NT:
        protect(path, is_dir=False)
    return fd


def protect(path: Path, *, is_dir: bool) -> bool:
    """본인 전용 DACL을 적용하고 다시 읽어 확인한 결과. POSIX는 아무것도 하지 않고 True.

    이미 본인 전용이면 다시 쓰지 않는다. 그 확인이 실패하면 적용을 시도한다.
    어떤 예외든 실패(False)로 본다. 적용 실패가 쓰기를 막으면 안 된다(D93).
    """
    if not oscompat.IS_NT:
        return True
    try:
        already = _windacl.is_private(str(path))
    except Exception:  # 확인하지 못하면 아래에서 적용해 본다
        already = False
    if already:
        return True
    try:
        _windacl.set_private(str(path), is_dir=is_dir)
        return _windacl.is_private(str(path))
    except Exception:  # ctypes.ArgumentError 등 OSError가 아닌 실패도 쓰기를 막지 않는다
        return False


def make_temp(directory: Path, prefix: str, suffix: str) -> tuple[int, str]:
    """같은 폴더에 임시 파일을 만든다. POSIX는 0600, Windows는 본인 전용 DACL."""
    fd, name = tempfile.mkstemp(dir=directory, prefix=prefix, suffix=suffix)
    if oscompat.IS_NT:
        protect(Path(name), is_dir=False)
        return fd, name
    try:
        os.chmod(name, _FILE_MODE)
    except BaseException:
        os.close(fd)
        os.unlink(name)
        raise
    return fd, name


def warning(path: Path) -> Optional[str]:
    """Windows에서 있는 폴더가 본인 전용이 아니면 경고 한 줄. 없는 폴더는 만들 때 좁히므로 None."""
    if not oscompat.IS_NT or not path.exists():
        return None
    try:
        private = _windacl.is_private(str(path))
    except Exception:  # 확인하지 못하면 보호되지 않은 것으로 보고 경고한다
        private = False
    if private:
        return None
    return f"경고: 이 폴더는 본인 전용으로 보호되지 않음: {path} (docs/windows.md)"
