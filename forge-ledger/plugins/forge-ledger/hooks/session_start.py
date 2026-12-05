#!/usr/bin/env python3
"""SessionStart hook: export userConfig options, print ledger summary, and refresh stale hub data."""

from __future__ import annotations

import os
import shlex
import subprocess  # nosec B404 # 백그라운드 대조 실행용(shell=False)
import sys
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

_PLUGIN_ROOT = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _PLUGIN_ROOT:
    sys.path[:] = [_PLUGIN_ROOT, *(p for p in sys.path if p != _PLUGIN_ROOT)]

from ledger import stdio  # noqa: E402
from ledger.flows import Repo, default_project, project_from_settings  # noqa: E402
from ledger.factory import connection_env, forge_credentials, make_tracker  # noqa: E402
from ledger.records import make_record_store  # noqa: E402
from ledger.profiles import REPO_ENTRY_GUIDE  # noqa: E402
from ledger.settings import RepoSettings, resolve_settings  # noqa: E402
from ledger.work import render_next  # noqa: E402
from ledger.history import parse_history  # noqa: E402
from ledger.hubstore import DB_NAME, HubStore, load_registry  # noqa: E402
from ledger.hubsync import project_root  # noqa: E402
from ledger.hubview import render_session, repo_summary  # noqa: E402
from ledger.locations import native_path, path_key  # noqa: E402
from ledger.ratelimit import default_state_dir  # noqa: E402
from ledger.worklog import LocalLog  # noqa: E402

_REFRESH_AFTER = timedelta(seconds=600)

_OPTION_EXPORTS: tuple[tuple[str, str], ...] = (
    ("CLAUDE_PLUGIN_OPTION_PLANE_URL", "FORGE_LEDGER_PLANE_URL"),
    ("CLAUDE_PLUGIN_OPTION_PLANE_WORKSPACE", "FORGE_LEDGER_PLANE_WORKSPACE"),
    ("CLAUDE_PLUGIN_OPTION_PLANE_API_KEY", "FORGE_LEDGER_PLANE_TOKEN"),
    ("CLAUDE_PLUGIN_OPTION_GITEA_URL", "FORGE_LEDGER_GITEA_URL"),
    ("CLAUDE_PLUGIN_OPTION_GITEA_TOKEN", "FORGE_LEDGER_GITEA_TOKEN"),
    ("CLAUDE_PLUGIN_OPTION_GITLAB_URL", "FORGE_LEDGER_GITLAB_URL"),
    ("CLAUDE_PLUGIN_OPTION_GITLAB_TOKEN", "FORGE_LEDGER_GITLAB_TOKEN"),
    ("CLAUDE_PLUGIN_OPTION_DASHBOARD_BIND", "FORGE_LEDGER_DASHBOARD_BIND"),
    ("CLAUDE_PLUGIN_OPTION_WORKLOG_PROJECT_KEY", "FORGE_LEDGER_WORKLOG_PROJECT"),
    ("CLAUDE_PLUGIN_OPTION_WORKLOG_HOST_LABEL", "FORGE_LEDGER_WORKLOG_HOST"),
    ("CLAUDE_PLUGIN_OPTION_WORKLOG_AUTO", "FORGE_LEDGER_WORKLOG_AUTO"),
)


def _incomplete_gitlab_options(env: Mapping[str, str]) -> bool:
    url = env.get("CLAUDE_PLUGIN_OPTION_GITLAB_URL", "").strip()
    token = env.get("CLAUDE_PLUGIN_OPTION_GITLAB_TOKEN", "").strip()
    return bool(url) != bool(token)


def _option_updates(env: Mapping[str, str]) -> dict[str, Optional[str]]:
    updates: dict[str, Optional[str]] = {}
    incomplete = _incomplete_gitlab_options(env)
    for src, dst in _OPTION_EXPORTS:
        value = env.get(src, "")
        if dst.startswith("FORGE_LEDGER_GITLAB_"):
            if incomplete:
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


def _last_sync_start(state_dir: Path, path: str) -> Optional[datetime]:
    """Return the latest Gitea or Plane sync start of the repository at `path`, if any."""
    if not (state_dir / DB_NAME).is_file():
        return None
    store = HubStore(state_dir)
    repo = store.find_repo_by_path(path)
    if repo is None:
        return None
    runs = (store.last_run(repo.id, source) for source in ("forge", "tracker"))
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
    if not (tracker_env.get("FORGE_LEDGER_PLANE_TOKEN", "").strip() or forge_token):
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
    subprocess.Popen(  # nosec B603 # 인자 목록 실행, shell 미사용
        argv,
        env=env,
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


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


def main() -> int:
    """Run SessionStart hook; fail open on any error."""
    stdio.configure()
    stdio.restore_wrapper_env(os.environ)
    try:
        env = os.environ
        if _incomplete_gitlab_options(env):
            print("경고: GitLab 설치 옵션의 주소와 토큰을 함께 지정해야 기본 연결을 사용할 수 있습니다")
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
        text = hub_summary(repo_root, child_env, now)
    except Exception:
        text = None
    if text is None:
        text = summary(repo_root, settings.repo) if settings.storage == "repo-ledger" else ""
    if settings.profile != "default":
        text = "\n".join(part for part in (f"forge-ledger 프로필: {settings.profile}", text) if part)
    if settings.storage == "agent-memory" and not settings.has_repo_entry:
        text = "\n".join(part for part in (text, REPO_ENTRY_GUIDE) if part)
    search_text = settings.search_line
    pending_text = f"작업 일지 미전송 {pending}건" if pending else ""
    # 작업 일지 줄이 뒤에 붙을 자리를 남겨 둔다.
    reserve = sum(len(line) + 1 for line in (search_text, pending_text) if line)
    tracker_env = connection_env(settings.tracker_conn, child_env)
    if settings.tracker == "plane" and settings.projects and tracker_env.get("FORGE_LEDGER_PLANE_TOKEN", "").strip():
        try:
            tracker = make_tracker(settings, child_env).tracker
            repo = settings.repo
            extra = render_next(
                tracker,
                default_project(repo, tracker)
                if settings.profile == "default"
                else project_from_settings(settings, tracker),
                repo if settings.storage == "repo-ledger" else make_record_store(settings),
                now,
                limit=max(0, 1498 - len(text or "") - reserve)
                + (len(search_text) + 1 if settings.storage == "agent-memory" and search_text else 0),
            )
            if search_text and settings.storage == "agent-memory":
                extra = "\n".join(line for line in extra.splitlines() if line != search_text)
            if not extra:
                extra = "ledger next: 공간 부족으로 생략"
        except Exception:
            extra = "경고: Plane 작업 요약을 가져오지 못했습니다"
        # 기존 요약이 지나치게 길어도 추가 안내는 온전한 한 줄로 남긴다.
        text = (text or "")[: max(0, 1498 - len(extra) - reserve)]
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
