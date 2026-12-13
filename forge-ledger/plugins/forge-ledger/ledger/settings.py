"""저장소별 프로필과 로컬 git 원격 선택."""

from __future__ import annotations

import os
import re
import stat
import subprocess  # nosec B404 # 로컬 git 조회
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Mapping, Optional
from urllib.parse import urlsplit

from ledger.flows import Repo, resolve_path
from ledger.config import LedgerConfig, UnknownAdapterKind, PlaneProject, load_settings_config_text
from ledger import locations, oscompat
from ledger.oscompat import BINARY_FLAG, NONBLOCK_FLAG
from ledger.profiles import (
    Connection,
    HookPolicy,
    Instructions,
    ProfileFile,
    RepoEntry,
    load_profiles,
    profiles_path,
    render_search_hint,
    validated_home,
)
from ledger.ratelimit import default_state_dir
from ledger.errors import FlowError, UnsupportedError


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
            encoding=oscompat.text_encoding(),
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
        home = validated_home(env)
        if not home:
            raise ValueError(f"{locations.home_variable()} 설정 없음")
        value = home + value[1:]
    return resolve_path(Path(value))


def select_profile(repo: Repo, file: ProfileFile, env: Mapping[str, str]) -> Selection:
    """저장소 항목과 규칙의 우선순위에 따라 프로필을 선택한다."""
    root = repo.root.resolve(strict=False)
    needs_remote = any(item.remote for item in file.repos) or any(rule.remote for rule in file.rules)
    raw = selected_remote(root) if needs_remote else None
    remote = normalize_remote(raw) if raw and not locations.is_local_path_remote(raw) else None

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


@dataclass
class ResolvedRepo(Repo):
    config: Optional[LedgerConfig]
    config_error: Optional[str]

    def require_config(self) -> LedgerConfig:
        if self.config_error is not None:
            raise ValueError(self.config_error)
        if self.config is None:
            raise FlowError("초기화되지 않은 저장소: .ledger/ledger.yml 없음")
        return self.config


@dataclass(frozen=True)
class RepoSettings:
    repo: Repo
    profile: str
    reason: str
    storage: str
    tracker: str
    tracker_conn: Connection
    forge: str
    forge_conn: Connection
    hub_workspace: str
    projects: tuple[PlaneProject, ...]
    worklog: str
    hooks: HookPolicy
    instructions: Instructions
    search_line: Optional[str]
    secret_check_mcp: tuple[str, ...]
    config_path: Optional[Path]
    state_dir: Path
    has_repo_entry: bool
    forge_explicit: bool = False
    docs: str = "plane"
    docs_conn: Connection = Connection("plane")
    docs_collection: str = ""
    links_since_commit: str = ""  # 허브가 커밋 관계를 처음 읽을 때 멈추는 커밋(`outline.links_since_commit`)


def _config_exists(path: Path) -> bool:
    try:
        path.lstat()
    except FileNotFoundError:
        # Windows는 파일 아래 경로를 NotADirectoryError가 아니라 FileNotFoundError로 알린다
        if oscompat.IS_NT:
            try:
                parent_mode = path.parent.stat().st_mode
            except FileNotFoundError:
                return False
            except OSError:
                raise ValueError("cannot inspect repository config") from None
            if not stat.S_ISDIR(parent_mode):
                raise ValueError("cannot inspect repository config") from None
        return False
    except OSError:
        raise ValueError("cannot inspect repository config") from None
    return True


def _read_config(path: Path) -> Optional[str]:
    if not _config_exists(path):
        return None
    try:
        fd = os.open(path, os.O_RDONLY | NONBLOCK_FLAG | BINARY_FLAG)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("repository config is not a regular file")
            return stream.read().decode("utf-8")
    except (OSError, UnicodeError):
        raise ValueError("cannot read repository config: .ledger/ledger.yml") from None


def resolve_settings(
    start: Path,
    env: Mapping[str, str],
    *,
    exact_root: bool = False,
    strict_config: bool = False,
    defer_default_config_errors: bool = False,
) -> RepoSettings:
    repo = Repo.at(start) if exact_root else Repo.discover(start, strict_config=strict_config)
    profiles = load_profiles(env)
    selection = select_profile(repo, profiles, env)
    profile = profiles.profiles[selection.name]
    path = repo.root / ".ledger" / "ledger.yml"
    config = None
    config_error = None
    tracker = profile.tracker_conn.kind
    forge = profile.forge_conn.kind
    projects: tuple[PlaneProject, ...] = ()
    workspace = ""
    tracker_conn = profile.tracker_conn
    if tracker == "plane" and not tracker_conn.workspace:
        tracker_conn = replace(tracker_conn, workspace=env.get("FORGE_LEDGER_PLANE_WORKSPACE", "").strip())
    if profile.storage == "agent-memory":
        if _config_exists(path):
            raise ValueError("repository config conflicts with agent-memory")
        if selection.entry is not None:
            projects = selection.entry.projects
            workspace = tracker_conn.workspace
    else:
        try:
            text = _read_config(path)
            if text is not None:
                config = load_settings_config_text(text)
                tracker, forge = config.tracker, config.forge
                if selection.name != "default" and (
                    tracker != profile.tracker_conn.kind or forge != profile.forge_conn.kind
                ):
                    raise ValueError("repository config conflicts with profile")
                projects = tuple(config.projects)
                workspace = config.workspace
        except UnknownAdapterKind:
            raise
        except ValueError as exc:
            if not defer_default_config_errors or selection.name != "default":
                raise
            config_error = str(exc)
    if tracker_conn.kind != tracker:
        tracker_conn = Connection(kind=tracker)
    forge_conn = profile.forge_conn if profile.forge_conn.kind == forge else Connection(kind=forge)
    docs = profile.docs_conn.kind
    docs_collection = selection.entry.docs_collection if selection.entry is not None else ""
    if config is not None:
        if selection.name != "default" and config.docs != docs:
            raise ValueError("repository config conflicts with profile")
        docs = config.docs
        docs_collection = config.outline_collection or docs_collection
    docs_conn = profile.docs_conn if profile.docs_conn.kind == docs else Connection(kind=docs)
    search = (
        render_search_hint(profile.instructions, repo.name)
        if profile.storage == "agent-memory" or profile.worklog == "agent-memory"
        else None
    )
    return RepoSettings(
        ResolvedRepo(repo.root, repo.name, config, config_error),
        selection.name,
        selection.reason,
        profile.storage,
        tracker,
        tracker_conn,
        forge,
        forge_conn,
        workspace,
        projects,
        profile.worklog,
        profile.hooks,
        profile.instructions,
        search,
        profiles.secret_check_mcp,
        profiles_path(env),
        default_state_dir(env),
        selection.entry is not None,
        config.forge_explicit
        if config is not None
        else (
            bool(selection.entry and selection.entry.forge)
            if profile.storage == "agent-memory"
            else selection.name != "default"
        ),
        docs=docs,
        docs_conn=docs_conn,
        docs_collection=docs_collection,
        links_since_commit=config.links_since_commit if config is not None else "",
    )


def guard_command(settings: RepoSettings, command: str, subcommand: str) -> None:
    name = f"{command} {subcommand}" if subcommand else command
    if settings.storage == "agent-memory" and (
        command == "plan" or (command == "migrate" and subcommand in {"preview", "apply"})
    ):
        raise UnsupportedError(f"지원하지 않음: agent-memory 저장 방식에서는 'ledger {name}'을 지원하지 않습니다")
    if settings.tracker == "linear" and (
        command in {"plan", "decide", "work", "next", "init", "hub"}
        or (command == "migrate" and subcommand in {"preview", "apply"})
    ):
        raise UnsupportedError(f"지원하지 않음: Linear 프로젝트에서는 'ledger {name}'을 아직 지원하지 않습니다")
