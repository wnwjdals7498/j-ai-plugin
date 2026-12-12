"""클라이언트와 어댑터 생성."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional, Union

from ledger.adapters import ForgeAdapter, PmAdapter
from ledger.errors import OutlineError
from ledger.flows import SecretFound
from ledger.gitea import GiteaClient, GiteaSettings
from ledger.gitlab import GitLabClient, GitLabSettings
from ledger.outline import OutlineClient
from ledger.outline_documents import OutlineDocuments
from ledger.plane import PlaneClient, PlaneSettings
from ledger.plane_documents import PlaneDocuments
from ledger.plane_migration import PlaneMigration
from ledger.plane_tracker import PlaneTracker
from ledger.profiles import Connection
from ledger.ratelimit import make_shared_limiter
from ledger.secrets import find_secrets
from ledger.settings import RepoSettings

CAPABILITIES = frozenset({"work", "hub", "documents", "plan_admin", "migration"})


def connection_env(conn: Connection, env: Mapping[str, str]) -> dict[str, str]:
    result = dict(env)
    prefix = {
        "plane": "FORGE_LEDGER_PLANE",
        "gitea": "FORGE_LEDGER_GITEA",
        "gitlab": "FORGE_LEDGER_GITLAB",
        "outline": "FORGE_LEDGER_OUTLINE",
    }.get(conn.kind)
    if prefix:
        if conn.url:
            result[prefix + "_URL"] = conn.url
        if conn.kind == "plane" and conn.workspace:
            result[prefix + "_WORKSPACE"] = conn.workspace
        if conn.token_env:
            result[prefix + "_TOKEN"] = env.get(conn.token_env, "")
    return result


_PLAINTEXT_HOSTS_ENV = "FORGE_LEDGER_OUTLINE_PLAINTEXT_HOSTS"


def make_outline(settings: RepoSettings, env: Mapping[str, str]) -> OutlineDocuments:
    """`docs: outline` 저장소의 Outline 문서 작업기. 주소·키는 연결 프로필 또는 환경 변수에서 읽는다.

    평문 `http://` 허용 호스트는 프로필의 `allow_plaintext_hosts`와 환경 변수
    `FORGE_LEDGER_OUTLINE_PLAINTEXT_HOSTS`(쉼표로 구분)의 합집합이다. 어느 쪽에도 없으면 평문 주소는 거부된다.
    """
    conn_env = connection_env(settings.docs_conn, env)
    url = conn_env.get("FORGE_LEDGER_OUTLINE_URL", "").strip()
    token = conn_env.get("FORGE_LEDGER_OUTLINE_TOKEN", "").strip()
    if not url or not token:
        raise OutlineError("설정 없음: FORGE_LEDGER_OUTLINE_URL, FORGE_LEDGER_OUTLINE_TOKEN")
    hosts = [h.strip() for h in env.get(_PLAINTEXT_HOSTS_ENV, "").split(",") if h.strip()]
    hosts.extend(settings.docs_conn.allow_plaintext_hosts)
    limiter = make_shared_limiter(url, token, env, per_minute=60)
    client = OutlineClient(url, token, allow_plaintext_hosts=hosts, limiter=limiter)
    return OutlineDocuments(client, settings.docs_collection)


def make_plane_client(url: str, workspace: str, token: str, env: Mapping[str, str]) -> PlaneClient:
    limiter = make_shared_limiter(url, token, env, per_minute=50)
    return PlaneClient(PlaneSettings(url, workspace, token), limiter=limiter)


@dataclass(frozen=True)
class TrackerBundle:
    client: PlaneClient
    tracker: PlaneTracker
    documents: PlaneDocuments
    migration: PlaneMigration
    capabilities: frozenset[str]


def make_tracker(
    kind: Union[str, RepoSettings],
    env: Mapping[str, str],
    *,
    templates: Optional[Path] = None,
    check_workspace: bool = False,
) -> TrackerBundle:
    if isinstance(kind, RepoSettings):
        env = connection_env(kind.tracker_conn, env)
        kind = kind.tracker
    if kind != "plane":
        raise ValueError(f"지원하지 않는 작업 추적기: {kind}")
    settings = PlaneSettings.from_env(env)
    if check_workspace:
        found = find_secrets(settings.workspace)
        if found:
            raise SecretFound(f"비밀값 감지: {', '.join(found)}")
    client = make_plane_client(settings.base_url, settings.workspace, settings.token, env)
    return TrackerBundle(
        client, PlaneTracker(client), PlaneDocuments(client, templates), PlaneMigration(client), CAPABILITIES
    )


def forge_credentials(kind: str, env: Mapping[str, str]) -> tuple[str, str]:
    prefix = {"gitea": "FORGE_LEDGER_GITEA", "gitlab": "FORGE_LEDGER_GITLAB"}.get(kind)
    if prefix is None:
        raise ValueError(f"지원하지 않는 저장소: {kind}")
    return env.get(prefix + "_URL", "").strip(), env.get(prefix + "_TOKEN", "").strip()


def make_forge(kind: Union[str, RepoSettings], env: Mapping[str, str]) -> tuple[Optional[ForgeAdapter], str]:
    if isinstance(kind, RepoSettings):
        env = connection_env(kind.forge_conn, env)
        kind = kind.forge
    url, token = forge_credentials(kind, env)
    if not url or not token:
        return None, url
    limiter = make_shared_limiter(url, token, env, per_minute=120)
    if kind == "gitlab":
        return GitLabClient(GitLabSettings(url, token), limiter=limiter), url
    return GiteaClient(GiteaSettings(url, token), limiter=limiter), url


def make_pm(kind: Union[str, RepoSettings], env: Mapping[str, str], workspace: str) -> tuple[Optional[PmAdapter], str]:
    if isinstance(kind, RepoSettings):
        env = connection_env(kind.tracker_conn, env)
        workspace = kind.tracker_conn.workspace or workspace
        kind = kind.tracker
    if kind != "plane":
        raise ValueError(f"지원하지 않는 작업 관리: {kind}")
    url = env.get("FORGE_LEDGER_PLANE_URL", "").strip()
    token = env.get("FORGE_LEDGER_PLANE_TOKEN", "").strip()
    if not workspace or not url or not token:
        return None, url
    return make_plane_client(url, workspace, token, env), url
