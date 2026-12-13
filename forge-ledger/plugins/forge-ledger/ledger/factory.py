"""클라이언트와 어댑터 생성."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional, Union

from ledger.adapters import DocDetail, DocHubSource, DocSummary, DocWatch, ForgeAdapter, PmAdapter
from ledger.errors import OutlineError
from ledger.flows import SecretFound
from ledger.gitea import GiteaClient, GiteaSettings
from ledger.gitlab import GitLabClient, GitLabSettings
from ledger.outline import OutlineClient, OutlineDoc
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


def make_outline_client(settings: RepoSettings, env: Mapping[str, str]) -> OutlineClient:
    """`docs: outline` 저장소의 Outline 클라이언트. 주소·키는 연결 프로필 또는 환경 변수에서 읽는다.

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
    return OutlineClient(url, token, allow_plaintext_hosts=hosts, limiter=limiter)


def make_outline(settings: RepoSettings, env: Mapping[str, str]) -> OutlineDocuments:
    """`docs: outline` 저장소의 Outline 문서 작업기."""
    return OutlineDocuments(make_outline_client(settings, env), settings.docs_collection)


class OutlineDocWatch:
    """`work`가 고정 문서의 현재 버전과 `[반영]` 기록을 읽는 Outline 어댑터(읽기 전용).

    한 번의 실행 안에서 문서를 한 번만 읽도록 문서별로 기억한다(`latest`와 `has_stamp`가 같은 문서를 다시 읽지 않는다).
    """

    def __init__(self, client: OutlineClient) -> None:
        self._client = client
        self._docs: dict[str, OutlineDoc] = {}

    def _doc(self, doc_id: str) -> OutlineDoc:
        if doc_id not in self._docs:
            self._docs[doc_id] = self._client.get_document(doc_id)
        return self._docs[doc_id]

    def latest(self, doc_id: str) -> tuple[int, str]:
        doc = self._doc(doc_id)
        return doc.revision, doc.sha256

    def has_stamp(self, doc_id: str, commit: str, work_code: str) -> bool:
        # `ledger doc stamp`가 남기는 `[반영] <커밋 7자> <작업 코드> (<urlId>@<rev>)` 줄과 같은 머리말이다.
        head = f"[반영] {commit.strip().lower()[:7]} {work_code} ("
        return any(c.text.strip().startswith(head) for c in self._client.list_comments(self._doc(doc_id).id))


class OutlineDocHub:
    """허브가 Outline 컬렉션의 문서 메타데이터를 읽는 어댑터(읽기 전용). 호출 수는 `calls`로 센다."""

    def __init__(self, client: OutlineClient) -> None:
        self._client = client
        self.calls = 0

    def find_collection(self, name_or_id: str) -> tuple[str, str]:
        try:
            return self._client.find_collection(name_or_id)
        finally:
            self.calls = self._client.calls

    def list_documents(self, collection_id: str) -> list[DocSummary]:
        try:
            docs = self._client.list_documents(collection_id)
        finally:
            self.calls = self._client.calls
        return [DocSummary(d.url_id, d.id, d.title, d.revision, d.updated_at) for d in docs]

    def get_document(self, doc_id: str) -> DocDetail:
        try:
            doc = self._client.get_document(doc_id)
        finally:
            self.calls = self._client.calls
        return DocDetail(doc.url_id, doc.id, doc.title, doc.revision, doc.updated_at, doc.text)


def make_doc_hub(settings: RepoSettings, env: Mapping[str, str]) -> tuple[Optional[DocHubSource], str]:
    """허브의 문서 수집기와 서버 주소. 주소나 키가 없으면 `(None, 주소)`다."""
    conn_env = connection_env(settings.docs_conn, env)
    url = conn_env.get("FORGE_LEDGER_OUTLINE_URL", "").strip()
    if not url or not conn_env.get("FORGE_LEDGER_OUTLINE_TOKEN", "").strip():
        return None, url
    return OutlineDocHub(make_outline_client(settings, env)), url


def make_doc_watch(settings: RepoSettings, env: Mapping[str, str]) -> Optional[DocWatch]:
    """문서 변경 경고에 쓸 문서 조회기. `docs: outline`이 아니면 `None`이다."""
    if settings.docs != "outline":
        return None
    return OutlineDocWatch(make_outline_client(settings, env))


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
