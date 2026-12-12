from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ledger.miniyaml import MiniYamlError, loads
from ledger.newlines import write_like_existing

_TOP_KEYS = {"method_version", "plane", "screens", "hub", "tracker", "forge", "docs", "outline"}
_SETTINGS_TOP_KEYS = _TOP_KEYS | {"linear"}
_PLANE_KEYS = {"workspace", "projects"}
_PROJECT_KEYS = {"key", "title", "default"}
_SCREENS_KEYS = {"tool", "team", "files"}
_OUTLINE_KEYS = {"collection", "links_since_commit"}


class _UnknownKey(MiniYamlError):
    def __init__(self, prefix: str, key: str):
        self.location = prefix or "repository config"
        dotted = f"{prefix}.{key}" if prefix else key
        super().__init__(f"unknown key: {dotted}")


class UnknownAdapterKind(MiniYamlError):
    """설정 판정 시 인증이나 저장보다 먼저 거부할 도구 종류."""


@dataclass
class PlaneProject:
    """Single Plane project attached to a repository."""

    key: str
    title: str
    default: bool = False


@dataclass
class LedgerConfig:
    """Parsed contents of `.ledger/ledger.yml`."""

    method_version: int
    workspace: str
    projects: list[PlaneProject]
    screens_tool: str = "penpot"
    screens_team: str = ""
    screens_files: list[str] = field(default_factory=list)
    hub: str = ""
    tracker: str = "plane"
    forge: str = "gitea"
    forge_explicit: bool = False
    docs: str = "plane"
    outline_collection: str = ""
    links_since_commit: str = ""

    def default_project(self) -> PlaneProject:
        """Return the project marked `default: true`, or raise LookupError."""
        for project in self.projects:
            if project.default:
                return project
        raise LookupError("no default project configured")


def _check_allowed_keys(mapping: dict[str, Any], allowed: set[str], prefix: str) -> None:
    for key in mapping:
        if key not in allowed:
            raise _UnknownKey(prefix, key)


def _require_str(mapping: dict[str, Any], key: str, dotted: str) -> str:
    if key not in mapping:
        raise MiniYamlError(f"missing required key: {dotted}")
    val = mapping[key]
    if not isinstance(val, str):
        raise MiniYamlError(f"expected string for {dotted}")
    return val


def _optional_str(mapping: dict[str, Any], key: str, default: str, dotted: str) -> str:
    if key not in mapping:
        return default
    val = mapping[key]
    if not isinstance(val, str):
        raise MiniYamlError(f"expected string for {dotted}")
    return val


def load_config_text(text: str) -> LedgerConfig:
    """Parse and validate a `ledger.yml` string."""
    return _load_config_text(text, future=False)


def load_settings_config_text(text: str) -> LedgerConfig:
    """Parse repository settings, including known future adapters."""
    try:
        return _load_config_text(text, future=True)
    except _UnknownKey as exc:
        raise MiniYamlError(f"unknown key in {exc.location}") from None


def _load_config_text(text: str, *, future: bool) -> LedgerConfig:
    raw = loads(text)
    if future:
        for key, allowed in (
            ("tracker", ("plane", "linear")),
            ("forge", ("gitea", "gitlab")),
            ("docs", ("plane", "outline")),
        ):
            if key in raw and raw[key] not in allowed:
                raise UnknownAdapterKind(f"알 수 없는 값: {key}")
    _check_allowed_keys(raw, _SETTINGS_TOP_KEYS if future else _TOP_KEYS, "")

    if "method_version" not in raw:
        raise MiniYamlError("missing required key: method_version")
    mv = raw["method_version"]
    if isinstance(mv, bool) or not isinstance(mv, int):
        raise MiniYamlError("expected integer for method_version")

    tracker = _optional_str(raw, "tracker", "plane", "tracker") if future else "plane"
    forge = _optional_str(raw, "forge", "gitea", "forge") if future else "gitea"
    if future:
        if ("linear" if tracker == "plane" else "plane") in raw:
            raise MiniYamlError("conflicting tracker blocks")
    block_name = tracker if future else "plane"
    raw_plane = raw.get(block_name)
    if not isinstance(raw_plane, dict):
        raise MiniYamlError(f"missing or invalid mapping for {block_name}")
    _check_allowed_keys(raw_plane, _PLANE_KEYS | ({"team"} if block_name == "linear" else set()), block_name)

    workspace = _require_str(raw_plane, "workspace", f"{block_name}.workspace")
    if block_name == "linear":
        _require_str(raw_plane, "team", "linear.team")

    raw_projects = raw_plane.get("projects", [])
    if raw_projects == {}:
        raw_projects = []
    if not isinstance(raw_projects, list):
        raise MiniYamlError(f"expected list for {block_name}.projects")

    projects: list[PlaneProject] = []
    for item in raw_projects:
        if not isinstance(item, dict):
            raise MiniYamlError(f"expected mapping in {block_name}.projects[]")
        _check_allowed_keys(item, _PROJECT_KEYS, f"{block_name}.projects[]")
        p_key = _require_str(item, "key", f"{block_name}.projects[].key")
        p_title = _require_str(item, "title", f"{block_name}.projects[].title")
        p_default = item.get("default", False)
        if not isinstance(p_default, bool):
            raise MiniYamlError(f"expected boolean for {block_name}.projects[].default")
        projects.append(PlaneProject(key=p_key, title=p_title, default=p_default))

    if block_name == "linear" and len(projects) != 1:
        raise MiniYamlError("linear.projects must contain exactly one project")

    raw_screens = raw.get("screens", {})
    if not isinstance(raw_screens, dict):
        raise MiniYamlError("expected mapping for screens")
    _check_allowed_keys(raw_screens, _SCREENS_KEYS, "screens")

    screens_tool = _optional_str(raw_screens, "tool", "penpot", "screens.tool")
    screens_team = _optional_str(raw_screens, "team", "", "screens.team")
    raw_files = raw_screens.get("files", [])
    if raw_files == {}:
        raw_files = []
    if not isinstance(raw_files, list) or not all(isinstance(f, str) for f in raw_files):
        raise MiniYamlError("expected list of strings for screens.files")

    hub = _optional_str(raw, "hub", "", "hub")
    tracker = _optional_str(raw, "tracker", "plane", "tracker")
    forge = _optional_str(raw, "forge", "gitea", "forge")
    for key, value, supported, future_kind in (
        ("tracker", tracker, "plane", "linear"),
        ("forge", forge, "gitea", "gitlab"),
    ):
        if value == future_kind and not future and key == "tracker":
            raise MiniYamlError(f"아직 지원하지 않음: {key}: {value}")
        if value != supported and not ((future or key == "forge") and value == future_kind):
            raise MiniYamlError(f"알 수 없는 값: {key}: {value}")

    docs = _optional_str(raw, "docs", "plane", "docs")
    if docs not in ("plane", "outline"):
        raise MiniYamlError(f"알 수 없는 값: docs: {docs}")
    raw_outline = raw.get("outline", {})
    if not isinstance(raw_outline, dict):
        raise MiniYamlError("expected mapping for outline")
    _check_allowed_keys(raw_outline, _OUTLINE_KEYS, "outline")
    outline_collection = _optional_str(raw_outline, "collection", "", "outline.collection")
    links_since_commit = _optional_str(raw_outline, "links_since_commit", "", "outline.links_since_commit")
    if docs == "outline" and not outline_collection.strip():
        raise MiniYamlError("missing required key: outline.collection")
    if docs != "outline" and raw_outline:
        raise MiniYamlError("outline block requires docs: outline")

    return LedgerConfig(
        method_version=mv,
        workspace=workspace,
        projects=projects,
        screens_tool=screens_tool,
        screens_team=screens_team,
        screens_files=list(raw_files),
        hub=hub,
        tracker=tracker,
        forge=forge,
        forge_explicit="forge" in raw,
        docs=docs,
        outline_collection=outline_collection,
        links_since_commit=links_since_commit,
    )


def load_config(path: Path) -> LedgerConfig:
    """Read and validate `ledger.yml` from disk."""
    return load_config_text(path.read_text(encoding="utf-8"))


def _quote_double(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
    return f'"{escaped}"'


def _yaml_scalar(value: str) -> str:
    if (
        value == ""
        or value in ("true", "false")
        or (value.lstrip("-").isdigit() and value != "-")
        or any(ch in value for ch in ("#", ":", '"', "'", "[", "]", "\n", "\t"))
        or value[0].isspace()
        or value[-1].isspace()
    ):
        return _quote_double(value)
    return value


def _with_comment(line: str, comment: str) -> str:
    pad = max(1, 31 - len(line))
    return f"{line}{' ' * pad}# {comment}"


def render_config(cfg: LedgerConfig) -> str:
    """Render a `LedgerConfig` in the canonical `.ledger/ledger.yml` format."""
    lines: list[str] = [
        "# 비밀값과 접속 주소는 넣지 않는다",
        _with_comment(f"method_version: {cfg.method_version}", "작성방식 규격 버전"),
        *([f"forge: {cfg.forge}"] if cfg.forge_explicit or cfg.forge != "gitea" else []),
        *([f"docs: {cfg.docs}"] if cfg.docs != "plane" else []),
        "plane:",
        _with_comment(f"  workspace: {_yaml_scalar(cfg.workspace)}", "워크스페이스 이름"),
        _with_comment("  projects:", "이 저장소에 붙은 Plane 프로젝트(D5)"),
    ]
    for idx, project in enumerate(cfg.projects):
        key_line = f"    - key: {_yaml_scalar(project.key)}"
        if idx == 0:
            key_line = _with_comment(key_line, "작업 항목 식별자 접두어(키 규칙은 P0에서)")
        lines.append(key_line)
        lines.append(f"      title: {_yaml_scalar(project.title)}")
        if project.default:
            lines.append(
                _with_comment("      default: true", "plan fix, 넘어간 기능, 저장소 전체 결정의 대상(D15·D16)")
            )

    files_rendered = ", ".join(_quote_double(f) for f in cfg.screens_files)
    lines.extend(
        [
            "screens:",
            _with_comment(f"  tool: {_yaml_scalar(cfg.screens_tool)}", "D14. figma는 자리만"),
            _with_comment(f"  team: {_yaml_scalar(cfg.screens_team)}", "Penpot 팀 이름"),
            f"  files: [{files_rendered}]",
            _with_comment(f"hub: {_yaml_scalar(cfg.hub)}", "허브 이름. 주소는 PMT 환경 문서와 userConfig"),
        ]
    )
    if cfg.docs == "outline":
        lines.append("outline:")
        lines.append(
            _with_comment(f"  collection: {_yaml_scalar(cfg.outline_collection)}", "저장소당 컬렉션 1개(이름)")
        )
        if cfg.links_since_commit:
            lines.append(f"  links_since_commit: {_yaml_scalar(cfg.links_since_commit)}")
    return "\n".join(lines) + "\n"


def save_config(cfg: LedgerConfig, path: Path) -> None:
    """Render and write `ledger.yml` to disk with UTF-8 encoding."""
    path.parent.mkdir(parents=True, exist_ok=True)
    write_like_existing(path, render_config(cfg))
