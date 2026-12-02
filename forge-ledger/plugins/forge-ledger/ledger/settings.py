"""저장소별 프로필과 로컬 git 원격 선택."""

from __future__ import annotations

import os
import re
import subprocess  # nosec B404 # 로컬 git 조회
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional
from urllib.parse import urlsplit

from ledger.flows import Repo
from ledger.profiles import ProfileFile, RepoEntry


@dataclass(frozen=True)
class Selection:
    name: str
    reason: str
    entry: Optional[RepoEntry] = None


class GitExecutionError(ValueError):
    """git 프로세스를 실행하거나 출력을 읽지 못했다."""


class GitQueryError(ValueError):
    """git 명령이 실패했다."""


def _git(path: Path, *args: str) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(  # nosec B603 B607 # 고정된 git 명령
            ["git", *args],
            cwd=path,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
            env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise GitExecutionError("git 실행 실패") from None
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def selected_remote(root: Path) -> Optional[str]:
    """origin이 Gitea가 아닐 때 forge-ledger.remote로 선택한 원격을 조회한다."""
    code, configured, _ = _git(root, "config", "--get", "forge-ledger.remote")
    if code not in (0, 1):
        raise GitQueryError("git 설정 조회 실패")
    remote = configured if code == 0 and configured else "origin"
    code, names, error = _git(root, "remote")
    if code:
        # 비저장소 판별은 LC_ALL=C로 고정한 git 오류 문구의 접두에 의존한다.
        if error.startswith("fatal: not a git repository"):
            return None
        raise GitQueryError("git 원격 목록 조회 실패")
    if remote not in names.splitlines():
        return None
    code, url, _ = _git(root, "remote", "get-url", "--", remote)
    if code:
        raise GitQueryError("git 원격 주소 조회 실패")
    return url


def normalize_remote(raw: str) -> str:
    """원격 주소를 대소문자를 무시하는 호스트와 경로로 정규화한다."""
    value = raw.strip()
    if "://" in value:
        try:
            parsed = urlsplit(value)
            value = (parsed.hostname or "") + parsed.path
        except ValueError:
            raise ValueError("원격 주소 형식 오류") from None
    elif ":" in value:
        host, path = value.split(":", 1)
        value = host.rsplit("@", 1)[-1] + "/" + path
    value = value.strip("/").lower()
    if value.endswith(".git"):
        value = value[:-4].rstrip("/")
    return value


def _path(value: str, env: Mapping[str, str]) -> Path:
    if value == "~" or value.startswith("~/"):
        home = env.get("HOME")
        if not home:
            raise ValueError("HOME 설정 없음")
        value = home + value[1:]
    return Path(value).resolve(strict=False)


def select_profile(repo: Repo, file: ProfileFile, env: Mapping[str, str]) -> Selection:
    """저장소 항목과 규칙의 우선순위에 따라 프로필을 선택한다."""
    root = repo.root.resolve(strict=False)
    needs_remote = any(item.remote for item in file.repos) or any(rule.remote for rule in file.rules)
    raw = selected_remote(root) if needs_remote else None
    remote = normalize_remote(raw) if raw else None

    def matches(selector: str, path: str, exact: bool) -> bool:
        if path:
            target = _path(path, env)
            return root == target if exact else root == target or target in root.parents
        if remote is None:
            return False
        pattern = normalize_remote(selector)
        if exact:
            return pattern == remote
        return re.fullmatch(re.escape(pattern).replace(r"\*", ".*"), remote) is not None

    entries = [item for item in file.repos if matches(item.remote, item.path, True)]
    if len(entries) > 1:
        raise ValueError("저장소 항목 중복")
    if entries:
        return Selection(entries[0].profile, "repo", entries[0])
    names = {rule.profile for rule in file.rules if matches(rule.remote, rule.path, False)}
    if len(names) > 1:
        raise ValueError("프로필 규칙 충돌")
    if names:
        return Selection(next(iter(names)), "rule")
    return Selection("default", "default")
