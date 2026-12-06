"""기본 위치와 절대 경로 규칙(D90). 규칙은 호출 시점의 `oscompat.IS_NT`로 고른다. Windows 결과는 `ntpath` 문자열이다."""

from __future__ import annotations

import ntpath
import os
import re
import subprocess  # nosec B404 # cygpath 경로 변환
from collections.abc import Mapping
from pathlib import Path, PureWindowsPath
from typing import Callable, Optional

from ledger import oscompat

_APP = "forge-ledger"
_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_MSYS_DRIVE_RE = re.compile(r"^/([A-Za-z])/(.*)$")


def run_cygpath(value: str) -> Optional[str]:
    """`cygpath -w`의 결과. cygpath가 없거나 실패하면 None."""
    try:
        proc = subprocess.run(  # nosec B603 B607 # 고정된 cygpath 명령(shell=False)
            ["cygpath", "-w", value], capture_output=True, text=True, encoding="utf-8", check=False, timeout=30
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.rstrip("\r\n") or None


def native_path(value: str, *, cygpath: Optional[Callable[[str], Optional[str]]] = None) -> str:
    """경로 인자의 MSYS 형식(`/c/…`·`/tmp/…`)을 Windows 경로로 바꾼다(D98). POSIX는 값 그대로."""
    if not oscompat.IS_NT or not value.startswith("/"):
        return value
    converted = (cygpath or run_cygpath)(value)
    if converted is not None:
        return converted
    if value.startswith("//"):  # `//서버/공유`는 이미 Windows 절대 경로다
        return value
    match = _MSYS_DRIVE_RE.match(value)
    if match is None:
        raise ValueError("경로를 Windows 형식으로 바꿀 수 없음: Git Bash의 cygpath가 필요 (예: C:/Users/<사용자>/…)")
    return f"{match[1].upper()}:\\" + match[2].replace("/", "\\")


def path_key(path: str) -> str:
    """저장소 경로 비교용 값. Windows는 대소문자와 구분자 차이를 없앤다. 저장에는 쓰지 않는다."""
    return ntpath.normcase(path) if oscompat.IS_NT else path


def is_local_path_remote(raw: str) -> bool:
    """Windows에서 드라이브 문자로 시작하는 원격은 scp 형식이 아니라 로컬 경로다."""
    return oscompat.IS_NT and _DRIVE_RE.match(raw) is not None


def is_absolute(value: str) -> bool:
    if oscompat.IS_NT:
        return PureWindowsPath(value).is_absolute()
    return Path(value).is_absolute()


def absolute_error(message: str) -> ValueError:
    """상대 경로 설정 오류. Windows에서는 쓸 형식의 예를 붙인다."""
    return ValueError(message + (" (예: C:/Users/<사용자>/…)" if oscompat.IS_NT else ""))


def home_variable() -> str:
    return "USERPROFILE" if oscompat.IS_NT else "HOME"


def home(env: Mapping[str, str]) -> Optional[str]:
    name = home_variable()
    value = env.get(name)
    if value and not is_absolute(value):
        example = " (예: C:/Users/<사용자>)" if oscompat.IS_NT else ""
        raise ValueError(f"{name} must be absolute{example}")
    if oscompat.IS_NT:
        return value or None
    return value


def tilde_home(env: Mapping[str, str]) -> str:
    """매니페스트의 `~`를 풀 홈. POSIX는 상대 `HOME`도 받고 없으면 계정의 홈, Windows는 `USERPROFILE`이 있어야 한다."""
    if oscompat.IS_NT:
        found = home(env)
        if not found:
            raise ValueError(f"{home_variable()} 설정 없음")
        return found
    return env.get("HOME", "").strip() or os.path.expanduser("~")


def _join(base: str, *parts: str) -> str:
    if oscompat.IS_NT:
        return ntpath.join(base, *parts)
    return str(Path(base, *parts))


def profiles_file(env: Mapping[str, str]) -> Optional[str]:
    # POSIX는 쓰지 않을 때도 상대 HOME을 오류로 본다. Windows는 홈을 보지 않는다.
    posix_home = None if oscompat.IS_NT else home(env)
    explicit = env.get("FORGE_LEDGER_PROFILES_FILE")
    if explicit:
        if not is_absolute(explicit):
            raise absolute_error("profile file path must be absolute")
        return explicit if oscompat.IS_NT else str(Path(explicit))
    xdg = env.get("XDG_CONFIG_HOME")
    if xdg:
        if not is_absolute(xdg):
            raise absolute_error("XDG_CONFIG_HOME must be absolute")
        return _join(xdg, _APP, "profiles.yml")
    if oscompat.IS_NT:
        appdata = env.get("APPDATA")
        return _join(appdata, _APP, "profiles.yml") if appdata else None
    if posix_home:
        return _join(posix_home, ".config", _APP, "profiles.yml")
    return None


def default_state_root(env: Mapping[str, str]) -> Optional[str]:
    """Windows의 기본 상태 폴더. 재지정 변수는 보지 않는다. POSIX는 None."""
    if not oscompat.IS_NT:
        return None
    local = env.get("LOCALAPPDATA", "").strip()
    if local:
        return _join(local, _APP)
    profile = home(env)
    return _join(profile, "AppData", "Local", _APP) if profile else None


def state_dir(env: Mapping[str, str]) -> str:
    explicit = env.get("FORGE_LEDGER_STATE_DIR", "").strip()
    if explicit:
        return explicit if oscompat.IS_NT else str(Path(explicit))
    xdg = env.get("XDG_STATE_HOME", "").strip()
    if xdg:
        return _join(xdg, _APP)
    if oscompat.IS_NT:
        root = default_state_root(env)
        if root is None:
            raise ValueError("상태 폴더를 정할 수 없음: LOCALAPPDATA·USERPROFILE 없음")
        return root
    posix_home = env.get("HOME", "").strip()
    if posix_home:
        return _join(posix_home, ".local", "state", _APP)
    return str(Path(os.path.expanduser("~/.local/state/forge-ledger")))


def migrations_dir(env: Mapping[str, str]) -> str:
    """이전 매니페스트 폴더. `FORGE_LEDGER_STATE_DIR`은 보지 않는다."""
    xdg = env.get("XDG_STATE_HOME", "").strip()
    if xdg:
        return _join(xdg, _APP, "migrations")
    if oscompat.IS_NT:
        local = env.get("LOCALAPPDATA", "").strip()
        if not local:
            raise ValueError("이전 매니페스트 폴더를 정할 수 없음: XDG_STATE_HOME·LOCALAPPDATA 없음")
        return _join(local, _APP, "migrations")
    return _join(tilde_home(env), ".local", "state", _APP, "migrations")
