from __future__ import annotations

import os
import stat
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

from ledger import locations
from ledger.oscompat import BINARY_FLAG, NONBLOCK_FLAG

from . import miniyaml
from .config import PlaneProject


REPO_ENTRY_GUIDE = "프로필 파일의 repos 항목을 직접 작성하세요. 예시는 docs/profiles.md에 있습니다."


def validated_home(env: Mapping[str, str]) -> Optional[str]:
    return locations.home(env)


def profiles_path(env: Mapping[str, str]) -> Optional[Path]:
    path = locations.profiles_file(env)
    return Path(path) if path is not None else None


def read_profile_mapping(env: Mapping[str, str]) -> Optional[dict[str, Any]]:
    path = profiles_path(env)
    if path is None:
        return None
    try:
        try:
            path.lstat()
        except FileNotFoundError:
            for parent in path.parents:
                try:
                    parent.lstat()
                except FileNotFoundError:
                    continue
                if stat.S_ISDIR(parent.stat().st_mode):
                    return None
                break
            raise ValueError("cannot inspect profile directory") from None
    except OSError:
        raise ValueError("cannot inspect profile file") from None
    try:
        fd = os.open(path, os.O_RDONLY | NONBLOCK_FLAG | BINARY_FLAG)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("profile path is not a regular file")
            text = stream.read().decode("utf-8")
    except UnicodeError:
        raise ValueError("profile file is not UTF-8") from None
    except OSError:
        raise ValueError("cannot read profile file") from None
    try:
        return miniyaml.loads(text, reject_duplicates=True)
    except miniyaml.MiniYamlError as exc:
        line = re.search(r"\bline (\d+)\b", str(exc))
        suffix = f" at line {line.group(1)}" if line else ""
        raise ValueError(f"invalid profile file{suffix}") from None


@dataclass(frozen=True)
class Connection:
    kind: str
    url: str = ""
    workspace: str = ""
    token_env: str = ""
    client_id: str = ""
    redirect_uri: str = ""
    # `http://` 주소로 API 키를 보내도 되는 호스트. 비어 있으면 평문 주소는 거부된다(Outline).
    allow_plaintext_hosts: tuple[str, ...] = ()


@dataclass(frozen=True)
class HookPolicy:
    session_summary: bool
    auto_sync: bool
    stop_worklog: bool


@dataclass(frozen=True)
class Instructions:
    record: tuple[str, ...]
    search: str


@dataclass(frozen=True)
class Profile:
    storage: str
    worklog: str
    tracker_conn: Connection
    forge_conn: Connection
    hooks: HookPolicy
    instructions: Instructions
    secret_check_mcp: tuple[str, ...]
    docs_conn: Connection = Connection("plane")


@dataclass(frozen=True)
class Match:
    remote: str
    path: str
    profile: str


@dataclass(frozen=True)
class RepoEntry:
    remote: str
    path: str
    profile: str
    tracker: str = ""
    forge: str = ""
    projects: tuple[PlaneProject, ...] = ()
    team: str = ""
    project_id: str = ""
    project_name: str = ""
    docs: str = ""
    docs_collection: str = ""


@dataclass(frozen=True)
class ProfileFile:
    profiles: dict[str, Profile]
    rules: tuple[Match, ...]
    repos: tuple[RepoEntry, ...]
    secret_check_mcp: tuple[str, ...]


def _mapping(value: Any, allowed: set[str], location: str) -> dict[str, Any]:
    if not isinstance(value, dict) or any(key not in allowed for key in value):
        raise ValueError(f"invalid mapping: {location}")
    return value


def _string(mapping: dict[str, Any], key: str, location: str, required: bool = False) -> str:
    value = mapping.get(key, "")
    if not isinstance(value, str) or (required and not value.strip()):
        raise ValueError(f"invalid string: {location}.{key}")
    return value


def _list(value: Any, location: str) -> list[Any]:
    if value == {}:
        return []
    if not isinstance(value, list):
        raise ValueError(f"invalid list: {location}")
    return value


def _line(value: str, location: str) -> None:
    if (
        not value.strip()
        or len(value.splitlines()) != 1
        or any(c in value for c in "\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029")
    ):
        raise ValueError(f"invalid line: {location}")


def render_instruction(template: str, kind: str, repo: str) -> str:
    return re.sub(r"\{kind\}|\{repo\}", lambda m: kind if m.group() == "{kind}" else repo, template)


def render_search_hint(instructions: Instructions, repo: str) -> str:
    result = render_instruction(instructions.search, "결정과 사실", repo)
    _line(result, "instructions.search")
    if len(result) > 512:
        raise ValueError("invalid length: instructions.search")
    return result


_HOST_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::[0-9]{1,5})?|\[[0-9A-Fa-f:.]+\](?::[0-9]{1,5})?")


def _plaintext_hosts(value: Any, location: str) -> tuple[str, ...]:
    hosts = _list(value, f"{location}.allow_plaintext_hosts")
    if not all(isinstance(item, str) and _HOST_RE.fullmatch(item.strip()) for item in hosts):
        raise ValueError(f"invalid allow_plaintext_hosts: {location}")
    return tuple(item.strip() for item in hosts)


def _connection(value: Any, name: str) -> Connection:
    """`name`은 연결 역할: `tracker`·`forge`·`docs`."""
    allowed = {"kind", "url", "token_env"}
    if name == "tracker":
        allowed |= {"workspace", "client_id", "redirect_uri"}
    if name == "docs":
        allowed |= {"allow_plaintext_hosts"}
    data = _mapping(value, allowed, name)
    kind = _string(data, "kind", name, True)
    kinds = {"tracker": ("plane", "linear"), "forge": ("gitea", "gitlab"), "docs": ("plane", "outline")}[name]
    if kind not in kinds:
        raise ValueError(f"invalid kind: {name}")
    fields: dict[str, Any] = {key: _string(data, key, name) for key in allowed - {"kind", "allow_plaintext_hosts"}}
    if name == "docs":
        fields["allow_plaintext_hosts"] = _plaintext_hosts(data.get("allow_plaintext_hosts", []), name)
    if fields.get("url") and not fields.get("token_env"):
        raise ValueError(f"missing token_env: {name}")
    token_env = fields.get("token_env", "")
    if "token_env" in data and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", token_env):
        raise ValueError(f"invalid token_env: {name}")
    if kind == "linear" and not fields.get("workspace", "").strip():
        raise ValueError("missing workspace: tracker")
    if fields.get("allow_plaintext_hosts") and kind != "outline":
        raise ValueError(f"invalid allow_plaintext_hosts: {name}")
    return Connection(kind=kind, **fields)


def _profile(value: Any) -> Profile:
    data = _mapping(
        value,
        {"storage", "worklog", "tracker", "forge", "docs", "hooks", "instructions", "secret_check_mcp"},
        "profiles",
    )
    storage = _string(data, "storage", "profiles", True)
    worklog = _string(data, "worklog", "profiles", True)
    if storage not in ("repo-ledger", "agent-memory"):
        raise ValueError("invalid storage: profiles")
    if worklog == "linear":
        raise ValueError("아직 지원하지 않음: worklog")
    if worklog not in ("plane", "agent-memory", "off"):
        raise ValueError("invalid worklog: profiles")
    tracker = _connection(data.get("tracker"), "tracker")
    forge = _connection(data.get("forge"), "forge")
    docs = _connection(data["docs"], "docs") if "docs" in data else Connection("plane")
    raw_hooks = _mapping(data.get("hooks", {}), {"session_summary", "auto_sync", "stop_worklog"}, "hooks")
    defaults = {"session_summary": "on", "auto_sync": "on", "stop_worklog": "on" if worklog == "plane" else "off"}
    states = {key: raw_hooks.get(key, default) for key, default in defaults.items()}
    if any(not isinstance(v, str) or v not in ("on", "off") for v in states.values()):
        raise ValueError("invalid hooks")
    hooks = HookPolicy(states["session_summary"] == "on", states["auto_sync"] == "on", states["stop_worklog"] == "on")
    if hooks.stop_worklog and worklog != "plane":
        raise ValueError("invalid hooks.stop_worklog")
    raw_instructions = _mapping(data.get("instructions", {}), {"record", "search"}, "instructions")
    required = storage == "agent-memory" or worklog == "agent-memory"
    if required or raw_instructions:
        record = _list(raw_instructions.get("record"), "instructions.record")
        if not record or not all(isinstance(item, str) for item in record):
            raise ValueError("invalid instructions.record")
        for item in record:
            _line(item, "instructions.record")
        search = _string(raw_instructions, "search", "instructions", True)
        _line(search, "instructions.search")
        instructions = Instructions(tuple(record), search)
        if len(render_instruction(search, "", "")) > 512:
            raise ValueError("invalid length: instructions.search")
    else:
        instructions = Instructions((), "")
    patterns = _list(data.get("secret_check_mcp", []), "secret_check_mcp")
    if not all(isinstance(item, str) and item.strip() for item in patterns):
        raise ValueError("invalid secret_check_mcp")
    return Profile(
        storage, worklog, tracker, forge, hooks, instructions, tuple(item.strip() for item in patterns), docs
    )


def _match(data: dict[str, Any], profiles: dict[str, Profile]) -> Match:
    remote = _string(data, "remote", "selector")
    path = _string(data, "path", "selector")
    if ("remote" in data) == ("path" in data) or not (remote.strip() or path.strip()):
        raise ValueError("invalid selector")
    if path and not (locations.is_absolute(path) or path.startswith("~/")):
        raise locations.absolute_error("invalid selector path")
    profile = _string(data, "profile", "selector", True)
    if profile not in profiles:
        raise ValueError("unknown profile: selector")
    return Match(remote, path, profile)


def _repo(value: Any, profiles: dict[str, Profile]) -> RepoEntry:
    data = _mapping(
        value, {"remote", "path", "profile", "tracker", "forge", "plane", "linear", "docs", "docs_collection"}, "repos"
    )
    match = _match(data, profiles)
    profile = profiles[match.profile]
    docs = _string(data, "docs", "repos")
    docs_collection = _string(data, "docs_collection", "repos")
    if docs and docs != profile.docs_conn.kind:
        raise ValueError("inconsistent tool kind: repos")
    if docs_collection and docs != "outline":
        raise ValueError("invalid docs_collection: repos")
    if profile.storage == "repo-ledger":
        if any(key in data for key in ("tracker", "forge", "plane", "linear")):
            raise ValueError("invalid tool block: repos")
        return RepoEntry(match.remote, match.path, match.profile, docs=docs, docs_collection=docs_collection)
    tracker = _string(data, "tracker", "repos", True)
    forge = _string(data, "forge", "repos", True)
    if tracker != profile.tracker_conn.kind or forge != profile.forge_conn.kind:
        raise ValueError("inconsistent tool kind: repos")
    if ("plane" in data) == ("linear" in data) or tracker not in data:
        raise ValueError("invalid tracker block: repos")
    projects: list[PlaneProject] = []
    team = project_id = project_name = ""
    if tracker == "plane":
        block = _mapping(data["plane"], {"projects"}, "repos.plane")
        raw_projects = _list(block.get("projects"), "repos.plane.projects")
        for item in raw_projects:
            project = _mapping(item, {"key", "title", "default"}, "repos.plane.projects")
            key = _string(project, "key", "repos.plane.projects", True)
            title = _string(project, "title", "repos.plane.projects", True)
            default = project.get("default", False)
            if not isinstance(default, bool):
                raise ValueError("invalid default: repos.plane.projects")
            projects.append(PlaneProject(key, title, default))
    else:
        block = _mapping(data["linear"], {"team", "project_id", "project_name"}, "repos.linear")
        team = _string(block, "team", "repos.linear", True)
        project_id = _string(block, "project_id", "repos.linear", True)
        project_name = _string(block, "project_name", "repos.linear", True)
    return RepoEntry(
        match.remote,
        match.path,
        match.profile,
        tracker,
        forge,
        tuple(projects),
        team,
        project_id,
        project_name,
        docs,
        docs_collection,
    )


def load_profiles(env: Mapping[str, str]) -> ProfileFile:
    default = Profile(
        "repo-ledger",
        "plane",
        Connection("plane"),
        Connection("gitea"),
        HookPolicy(True, True, True),
        Instructions((), ""),
        (),
    )
    profiles = {"default": default}
    raw = read_profile_mapping(env)
    if raw is None:
        return ProfileFile(profiles, (), (), ())
    data = _mapping(raw, {"profiles", "rules", "repos"}, "root")
    raw_profiles = data.get("profiles")
    if not isinstance(raw_profiles, dict) or not raw_profiles:
        raise ValueError("invalid profiles")
    for name, value in raw_profiles.items():
        if not isinstance(name, str) or not name.strip() or name == "default":
            raise ValueError("invalid profile name")
        profiles[name] = _profile(value)
    rules = tuple(
        _match(_mapping(item, {"remote", "path", "profile"}, "rules"), profiles)
        for item in _list(data.get("rules", []), "rules")
    )
    repos = tuple(_repo(item, profiles) for item in _list(data.get("repos", []), "repos"))
    patterns = tuple(pattern for profile in profiles.values() for pattern in profile.secret_check_mcp)
    return ProfileFile(profiles, rules, repos, patterns)
