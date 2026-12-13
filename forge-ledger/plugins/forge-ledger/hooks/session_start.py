#!/usr/bin/env python3
"""SessionStart hook: export userConfig options, print ledger summary, and refresh stale hub data."""

from __future__ import annotations

import importlib.util
import itertools
import json
import os
import shlex
import sys
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

_PLUGIN_ROOT = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _PLUGIN_ROOT:
    sys.path[:] = [_PLUGIN_ROOT, *(p for p in sys.path if p != _PLUGIN_ROOT)]

from ledger import proc, stdio  # noqa: E402
from ledger.flows import Repo  # noqa: E402
from ledger.factory import connection_env, forge_credentials  # noqa: E402
from ledger.profiles import REPO_ENTRY_GUIDE  # noqa: E402
from ledger.records import RepoLedgerStore  # noqa: E402
from ledger.settings import RepoSettings, resolve_settings  # noqa: E402
from ledger.history import parse_history  # noqa: E402
from ledger.hubstore import DB_NAME, HubStore, load_registry  # noqa: E402
from ledger.hubsync import project_root  # noqa: E402
from ledger.hubview import render_session, repo_summary, started_items  # noqa: E402
from ledger.locations import native_path, path_key  # noqa: E402
from ledger.ratelimit import default_state_dir  # noqa: E402
from ledger.worklog import LocalLog  # noqa: E402

_REFRESH_AFTER = timedelta(seconds=600)
_CHECK_COUNTER = itertools.count()
_MCP_URL_OPTION = "CLAUDE_PLUGIN_OPTION_PLANE_MCP_URL"
_MCP_URL_WARNING = (
    "경고: Plane MCP가 설정되지 않아(plane_mcp_url 비어 있음) mcp__plane__* 도구를 쓸 수 없을 수 있습니다. "
    "ledger 명령·훅·대시보드는 정상 동작합니다. 등록 방법: docs/profiles.md의 Plane MCP"
)
_HOOK_SELF_CHECK_WARNING = "경고: 비밀값 검사 훅(PreToolUse)이 동작하지 않습니다: {cause}. docs/windows.md 확인"

_OPTION_EXPORTS: tuple[tuple[str, str], ...] = (
    ("CLAUDE_PLUGIN_OPTION_PLANE_URL", "FORGE_LEDGER_PLANE_URL"),
    ("CLAUDE_PLUGIN_OPTION_PLANE_WORKSPACE", "FORGE_LEDGER_PLANE_WORKSPACE"),
    ("CLAUDE_PLUGIN_OPTION_PLANE_API_KEY", "FORGE_LEDGER_PLANE_TOKEN"),
    ("CLAUDE_PLUGIN_OPTION_GITEA_URL", "FORGE_LEDGER_GITEA_URL"),
    ("CLAUDE_PLUGIN_OPTION_GITEA_TOKEN", "FORGE_LEDGER_GITEA_TOKEN"),
    ("CLAUDE_PLUGIN_OPTION_GITLAB_URL", "FORGE_LEDGER_GITLAB_URL"),
    ("CLAUDE_PLUGIN_OPTION_GITLAB_TOKEN", "FORGE_LEDGER_GITLAB_TOKEN"),
    ("CLAUDE_PLUGIN_OPTION_OUTLINE_URL", "FORGE_LEDGER_OUTLINE_URL"),
    ("CLAUDE_PLUGIN_OPTION_OUTLINE_API_KEY", "FORGE_LEDGER_OUTLINE_TOKEN"),
    ("CLAUDE_PLUGIN_OPTION_DASHBOARD_BIND", "FORGE_LEDGER_DASHBOARD_BIND"),
    ("CLAUDE_PLUGIN_OPTION_WORKLOG_PROJECT_KEY", "FORGE_LEDGER_WORKLOG_PROJECT"),
    ("CLAUDE_PLUGIN_OPTION_WORKLOG_HOST_LABEL", "FORGE_LEDGER_WORKLOG_HOST"),
    ("CLAUDE_PLUGIN_OPTION_WORKLOG_AUTO", "FORGE_LEDGER_WORKLOG_AUTO"),
)


def _incomplete_pair(env: Mapping[str, str], url_key: str, secret_key: str) -> bool:
    return bool(env.get(url_key, "").strip()) != bool(env.get(secret_key, "").strip())


def _missing_mcp_url(env: Mapping[str, str]) -> bool:
    return not env.get(_MCP_URL_OPTION, "").strip()


def _incomplete_gitlab_options(env: Mapping[str, str]) -> bool:
    return _incomplete_pair(env, "CLAUDE_PLUGIN_OPTION_GITLAB_URL", "CLAUDE_PLUGIN_OPTION_GITLAB_TOKEN")


def _incomplete_outline_options(env: Mapping[str, str]) -> bool:
    return _incomplete_pair(env, "CLAUDE_PLUGIN_OPTION_OUTLINE_URL", "CLAUDE_PLUGIN_OPTION_OUTLINE_API_KEY")


def _option_updates(env: Mapping[str, str]) -> dict[str, Optional[str]]:
    updates: dict[str, Optional[str]] = {}
    # 주소와 키 중 한쪽만 있는 쌍은 둘 다 비워 반쪽 연결이 쓰이지 않게 한다.
    incomplete = {
        "FORGE_LEDGER_GITLAB_": _incomplete_gitlab_options(env),
        "FORGE_LEDGER_OUTLINE_": _incomplete_outline_options(env),
    }
    for src, dst in _OPTION_EXPORTS:
        value = env.get(src, "")
        prefix = next((p for p in incomplete if dst.startswith(p)), None)
        if prefix is not None:
            if incomplete[prefix]:
                updates[dst] = None
                continue
            if not value.strip():
                continue
        if value:
            updates[dst] = value
    return updates


def build_exports(env: Mapping[str, str]) -> list[str]:
    """Build shell commands applying the same connection options as the hook."""
    return [
        f"unset {key}" if value is None else f"export {key}={shlex.quote(value)}"
        for key, value in _option_updates(env).items()
    ]


def child_env_with_options(env: Mapping[str, str]) -> dict[str, str]:
    child = dict(env)
    for key, value in _option_updates(env).items():
        if value is None:
            child.pop(key, None)
        else:
            child[key] = value
    return child


def summary(repo_root: Path, repo: Optional[Repo] = None) -> str:
    """Return a single-line summary for a repository containing `.ledger/`."""
    ledger_dir = repo_root / ".ledger"
    config_path = ledger_dir / "ledger.yml"
    if not ledger_dir.is_dir() or not config_path.is_file():
        return ""

    cfg = (repo or Repo.at(repo_root)).require_config()
    try:
        default_key = cfg.default_project().key
    except LookupError:
        default_key = cfg.projects[0].key if cfg.projects else "없음"

    history_path = ledger_dir / "history.md"
    entries = parse_history(history_path.read_text(encoding="utf-8")) if history_path.is_file() else []
    decisions = [entry for entry in entries if entry.kind == "decision"]
    if decisions:
        last_id = decisions[-1].ref_id
    elif entries:
        last_id = entries[-1].ref_id
    else:
        last_id = "없음"

    return (
        f"forge-ledger: Plane 프로젝트 {len(cfg.projects)}개(기본 {default_key}), "
        f"결정 {len(decisions)}건, 마지막 {last_id}"
    )


def hub_summary(repo_root: Path, env: Mapping[str, str], now: datetime) -> Optional[str]:
    """Return the hub summary of a synced repository, or None when the hub does not know it."""
    state_dir = default_state_dir(env)
    if not (state_dir / DB_NAME).is_file():
        return None
    store = HubStore(state_dir)
    repo = store.find_repo_by_path(str(repo_root.resolve()))
    if repo is None:
        return None
    return render_session(repo_summary(store, repo, now), now)


def hub_started(repo_root: Path, env: Mapping[str, str]) -> list[str]:
    """허브 DB에 있는 진행 중 작업 줄. 허브가 저장소를 모르면 비어 있다."""
    state_dir = default_state_dir(env)
    if not (state_dir / DB_NAME).is_file():
        return []
    store = HubStore(state_dir)
    repo = store.find_repo_by_path(str(repo_root.resolve()))
    return [] if repo is None else started_items(store, repo.id)


def _started_lines(repo_root: Path, env: Mapping[str, str]) -> list[str]:
    try:
        return hub_started(repo_root, env)
    except Exception:  # 허브를 읽지 못해도 요약은 나간다
        return []


_UNREGISTERED_HINT = "허브 미등록: ledger sync로 등록하면 진행 상황이 보입니다. 이어받을 작업은 ledger next"


def _local_sections(settings: RepoSettings) -> list[tuple[str, list[str]]]:
    """저장소 파일에서 읽는 최근 결정·사실(네트워크 없음). 메모리 저장 방식은 읽을 파일이 없어 비어 있다."""
    if settings.storage != "repo-ledger":
        return []
    store = RepoLedgerStore(settings.repo.root)
    try:
        decisions, facts = store.recent_decisions(3), store.recent_facts(3)
    except Exception:  # 기록 파일 손상이 요약을 막지 않는다
        return []
    return [("최근 결정", decisions or []), ("최근 사실", facts or [])]


def _fit_sections(sections: list[tuple[str, list[str]]], limit: int) -> str:
    """제목 아래 줄을 `limit`자 안에 맞춘다. 넘치면 가장 긴 마지막 줄부터 덜어내고 `… 외 N건`을 남긴다."""
    kept = [(heading, list(lines), len(lines)) for heading, lines in sections if lines]

    def output() -> str:
        blocks = []
        for heading, lines, total in kept:
            omitted = total - len(lines)
            blocks.append("\n".join([heading, *lines, *([f"… 외 {omitted}건"] if omitted else [])]))
        return "\n".join(blocks)

    while output() and len(output()) > limit:
        candidates = [lines for _, lines, _ in kept if lines]
        if not candidates:
            return ""
        max(candidates, key=lambda lines: len(lines[-1])).pop()
    return output()


def _last_sync_start(state_dir: Path, path: str) -> Optional[datetime]:
    """Return the latest Gitea, Plane or Outline sync start of the repository at `path`, if any."""
    if not (state_dir / DB_NAME).is_file():
        return None
    store = HubStore(state_dir)
    repo = store.find_repo_by_path(path)
    if repo is None:
        return None
    runs = (store.last_run(repo.id, source) for source in ("forge", "tracker", "docs"))
    stamps = [run.started_at for run in runs if run is not None]
    if not stamps:
        return None
    return datetime.strptime(max(stamps), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def maybe_refresh(
    repo_root: Path,
    env: Mapping[str, str],
    now: datetime,
    spawn: Callable[[list[str], dict[str, str]], None],
) -> bool:
    """Start a background sync for a registered repository whose data is stale. Tokens go through env only."""
    child_env = child_env_with_options(env)
    try:
        settings = resolve_settings(repo_root, child_env, exact_root=True, defer_default_config_errors=True)
    except ValueError:
        return False
    return _refresh_prepared(repo_root, child_env, settings, now, spawn)


def _refresh_prepared(
    repo_root: Path,
    child_env: dict[str, str],
    settings: RepoSettings,
    now: datetime,
    spawn: Callable[[list[str], dict[str, str]], None],
) -> bool:
    if (
        settings.tracker != "plane"
        or settings.forge not in ("gitea", "gitlab")
        or (settings.storage == "agent-memory" and not settings.has_repo_entry)
    ):
        return False
    tracker_env = connection_env(settings.tracker_conn, child_env)
    forge_env = connection_env(settings.forge_conn, child_env)
    _, forge_token = forge_credentials(settings.forge, forge_env)
    # `docs: outline`이면 Outline 키만 있어도 문서 대조를 위해 갱신한다.
    docs_token = (
        connection_env(settings.docs_conn, child_env).get("FORGE_LEDGER_OUTLINE_TOKEN", "").strip()
        if settings.docs == "outline"
        else ""
    )
    if not (tracker_env.get("FORGE_LEDGER_PLANE_TOKEN", "").strip() or forge_token or docs_token):
        return False
    state_dir = default_state_dir(child_env)
    path = str(repo_root.resolve())
    # 등록 목록은 DB 밖에 있어, DB를 다시 만든 뒤에도 대조가 다시 돈다.
    if path_key(path) not in map(path_key, load_registry(state_dir)):
        return False
    started = _last_sync_start(state_dir, path)
    if started is not None and now - started <= _REFRESH_AFTER:
        return False
    script = str(Path(_PLUGIN_ROOT) / "scripts" / "ledger.py")
    spawn([sys.executable, script, "sync", "--repo", path, "--quiet"], child_env)
    return True


def _spawn_detached(argv: list[str], env: dict[str, str]) -> None:
    proc.spawn_detached(argv, env)


def _append_exports(env_file: Path, lines: list[str]) -> None:
    if not lines:
        return
    prefix = ""
    if env_file.is_file():
        existing = env_file.read_text(encoding="utf-8")
        if existing and not existing.endswith("\n"):
            prefix = "\n"
    with env_file.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(f"{prefix}" + "\n".join(lines) + "\n")


def _pre_tool_use_commands(hooks_json: Path) -> list[str]:
    data = json.loads(hooks_json.read_text(encoding="utf-8"))
    return [
        str(hook.get("command", ""))
        for entry in data["hooks"]["PreToolUse"]
        for hook in entry["hooks"]
        if isinstance(hook, dict)
    ]


def _secret_hook_failure(plugin_root: Path) -> Optional[str]:
    hooks_dir = plugin_root / "hooks"
    try:
        commands = _pre_tool_use_commands(hooks_dir / "hooks.json")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return f"hooks.json을 읽지 못함({type(exc).__name__})"
    if not any("/scripts/py.sh" in c and "/hooks/pre_tool_use.py" in c for c in commands):
        return "hooks.json의 PreToolUse 명령이 래퍼와 pre_tool_use.py를 가리키지 않음"
    for path in (plugin_root / "scripts" / "py.sh", hooks_dir / "pre_tool_use.py"):
        if not path.is_file():
            return f"{path.name} 파일이 없음"
    # 모듈 이름으로 가져오면 이미 올라온 모듈이 잡혀 파일 이상을 놓치므로 호출마다 고유한 이름으로 파일을 읽는다.
    name = f"_forge_ledger_pre_tool_use_check_{next(_CHECK_COUNTER)}"
    saved_path = list(sys.path)
    try:
        spec = importlib.util.spec_from_file_location(name, hooks_dir / "pre_tool_use.py")
        if spec is None or spec.loader is None:
            return "pre_tool_use.py를 읽지 못함"
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        sample = {
            "tool_name": "Write",
            "tool_input": {"file_path": ".ledger/x.md", "content": "주소 " + "10." + "1.2.3"},
        }
        reason = module.should_block(sample)
    except Exception as exc:  # 문법 오류·가져오기 오류 모두 원인으로 보고한다
        return f"pre_tool_use.py를 불러오지 못함({type(exc).__name__})"
    finally:
        sys.modules.pop(name, None)
        sys.path[:] = saved_path
    if not isinstance(reason, str) or not reason:
        return "표본 비밀값을 차단하지 못함"
    return None


def check_secret_hook(plugin_root: Path) -> Optional[str]:
    """Return a one-line warning when the PreToolUse secret check cannot work, else None."""
    cause = _secret_hook_failure(plugin_root)
    return None if cause is None else _HOOK_SELF_CHECK_WARNING.format(cause=cause)


def main() -> int:
    """Run SessionStart hook; fail open on any error."""
    stdio.configure()
    stdio.restore_wrapper_env(os.environ)
    try:
        env = os.environ
        if _missing_mcp_url(env):
            print(_MCP_URL_WARNING)
        if _incomplete_gitlab_options(env):
            print("경고: GitLab 설치 옵션의 주소와 토큰을 함께 지정해야 기본 연결을 사용할 수 있습니다")
        if _incomplete_outline_options(env):
            print("경고: Outline 설치 옵션의 주소와 API 키를 함께 지정해야 기본 연결을 사용할 수 있습니다")
        try:
            hook_warning = check_secret_hook(Path(_PLUGIN_ROOT))
        except Exception as exc:  # 점검 자체의 실패도 경고로 바꾸고 훅은 계속 fail open
            hook_warning = _HOOK_SELF_CHECK_WARNING.format(cause=f"점검 실패({type(exc).__name__})")
        if hook_warning:
            print(hook_warning)
        env_file = env.get("CLAUDE_ENV_FILE", "")
        if env_file:
            _append_exports(Path(env_file), build_exports(env))

        project_dir = env.get("CLAUDE_PROJECT_DIR", "")
        if project_dir:
            now = datetime.now(timezone.utc)
            repo_root = project_root(Path(native_path(project_dir)))
            child_env = child_env_with_options(env)
            try:
                settings = resolve_settings(repo_root, child_env, exact_root=True, defer_default_config_errors=True)
            except ValueError:
                print("경고: 프로필 설정을 읽지 못해 추가 MCP 검사 목록을 적용하지 못했습니다")
                return 0
            try:
                pending = (
                    len(LocalLog(settings.state_dir).pending(child_env.get("FORGE_LEDGER_PLANE_WORKSPACE", "").strip()))
                    if settings.worklog == "plane" and (settings.hooks.session_summary or settings.hooks.auto_sync)
                    else 0
                )
            except Exception:  # 일지 손상이 기존 요약과 갱신을 막지 않는다
                pending = 0
            if settings.hooks.session_summary:
                _print_summary(repo_root, child_env, settings, now, pending)
            if settings.hooks.auto_sync:
                if pending and child_env.get("FORGE_LEDGER_PLANE_TOKEN", "").strip():
                    script = str(Path(_PLUGIN_ROOT) / "scripts" / "ledger.py")
                    _spawn_detached([sys.executable, script, "log", "sync"], child_env)
                _refresh_prepared(repo_root, child_env, settings, now, _spawn_detached)
    except Exception:
        return 0
    return 0


def _print_summary(
    repo_root: Path, child_env: dict[str, str], settings: RepoSettings, now: datetime, pending: int
) -> None:
    try:
        hub_text = hub_summary(repo_root, child_env, now)
    except Exception:
        hub_text = None
    text = hub_text
    if text is None:
        text = summary(repo_root, settings.repo) if settings.storage == "repo-ledger" else ""
        if text or (settings.storage == "agent-memory" and settings.has_repo_entry):
            text = "\n".join(part for part in (text, _UNREGISTERED_HINT) if part)
    if settings.profile != "default":
        text = "\n".join(part for part in (f"forge-ledger 프로필: {settings.profile}", text) if part)
    if settings.storage == "agent-memory" and not settings.has_repo_entry:
        text = "\n".join(part for part in (text, REPO_ENTRY_GUIDE) if part)
    search_text = settings.search_line
    pending_text = f"작업 일지 미전송 {pending}건" if pending else ""
    # 세션 시작은 허브 DB와 저장소 파일만 읽는다. Plane·Outline에는 호출하지 않고, 갱신은 백그라운드 동기화가 맡는다.
    sections: list[tuple[str, list[str]]] = []
    if hub_text is not None:
        sections.append(("진행 중", _started_lines(repo_root, child_env)))
    sections.extend(_local_sections(settings))
    # 뒤에 붙을 줄을 남기고, 허브 요약은 자르지 않은 채 남는 자리에만 덧붙인다.
    reserve = sum(len(line) + 1 for line in (search_text, pending_text) if line)
    extra = _fit_sections(sections, max(0, 1498 - len(text or "") - reserve - 1))
    text = "\n".join(part for part in (text, extra) if part)
    if search_text:
        text = (
            (text or "")[: max(0, 1498 - len(search_text) - (len(pending_text) + 1 if pending_text else 0))] + "\n"
            if text
            else ""
        ) + search_text
    if pending_text:
        text = ((text or "")[: 1498 - len(pending_text)] + "\n" if text else "") + pending_text
    if text:
        print(text[:1499])


if __name__ == "__main__":
    sys.exit(main())
