"""허브 CLI 명령(`sync`·`status`·`dashboard`). Plane 설정 없이도 돌아야 하며, 필요한 값은 환경 변수에서만 읽는다."""

from __future__ import annotations

import argparse
import json
import secrets
import sqlite3
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, TextIO

from ledger.dashboard import DashboardApp, serve
from ledger.flows import git_toplevel
from ledger.errors import ServiceError, UnsupportedError, redact_connection_error
from ledger.factory import connection_env, forge_credentials, make_doc_hub, make_forge, make_pm
from ledger.gitlab import InvalidGitLabUrl
from ledger.hubstore import DB_NAME, HubInUseError, HubStore, load_registry, save_registry
from ledger.hubsync import (
    RepoResolveError,
    MissingForgeUrl,
    missing_forge_url,
    invalid_gitlab_url,
    MissingRepoEntryError,
    SyncOutcome,
    json_logger,
    path_failure,
    mark_worklog_full,
    sync_worklog,
    worklog_full_due,
    project_root,
    register_repo,
    registration_ref,
    guard_repo_roles,
    hub_repo_ref,
    hub_settings,
    sync_lock,
    sync_paths,
)
from ledger.hubview import doc_titles, render_text, render_trace, summary, trace
from ledger.locations import path_key
from ledger.logcli import make_worklog_store
from ledger.ratelimit import bucket_name, default_state_dir
from ledger.profiles import load_profiles
from ledger.settings import RepoSettings

HUB_COMMANDS = ("sync", "status", "dashboard", "trace")

_BUSY_TEXT = "다른 대조가 진행 중입니다"
_DASHBOARD_DIR = Path(__file__).resolve().parent.parent / "dashboard"
_DEFAULT_BIND = "127.0.0.1"
_DEFAULT_INTERVAL_S = 600
_MIN_INTERVAL_S = 60

_Now = Callable[[], datetime]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def add_hub_parsers(sub: argparse._SubParsersAction[Any], repo_parent: argparse.ArgumentParser) -> None:
    sync = sub.add_parser("sync", parents=[repo_parent], help="Gitea·Plane 상태를 허브에 대조")
    sync.add_argument("--quiet", action="store_true", help="표준 출력 없이 실행")
    sync.add_argument(
        "--full-commits",
        action="store_true",
        dest="full_commits",
        help="직전 수집 지점을 무시하고 커밋과 작업 상세를 처음부터 다시 읽음(복원)",
    )
    status = sub.add_parser("status", parents=[repo_parent], help="허브에 모은 요약 출력")
    status.add_argument("--json", action="store_true", dest="as_json", help="JSON 형식으로 출력")
    trace_parser = sub.add_parser(
        "trace",
        parents=[repo_parent],
        help="작업 코드·문서 urlId·커밋 sha로 연결된 항목을 허브 DB에서 조회(네트워크 없음)",
    )
    trace_parser.add_argument("target", help="작업 코드(PROJ-12), 문서 urlId, 커밋 sha(7자 이상)")
    trace_parser.add_argument("--json", action="store_true", dest="as_json", help="JSON 형식으로 출력")
    dashboard = sub.add_parser("dashboard", help="로컬 대시보드(S1) 실행")
    dashboard.add_argument("--bind", help="열 주소(기본 FORGE_LEDGER_DASHBOARD_BIND, 없으면 127.0.0.1)")
    dashboard.add_argument("--port", type=int, default=0, help="포트(기본 0은 빈 포트)")
    dashboard.add_argument("--interval", type=int, default=_DEFAULT_INTERVAL_S, help="대조 주기(초, 최소 60)")


def _register_target(repo_arg: Optional[str]) -> Optional[Path]:
    """등록할 저장소 폴더. `--repo`가 없고 현재 폴더가 git 저장소가 아니면 `None`이다."""
    if repo_arg:
        return project_root(Path(repo_arg))
    if git_toplevel(Path.cwd()) is None:
        return None
    return project_root(Path.cwd())


def _outcome_line(outcome: SyncOutcome) -> str:
    line = f"{outcome.repo} {outcome.source or '-'}: {outcome.result}"
    return f"{line} ({outcome.error_kind})" if outcome.error_kind else line


def _docs_cache_key(settings: RepoSettings, env: Mapping[str, str]) -> tuple[str, str, str, str]:
    """문서 어댑터를 나눠 쓰는 단위. 같은 주소·키라도 평문 `http://` 허용 호스트가 다르면 나눈다(가드 우회 방지)."""
    docs_env = connection_env(settings.docs_conn, env)
    docs_url = docs_env.get("FORGE_LEDGER_OUTLINE_URL", "").strip()
    token = docs_env.get("FORGE_LEDGER_OUTLINE_TOKEN", "").strip()
    return (
        "outline",
        docs_url,
        ",".join(sorted(settings.docs_conn.allow_plaintext_hosts)),
        bucket_name(docs_url, token),
    )


def _sync(
    store: HubStore,
    paths: list[str],
    env: Mapping[str, str],
    now: _Now,
    err: TextIO,
    *,
    explicit: bool = False,
    full_commits: bool = False,
) -> list[SyncOutcome]:
    cache: dict[tuple[str, str, str, str], Any] = {}

    def adapters_for(settings: RepoSettings) -> Any:
        forge_env = connection_env(settings.forge_conn, env)
        tracker_env = connection_env(settings.tracker_conn, env)
        forge_url, forge_token = forge_credentials(settings.forge, forge_env)
        pm_url = tracker_env.get("FORGE_LEDGER_PLANE_URL", "").strip()
        pm_token = tracker_env.get("FORGE_LEDGER_PLANE_TOKEN", "").strip()
        workspace = settings.hub_workspace
        if settings.profile != "default":
            workspace = settings.tracker_conn.workspace or workspace
        forge_key = (settings.forge, forge_url, "", bucket_name(forge_url, forge_token))
        pm_key = (settings.tracker, pm_url, workspace, bucket_name(pm_url, pm_token))
        if forge_key not in cache:
            cache[forge_key] = make_forge(settings.forge if settings.profile == "default" else settings, env)
        if pm_key not in cache:
            cache[pm_key] = make_pm("plane" if settings.profile == "default" else settings, env, workspace)
        return (*cache[forge_key], *cache[pm_key])

    def docs_for(settings: RepoSettings) -> Any:
        docs_key = _docs_cache_key(settings, env)
        if docs_key not in cache:
            cache[docs_key] = make_doc_hub(settings, env)
        return cache[docs_key]

    outcomes = sync_paths(
        store,
        paths,
        lambda: make_forge("gitea", env),
        lambda ws: make_pm("plane", env, ws),
        now,
        json_logger(err),
        env=env,
        adapters_for=adapters_for,
        explicit=explicit,
        docs_for=docs_for,
        full_commits=full_commits,
    )
    pm = make_worklog_store(env)
    if pm is not None:
        state_dir = default_state_dir(env)
        moment = now()
        pm_url = env.get("FORGE_LEDGER_PLANE_URL", "").strip()
        full = worklog_full_due(state_dir, moment, pm_url)
        outcome = sync_worklog(store, pm, pm_url, now, json_logger(err), full)
        if full and outcome.result == "ok":
            mark_worklog_full(state_dir, moment, pm_url)
    return outcomes


def _run_sync(args: argparse.Namespace, env: Mapping[str, str], now: _Now, out: TextIO, err: TextIO) -> int:
    def say(text: str) -> None:
        if not args.quiet:
            print(text, file=out)

    load_profiles(env)
    target = _register_target(args.repo)
    ref = None
    missing_outcome = None
    if target is not None:
        try:
            settings = hub_settings(target, env)
        except (MissingRepoEntryError, UnsupportedError, ValueError):
            if args.repo:
                raise
        else:
            try:
                ref = hub_repo_ref(settings, env=env)
            except InvalidGitLabUrl:
                if args.repo:
                    raise
                missing_outcome = invalid_gitlab_url(str(target), now, json_logger(err))
            except MissingForgeUrl:
                outcome = missing_forge_url(str(target), settings, now, json_logger(err))
                missing_outcome = outcome
                if args.repo:
                    say(_outcome_line(outcome))
                    return 0
            except UnsupportedError:
                if args.repo:
                    raise
            except RepoResolveError:
                if args.repo or settings.profile == "default":
                    raise
    state_dir = default_state_dir(env)
    with sync_lock(state_dir) as acquired:
        if not acquired:
            say(_BUSY_TEXT)
            return 0
        store = HubStore(state_dir)
        registry = load_registry(state_dir)
        if target is not None and ref is not None:
            try:
                ref = registration_ref(store, ref, env, settings=settings, registry=registry)
                guard_repo_roles(ref, settings)
                register_repo(store, ref, env, settings=settings)
            except InvalidGitLabUrl:
                if args.repo:
                    raise
                missing_outcome = invalid_gitlab_url(str(target), now, json_logger(err))
                ref = None
            except MissingForgeUrl:
                missing_outcome = missing_forge_url(str(target), settings, now, json_logger(err))
                if args.repo:
                    say(_outcome_line(missing_outcome))
                    return 0
                ref = None
            except RepoResolveError:
                if args.repo:
                    raise
                ref = None
            else:
                known = any(path_key(path) == path_key(str(target)) for path in registry)
                save_registry(state_dir, registry if known else [*registry, str(target)])
        paths = [str(target)] if args.repo else load_registry(state_dir)
        outcomes = []
        if target is not None and ref is None:
            paths = [path for path in paths if path_key(path) != path_key(str(target))]
            outcomes.append(missing_outcome or path_failure(str(target), now, json_logger(err)))
        outcomes.extend(_sync(store, paths, env, now, err, explicit=bool(args.repo), full_commits=args.full_commits))
    say("\n".join(map(_outcome_line, outcomes)) if outcomes else render_text({"repos": []}))
    failed = [outcome for outcome in outcomes if outcome.result == "failed"]
    if any(outcome.error_kind != "config" for outcome in failed):
        return 2
    return 1 if failed else 0


def _run_status(args: argparse.Namespace, env: Mapping[str, str], now: _Now, out: TextIO) -> None:
    data = summary(HubStore(default_state_dir(env)), now())
    print(json.dumps(data, ensure_ascii=False) if args.as_json else render_text(data), file=out)


def _trace_repos(store: HubStore, repo_arg: Optional[str]) -> list[Any]:
    """조회할 저장소. 현재 폴더(또는 `--repo`)가 허브에 등록돼 있으면 그 저장소만이다.

    `--repo`를 주었는데 등록돼 있지 않으면 빈 목록이다(다른 저장소 결과를 대신 보이지 않는다). 현재 폴더만 알 수
    없을 때(git 저장소가 아니거나 미등록)는 등록된 전체에서 찾는다.
    """
    try:
        target = _register_target(repo_arg)
    except Exception:  # 경로를 읽지 못함
        target = None
    repo = None if target is None else store.find_repo_by_path(str(target))
    if repo is not None:
        return [repo]
    return [] if repo_arg else store.repos()


def hub_doc_titles(repo_root: Path, env: Mapping[str, str]) -> dict[str, str]:
    """허브 DB에 모아 둔 문서 제목(`urlId` → 제목). DB가 없거나 읽지 못하면 비어 있다(`ledger next`가 제목을 곁들인다)."""
    try:
        state_dir = default_state_dir(env)
        if not (state_dir / DB_NAME).is_file():
            return {}
        store = HubStore(state_dir)
        repo = store.find_repo_by_path(str(repo_root.resolve()))
        return {} if repo is None else doc_titles(store, repo.id)
    except (OSError, ValueError, sqlite3.Error):
        return {}


def _run_trace(args: argparse.Namespace, env: Mapping[str, str], out: TextIO, err: TextIO) -> int:
    """DB만 읽는다. 서버를 부르지 않고 설정·토큰도 읽지 않는다."""
    store = HubStore(default_state_dir(env))
    repos = _trace_repos(store, args.repo)
    if not repos:
        print("허브에 등록되지 않은 저장소입니다" if args.repo else render_text({"repos": []}), file=err)
        return 1
    results = [(repo, row) for repo in repos for row in trace(store, repo, args.target)]
    if args.as_json:
        print(
            json.dumps([{"repo": f"{repo.owner}/{repo.name}", **row} for repo, row in results], ensure_ascii=False),
            file=out,
        )
    elif results:
        print("\n\n".join(render_trace(f"{repo.owner}/{repo.name}", row) for repo, row in results), file=out)
    if not results:
        print(f"연결된 항목 없음: {args.target} (ledger sync로 허브를 갱신해 보세요)", file=err)
        return 1
    return 0


def _run_dashboard(args: argparse.Namespace, env: Mapping[str, str], now: _Now, out: TextIO, err: TextIO) -> int:
    if args.interval < _MIN_INTERVAL_S:
        print(f"--interval은 {_MIN_INTERVAL_S}초 이상이어야 합니다", file=err)
        return 1
    if not 0 <= args.port <= 65535:  # 범위 밖 값은 bind가 `OverflowError`를 낸다
        print("--port는 0~65535여야 합니다", file=err)
        return 1
    state_dir = default_state_dir(env)
    store = HubStore(state_dir)

    def sync_once() -> None:
        with sync_lock(state_dir) as acquired:
            if acquired:  # 다른 대조가 돌고 있으면 이번 주기는 건너뛴다
                _sync(store, load_registry(state_dir), env, now, err)

    app = DashboardApp(store, secrets.token_urlsafe(32), args.interval, _DASHBOARD_DIR, now)
    bind = args.bind or env.get("FORGE_LEDGER_DASHBOARD_BIND", "").strip() or _DEFAULT_BIND
    return serve(app, bind, args.port, sync_once, out, threading.Event())


def _redact_hub_error(message: str, env: Mapping[str, str]) -> str:
    try:
        profiles = load_profiles(env).profiles.values()
        connections = [
            conn for profile in profiles for conn in (profile.tracker_conn, profile.forge_conn, profile.docs_conn)
        ]
    except (ValueError, OSError):
        connections = []
    return redact_connection_error(message, env, connections)


def run_hub(
    args: argparse.Namespace,
    env: Mapping[str, str],
    *,
    now: Callable[[], datetime] = _utc_now,
    out: TextIO = sys.stdout,
    err: TextIO = sys.stderr,
) -> int:
    try:
        if args.command == "sync":
            return _run_sync(args, env, now, out, err)
        if args.command == "status":
            _run_status(args, env, now, out)
            return 0
        if args.command == "dashboard":
            return _run_dashboard(args, env, now, out, err)
        if args.command == "trace":
            return _run_trace(args, env, out, err)
        print("지원하지 않는 명령", file=err)
        return 1
    except UnsupportedError as exc:
        print(_redact_hub_error(str(exc), env), file=err)
        return 5
    except (RepoResolveError, ServiceError) as exc:  # 문구에 주소·토큰이 없는 예외
        print(_redact_hub_error(str(exc), env), file=err)
    except HubInUseError as exc:  # 고정 문구라 주소·토큰이 섞이지 않는다
        print(str(exc), file=err)
    except (OSError, ValueError, sqlite3.Error) as exc:  # 문구에 무엇이 섞일지 모르므로 종류만 남긴다
        print(f"허브 명령 실패: {type(exc).__name__}", file=err)
    return 0 if args.command == "status" else 1
