"""자식 프로세스 실행의 운영체제 차이(설계 6.5, D99): 분리 실행과 검증 명령용 `sh` 찾기."""

from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404 # 인자 목록 실행만 한다(shell=False)
from collections.abc import Mapping
from typing import Any, Callable, Optional

from ledger import oscompat

# Windows 생성 플래그. typeshed의 `Popen`은 모든 플랫폼에 `creationflags`가 있어 규칙을 Linux에서도 시험한다.
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_BREAKAWAY_FROM_JOB = 0x01000000
_CREATE_NO_WINDOW = 0x08000000
# 새 프로세스 그룹: 훅 콘솔의 Ctrl+C가 자식에게 가지 않는다.
# 작업 개체 이탈: 훅을 묶은 작업 개체가 닫혀도 자식이 계속 돈다.
# 창 없는 콘솔: `DETACHED_PROCESS`(콘솔 없음)를 쓰면 손자 `git`이 새 콘솔 창을 띄운다.
# `CREATE_NO_WINDOW`는 숨은 콘솔을 주고, 손자가 그 콘솔을 물려받아 창이 뜨지 않는다.
_DETACHED_FLAGS = _CREATE_NEW_PROCESS_GROUP | _CREATE_BREAKAWAY_FROM_JOB | _CREATE_NO_WINDOW

_NO_SH = "검증 명령을 실행할 sh가 없음(Git for Windows 필요)"


class ShellNotFound(ValueError):
    """검증 명령을 돌릴 `sh`가 없다. 설정 오류라 cli에서 종료 1이고 기록하지 않는다."""


def spawn_detached(argv: list[str], env: dict[str, str], *, popen: Optional[Callable[..., Any]] = None) -> None:
    """부모가 끝나도 계속 도는 자식을 표준 입출력 없이 띄운다."""
    # 기본값을 정의 시점에 묶지 않는다. 동결 기준값 시험의 `patch("subprocess.Popen")`이 걸려야 한다.
    run: Callable[..., Any] = subprocess.Popen
    if popen is not None:
        run = popen
    quiet: dict[str, int] = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if not oscompat.IS_NT:
        run(argv, env=env, start_new_session=True, **quiet)  # nosec B603 # 인자 목록 실행, shell 미사용
        return
    try:
        run(argv, env=env, creationflags=_DETACHED_FLAGS, **quiet)  # nosec B603
    except OSError:
        # 작업 개체가 이탈을 허락하지 않으면 거부된다. 그 요청만 빼고 한 번 더 띄운다.
        run(argv, env=env, creationflags=_DETACHED_FLAGS & ~_CREATE_BREAKAWAY_FROM_JOB, **quiet)  # nosec B603


def find_sh(env: Mapping[str, str], *, which: Optional[Callable[[str], Optional[str]]] = None) -> str:
    """`work verify --run`이 쓸 `sh`. Windows는 PATH → `CLAUDE_CODE_GIT_BASH_PATH` 순서로 찾는다."""
    if not oscompat.IS_NT:
        return "sh"
    found = shutil.which("sh") if which is None else which("sh")
    if found:
        return found
    git_bash = env.get("CLAUDE_CODE_GIT_BASH_PATH", "")
    if git_bash and os.path.isfile(git_bash):
        return git_bash
    raise ShellNotFound(_NO_SH)
