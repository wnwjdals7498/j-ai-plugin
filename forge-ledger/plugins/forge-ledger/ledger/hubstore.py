"""허브 SQLite 저장소와 등록 목록. SQLite는 다시 만들 수 있는 사본이고, 등록 목록은 DB 밖에 둔다."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Optional, Sequence

from ledger import filelock, oscompat, privacy
from ledger.locations import path_key

WORKSPACE_REPO_ID = 0
SCHEMA_VERSION = 3
DB_NAME = "hub.sqlite3"
REGISTRY_NAME = "hub-repos.json"
LOCK_NAME = "hub-sync.lock"
DB_LOCK_NAME = "hub-db.lock"  # 스키마 확인·재생성 전용. 대조 잠금과 따로 둔다

_REGISTRY_VERSION = 1
_BUSY_TIMEOUT_SECONDS = 10
_IN_USE_TEXT = "허브 DB를 다른 프로세스(대시보드 등)가 쓰는 중. 종료 뒤 다시 실행"

_SCHEMA = (
    """CREATE TABLE source (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL,
        base_url_digest TEXT NOT NULL,
        UNIQUE (kind, base_url_digest)
    )""",
    """CREATE TABLE repo (
        id INTEGER PRIMARY KEY,
        forge TEXT NOT NULL,
        tracker TEXT NOT NULL,
        owner TEXT NOT NULL,
        name TEXT NOT NULL,
        default_branch TEXT NOT NULL DEFAULT '',
        html_url TEXT NOT NULL DEFAULT '',
        local_paths TEXT NOT NULL,
        tracker_workspace TEXT NOT NULL,
        registered_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
        UNIQUE (forge, owner, name)
    )""",
    # 이슈 번호와 Plane 프로젝트 키는 저장소끼리 겹치므로 repo_id까지 묶어 구분한다.
    """CREATE TABLE entity (
        id INTEGER PRIMARY KEY,
        source_id INTEGER NOT NULL,
        repo_id INTEGER NOT NULL,
        kind TEXT NOT NULL,
        ext_key TEXT NOT NULL,
        state TEXT NOT NULL,
        parent_id INTEGER,
        attrs TEXT NOT NULL,
        first_seen_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (source_id, repo_id, kind, ext_key)
    )""",
    """CREATE TABLE sync_run (
        id INTEGER PRIMARY KEY,
        source_id INTEGER NOT NULL,
        repo_id INTEGER NOT NULL,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        result TEXT NOT NULL DEFAULT '',
        api_calls INTEGER NOT NULL DEFAULT 0,
        error_kind TEXT NOT NULL DEFAULT '',
        truncated INTEGER NOT NULL DEFAULT 0,
        cursor TEXT NOT NULL DEFAULT ''
    )""",
    # 작업·커밋·문서 사이의 관계. 원본은 Git 커밋(트레일러)·Plane(`[문서]` 댓글·관계·본문 `차단:` 줄)이다.
    # kind: implements(커밋→작업)·for_doc(커밋→문서)·work_doc(작업→고정 문서)·blocks(선행 작업→후행 작업)
    """CREATE TABLE link (
        repo_id INTEGER NOT NULL REFERENCES repo(id) ON DELETE CASCADE,
        kind TEXT NOT NULL,
        from_kind TEXT NOT NULL,
        from_key TEXT NOT NULL,
        to_kind TEXT NOT NULL,
        to_key TEXT NOT NULL,
        source TEXT NOT NULL,
        extra TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (repo_id, kind, from_kind, from_key, to_kind, to_key, source)
    )""",
    "CREATE INDEX idx_link_to ON link(repo_id, to_kind, to_key)",
    "CREATE INDEX idx_link_from ON link(repo_id, from_kind, from_key)",
)


@dataclass(frozen=True)
class EntityRow:
    kind: str
    ext_key: str
    state: str
    attrs: dict[str, Any]
    parent: Optional[tuple[str, str]] = None  # (부모 kind, 부모 ext_key)


@dataclass(frozen=True)
class EntityView:
    ext_key: str
    state: str
    attrs: dict[str, Any]
    parent_ext_key: Optional[str]


@dataclass(frozen=True)
class RepoRow:
    id: int
    forge: str
    tracker: str
    owner: str
    name: str
    default_branch: str
    html_url: str
    local_paths: tuple[str, ...]
    tracker_workspace: str


@dataclass(frozen=True)
class RunRow:
    source_kind: str
    repo_id: int
    started_at: str
    finished_at: Optional[str]
    result: str
    api_calls: int
    error_kind: str
    truncated: bool = False  # 상한에 닿아 일부를 읽지 못했다
    cursor: str = ""  # 이어서 수집할 지점(forge는 마지막으로 읽은 최신 커밋, tracker는 처음 남은 작업)


@dataclass(frozen=True)
class LinkRow:
    kind: str
    from_kind: str
    from_key: str
    to_kind: str
    to_key: str
    source: str
    extra: str = ""


class HubInUseError(sqlite3.OperationalError):
    """다시 만들 허브 DB를 다른 프로세스가 열고 있어 지우지 못했다(Windows). 문구는 고정이다."""

    def __init__(self, message: str = _IN_USE_TEXT) -> None:  # 인자를 받아야 복사·피클이 된다
        super().__init__(message)


def url_digest(base_url: str) -> str:
    """주소 원문을 저장하지 않기 위한 소스 구분자(sha256 앞 16자)."""
    return hashlib.sha256(base_url.rstrip("/").encode("utf-8")).hexdigest()[:16]


def _make_state_dir(state_dir: Path) -> None:
    privacy.make_dir(state_dir)


@contextmanager
def _exclusive_lock(path: Path) -> Iterator[None]:
    """여러 프로세스(와 스레드)를 한 번에 하나씩 들여보낸다."""
    with filelock.locked(path, blocking=True):
        yield


def _create_private_file(path: Path) -> None:
    """파일이 없을 때만 0600으로 만든다.

    있는 DB 파일을 열었다 닫으면 같은 프로세스의 SQLite 연결이 잡은 POSIX 잠금이 모두 풀린다.
    """
    try:
        fd = privacy.open_file(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return
    os.close(fd)


@contextmanager
def _open(path: Path) -> Iterator[sqlite3.Connection]:
    """작업 하나에 쓰는 연결. 열린 트랜잭션은 COMMIT하지 않으면 닫을 때 버려진다."""
    conn = sqlite3.connect(path, timeout=_BUSY_TIMEOUT_SECONDS, isolation_level=None)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_SECONDS * 1000}")
        conn.execute("PRAGMA journal_mode=WAL")
        if oscompat.IS_NT:
            _protect_db_files(path)
        yield conn
    finally:
        conn.close()


def _protect_db_files(path: Path) -> None:
    """Windows: 본체와 `-wal`·`-shm` 중 있는 것을 좁힌다.

    SQLite는 마지막 연결을 닫을 때 `-wal`·`-shm`을 지우고 다음 연결에서 다시 만들므로 연결마다 적용한다.
    본체는 `O_EXCL`로 만들 때만 좁혀지므로, 이전 버전이 만든 파일도 여기서 좁힌다(6.8).
    """
    for suffix in ("", "-wal", "-shm"):
        target = Path(f"{path}{suffix}")
        if target.exists():
            privacy.protect(target, is_dir=False)


class HubStore:
    def __init__(self, state_dir: Path) -> None:
        _make_state_dir(state_dir)
        self.path = state_dir / DB_NAME
        with _exclusive_lock(state_dir / DB_LOCK_NAME):
            self._ensure_schema()

    def _ensure_schema(self) -> None:
        try:
            if self._init_schema():
                return
        except sqlite3.OperationalError:
            raise  # 잠김·권한·디스크 오류는 파일이 깨진 것이 아니므로 지우지 않는다
        except sqlite3.DatabaseError:
            pass
        if oscompat.IS_NT:
            self._remove_files_or_fail()
        else:
            for suffix in ("", "-wal", "-shm"):
                Path(f"{self.path}{suffix}").unlink(missing_ok=True)
        self._init_schema()

    def _remove_files_or_fail(self) -> None:
        """Windows: 본체를 마지막에 지운다. 하나라도 못 지우면 반쯤 지운 채 계속하지 않는다(6.6)."""
        for suffix in ("-wal", "-shm", ""):
            try:
                Path(f"{self.path}{suffix}").unlink(missing_ok=True)
            except PermissionError as exc:
                raise HubInUseError() from exc

    def _init_schema(self) -> bool:
        """스키마를 맞춘다. 다른 버전의 파일이면 False를 돌려준다."""
        _create_private_file(self.path)
        with _open(self.path) as conn:
            # 이미 맞는 파일이면 쓰기 잠금을 잡지 않는다(대조 중에도 읽기가 바로 열린다).
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version == SCHEMA_VERSION:
                return True
            if version != 0 or conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone() is not None:
                return False
            conn.execute("BEGIN IMMEDIATE")
            (self.path.parent / "hub-worklog.json").unlink(missing_ok=True)
            for statement in _SCHEMA:
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            if oscompat.IS_NT:
                _protect_db_files(self.path)  # 새 DB는 PRAGMA 직후에 없던 -wal·-shm이 쓰기에서 생긴다
            conn.execute("COMMIT")
            return True

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with _open(self.path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")

    def source_id(self, kind: str, base_url: str) -> int:
        digest = url_digest(base_url)
        with self._write() as conn:
            conn.execute("INSERT OR IGNORE INTO source (kind, base_url_digest) VALUES (?, ?)", (kind, digest))
            row = conn.execute(
                "SELECT id FROM source WHERE kind = ? AND base_url_digest = ?", (kind, digest)
            ).fetchone()
            return int(row["id"])

    def last_source(self, repo_id: int, role: str) -> Optional[tuple[int, str]]:
        """저장소와 역할의 마지막 소스 번호와 주소 요약값을 읽는다."""
        with _open(self.path) as conn:
            row = conn.execute(
                """SELECT r.source_id, s.base_url_digest FROM sync_run AS r JOIN source AS s ON s.id = r.source_id
                WHERE r.repo_id = ? AND s.kind = ? ORDER BY r.id DESC LIMIT 1""",
                (repo_id, role),
            ).fetchone()
        return None if row is None else (int(row["source_id"]), str(row["base_url_digest"]))

    def last_source_id(self, repo_id: int, role: str) -> Optional[int]:
        source = self.last_source(repo_id, role)
        return None if source is None else source[0]

    def upsert_repo(
        self,
        owner: str,
        name: str,
        local_path: str,
        tracker_workspace: str,
        *,
        forge: str = "gitea",
        tracker: str = "plane",
    ) -> int:
        with self._write() as conn:
            row = conn.execute(
                "SELECT id, local_paths FROM repo WHERE forge = ? AND owner = ? AND name = ?", (forge, owner, name)
            ).fetchone()
            paths = set(json.loads(row["local_paths"])) if row is not None else set()
            if path_key(local_path) not in map(path_key, paths):
                paths.add(local_path)
            encoded = json.dumps(sorted(paths), ensure_ascii=False)
            if row is None:
                cursor = conn.execute(
                    "INSERT INTO repo (forge, tracker, owner, name, local_paths, tracker_workspace) VALUES (?, ?, ?, ?, ?, ?)",
                    (forge, tracker, owner, name, encoded, tracker_workspace),
                )
                if cursor.lastrowid is None:
                    raise RuntimeError("허브 저장소 쓰기 실패")
                return cursor.lastrowid
            conn.execute(
                "UPDATE repo SET local_paths = ?, tracker_workspace = ?, tracker = ? WHERE id = ?",
                (encoded, tracker_workspace, tracker, row["id"]),
            )
            return int(row["id"])

    def set_repo_meta(self, repo_id: int, default_branch: str, html_url: str) -> None:
        with self._write() as conn:
            conn.execute(
                "UPDATE repo SET default_branch = ?, html_url = ? WHERE id = ?", (default_branch, html_url, repo_id)
            )

    def change_repo_forge(
        self, repo_id: int, path: str, old_forge: str, ref_owner: str, ref_name: str, new_forge: str
    ) -> None:
        """단일 복제본의 역할과 해당 역할의 이력을 원자적으로 바꾼다."""
        with self._write() as conn:
            row = conn.execute("SELECT forge, local_paths FROM repo WHERE id = ?", (repo_id,)).fetchone()
            occupied = conn.execute(
                "SELECT 1 FROM repo WHERE forge = ? AND owner = ? AND name = ? AND id != ?",
                (new_forge, ref_owner, ref_name, repo_id),
            ).fetchone()
            stored = [] if row is None else [path_key(item) for item in json.loads(row["local_paths"])]
            if row is None or row["forge"] != old_forge or stored != [path_key(path)] or occupied:
                raise ValueError("저장소 등록 충돌")
            conn.execute(
                "DELETE FROM entity WHERE repo_id = ? AND source_id IN (SELECT id FROM source WHERE kind = 'forge')",
                (repo_id,),
            )
            conn.execute(
                "DELETE FROM sync_run WHERE repo_id = ? AND source_id IN (SELECT id FROM source WHERE kind = 'forge')",
                (repo_id,),
            )
            # 커밋 엔터티가 지워지므로 그 커밋의 트레일러 관계도 함께 지운다.
            conn.execute("DELETE FROM link WHERE repo_id = ? AND source = 'commit_trailer'", (repo_id,))
            conn.execute(
                "UPDATE repo SET forge = ?, owner = ?, name = ?, default_branch = '', html_url = '' WHERE id = ?",
                (new_forge, ref_owner, ref_name, repo_id),
            )

    def repos(self) -> list[RepoRow]:
        with _open(self.path) as conn:
            rows = conn.execute("SELECT * FROM repo ORDER BY owner, name").fetchall()
        return [
            RepoRow(
                id=row["id"],
                forge=row["forge"],
                tracker=row["tracker"],
                owner=row["owner"],
                name=row["name"],
                default_branch=row["default_branch"],
                html_url=row["html_url"],
                local_paths=tuple(json.loads(row["local_paths"])),
                tracker_workspace=row["tracker_workspace"],
            )
            for row in rows
        ]

    def find_repo_by_path(self, local_path: str) -> Optional[RepoRow]:
        key = path_key(local_path)
        return next((repo for repo in self.repos() if key in map(path_key, repo.local_paths)), None)

    def start_run(self, source_id: int, repo_id: int, now: str) -> int:
        with self._write() as conn:
            cursor = conn.execute(
                "INSERT INTO sync_run (source_id, repo_id, started_at) VALUES (?, ?, ?)", (source_id, repo_id, now)
            )
            if cursor.lastrowid is None:
                raise RuntimeError("허브 저장소 쓰기 실패")
            return cursor.lastrowid

    def finish_run(
        self,
        run_id: int,
        result: str,
        api_calls: int,
        error_kind: str,
        now: str,
        *,
        truncated: bool = False,
        cursor: str = "",
    ) -> None:
        with self._write() as conn:
            conn.execute(
                "UPDATE sync_run SET result = ?, api_calls = ?, error_kind = ?, finished_at = ?, "
                "truncated = ?, cursor = ? WHERE id = ?",
                (result, api_calls, error_kind, now, int(truncated), cursor, run_id),
            )

    def apply_kind(
        self,
        source_id: int,
        repo_id: int,
        kind: str,
        rows: Sequence[EntityRow],
        now: str,
        close_missing: bool = True,
    ) -> None:
        """한 종류의 조회 결과를 한 트랜잭션으로 반영한다. 부모는 먼저 반영돼 있어야 한다."""
        with self._write() as conn:
            for row in rows:
                if row.kind != kind:
                    raise ValueError(f"{kind} 반영에 {row.kind} 행이 섞였다")
                parent_id = None
                if row.parent is not None:
                    found = conn.execute(
                        "SELECT id FROM entity WHERE source_id = ? AND repo_id = ? AND kind = ? AND ext_key = ?",
                        (source_id, repo_id, *row.parent),
                    ).fetchone()
                    if found is None:
                        raise ValueError(f"부모 엔터티가 없다: {row.parent[0]} {row.parent[1]}")
                    parent_id = found["id"]
                conn.execute(
                    """INSERT INTO entity
                        (source_id, repo_id, kind, ext_key, state, parent_id, attrs, first_seen_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (source_id, repo_id, kind, ext_key) DO UPDATE SET
                        state = excluded.state,
                        parent_id = excluded.parent_id,
                        attrs = excluded.attrs,
                        updated_at = excluded.updated_at""",
                    (
                        source_id,
                        repo_id,
                        kind,
                        row.ext_key,
                        row.state,
                        parent_id,
                        json.dumps(row.attrs, ensure_ascii=False),
                        now,
                        now,
                    ),
                )
            if close_missing:
                seen = {row.ext_key for row in rows}
                open_rows = conn.execute(
                    "SELECT id, ext_key FROM entity "
                    "WHERE source_id = ? AND repo_id = ? AND kind = ? AND state = 'open'",
                    (source_id, repo_id, kind),
                ).fetchall()
                conn.executemany(
                    "UPDATE entity SET state = 'closed', updated_at = ? WHERE id = ?",
                    [(now, found["id"]) for found in open_rows if found["ext_key"] not in seen],
                )

    def replace_links(
        self,
        repo_id: int,
        source: str,
        links: Sequence[LinkRow],
        *,
        column: str = "",
        keys: Sequence[str] = (),
    ) -> None:
        """한 원본(source)의 관계를 한 트랜잭션으로 바꾼다.

        `column`이 비어 있으면 이 저장소·원본의 관계를 모두 지우고 다시 넣는다. `from_key`·`to_key`를 주면 그 열이
        `keys`에 있는 관계만 지우고 다시 넣는다(바뀐 작업만 다시 읽은 때).
        """
        if column not in ("", "from_key", "to_key"):
            raise ValueError(f"지원하지 않는 열: {column}")
        with self._write() as conn:
            if not column:
                conn.execute("DELETE FROM link WHERE repo_id = ? AND source = ?", (repo_id, source))
            elif column == "from_key":
                conn.executemany(
                    "DELETE FROM link WHERE repo_id = ? AND source = ? AND from_key = ?",
                    [(repo_id, source, key) for key in keys],
                )
            else:
                conn.executemany(
                    "DELETE FROM link WHERE repo_id = ? AND source = ? AND to_key = ?",
                    [(repo_id, source, key) for key in keys],
                )
            self._insert_links(conn, repo_id, links)

    def prune_links(self, repo_id: int, source: str, column: str, keep: set[str]) -> None:
        """`column`(`from_key`·`to_key`) 값이 `keep`에 없는 이 원본의 관계를 지운다(사라진 작업의 관계 정리)."""
        if column not in ("from_key", "to_key"):
            raise ValueError(f"지원하지 않는 열: {column}")
        with self._write() as conn:
            if column == "from_key":
                found = conn.execute(
                    "SELECT DISTINCT from_key AS key FROM link WHERE repo_id = ? AND source = ?", (repo_id, source)
                ).fetchall()
                conn.executemany(
                    "DELETE FROM link WHERE repo_id = ? AND source = ? AND from_key = ?",
                    [(repo_id, source, row["key"]) for row in found if row["key"] not in keep],
                )
            else:
                found = conn.execute(
                    "SELECT DISTINCT to_key AS key FROM link WHERE repo_id = ? AND source = ?", (repo_id, source)
                ).fetchall()
                conn.executemany(
                    "DELETE FROM link WHERE repo_id = ? AND source = ? AND to_key = ?",
                    [(repo_id, source, row["key"]) for row in found if row["key"] not in keep],
                )

    def add_links(self, repo_id: int, links: Sequence[LinkRow]) -> None:
        """이미 있는 관계는 그대로 두고 없는 것만 더한다(커밋은 바뀌지 않으므로 트레일러 관계는 쌓기만 한다)."""
        with self._write() as conn:
            self._insert_links(conn, repo_id, links)

    @staticmethod
    def _insert_links(conn: sqlite3.Connection, repo_id: int, links: Sequence[LinkRow]) -> None:
        conn.executemany(
            "INSERT OR REPLACE INTO link (repo_id, kind, from_kind, from_key, to_kind, to_key, source, extra) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (repo_id, link.kind, link.from_kind, link.from_key, link.to_kind, link.to_key, link.source, link.extra)
                for link in links
            ],
        )

    def links(
        self,
        repo_id: int,
        *,
        kind: Optional[str] = None,
        from_kind: Optional[str] = None,
        from_key: Optional[str] = None,
        to_kind: Optional[str] = None,
        to_key: Optional[str] = None,
    ) -> list[LinkRow]:
        """조건에 맞는 관계. 정렬이 정해져 있어 같은 내용이면 같은 순서다."""
        # 값이 None이면 그 조건은 건너뛴다(`? IS NULL OR 열 = ?`). 열 이름을 문자열로 이어 붙이지 않는다.
        with _open(self.path) as conn:
            rows = conn.execute(
                """SELECT kind, from_kind, from_key, to_kind, to_key, source, extra FROM link
                WHERE repo_id = ?
                  AND (? IS NULL OR kind = ?) AND (? IS NULL OR from_kind = ?) AND (? IS NULL OR from_key = ?)
                  AND (? IS NULL OR to_kind = ?) AND (? IS NULL OR to_key = ?)
                ORDER BY kind, from_kind, from_key, to_kind, to_key, source""",
                (
                    repo_id,
                    kind,
                    kind,
                    from_kind,
                    from_kind,
                    from_key,
                    from_key,
                    to_kind,
                    to_kind,
                    to_key,
                    to_key,
                ),
            ).fetchall()
        return [
            LinkRow(
                row["kind"],
                row["from_kind"],
                row["from_key"],
                row["to_kind"],
                row["to_key"],
                row["source"],
                row["extra"],
            )
            for row in rows
        ]

    def find_entities(self, repo_id: int, kind: str, key_prefix: str = "") -> list[EntityView]:
        """`ext_key`가 `key_prefix`로 시작하는 엔터티(모든 상태). 접두어가 비면 전부다."""
        escaped = key_prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        with _open(self.path) as conn:
            rows = conn.execute(
                """SELECT e.ext_key, e.state, e.attrs, p.ext_key AS parent_ext_key
                FROM entity AS e LEFT JOIN entity AS p ON p.id = e.parent_id
                WHERE e.repo_id = ? AND e.kind = ? AND e.ext_key LIKE ? ESCAPE '\\' ORDER BY e.ext_key""",
                (repo_id, kind, escaped + "%"),
            ).fetchall()
        return [
            EntityView(row["ext_key"], row["state"], json.loads(row["attrs"]), row["parent_ext_key"]) for row in rows
        ]

    def retire_worklog(self, source_id: int, seen: set[str], months: set[str], now: str) -> int:
        """조회한 달에서 사라진 기록만 삭제 상태로 바꾼다."""
        with self._write() as conn:
            rows = conn.execute(
                "SELECT id, ext_key, json_extract(attrs, '$.month') AS month FROM entity "
                "WHERE source_id = ? AND repo_id = ? AND kind = 'worklog' AND state = 'open'",
                (source_id, WORKSPACE_REPO_ID),
            ).fetchall()
            deleted = [(now, row["id"]) for row in rows if row["month"] in months and row["ext_key"] not in seen]
            conn.executemany("UPDATE entity SET state = 'deleted', updated_at = ? WHERE id = ?", deleted)
            return len(deleted)

    def retire_other_worklog_sources(self, source_id: int, now: str) -> None:
        """전체 수집이 성공한 뒤 이전 소스의 열린 일지를 삭제 상태로 바꾼다."""
        with self._write() as conn:
            conn.execute(
                "UPDATE entity SET state = 'deleted', updated_at = ? "
                "WHERE repo_id = ? AND kind = 'worklog' AND state = 'open' AND source_id != ?",
                (now, WORKSPACE_REPO_ID, source_id),
            )

    def close_other_sources(self, source_id: int, repo_id: int, kind: str, now: str) -> None:
        """서버 주소가 바뀌기 전의 같은 종류 소스에 남은, 이 저장소·kind의 열린 행을 닫는다."""
        with self._write() as conn:
            conn.execute(
                """UPDATE entity SET state = 'closed', updated_at = ?
                WHERE repo_id = ? AND kind = ? AND state = 'open' AND source_id IN (
                    SELECT old.id FROM source AS old JOIN source AS cur ON cur.kind = old.kind
                    WHERE cur.id = ? AND old.id != cur.id
                )""",
                (now, repo_id, kind, source_id),
            )

    def entities(self, repo_id: int, kind: str, states: Optional[Sequence[str]] = ("open",)) -> list[EntityView]:
        """`states`가 None이면 모든 상태를 돌려준다."""
        with _open(self.path) as conn:
            rows = conn.execute(
                """SELECT e.ext_key, e.state, e.attrs, p.ext_key AS parent_ext_key
                FROM entity AS e LEFT JOIN entity AS p ON p.id = e.parent_id
                WHERE e.repo_id = ? AND e.kind = ? ORDER BY e.id""",
                (repo_id, kind),
            ).fetchall()
        return [
            EntityView(row["ext_key"], row["state"], json.loads(row["attrs"]), row["parent_ext_key"])
            for row in rows
            if states is None or row["state"] in states
        ]

    def last_run(self, repo_id: int, source_kind: str) -> Optional[RunRow]:
        """끝나지 않은 실행도 포함한 마지막 실행."""
        return self._latest_run(repo_id, source_kind, good_only=False)

    def last_good_run(self, repo_id: int, source_kind: str) -> Optional[RunRow]:
        return self._latest_run(repo_id, source_kind, good_only=True)

    def _latest_run(self, repo_id: int, source_kind: str, good_only: bool) -> Optional[RunRow]:
        with _open(self.path) as conn:
            row = conn.execute(
                """SELECT r.* FROM sync_run AS r JOIN source AS s ON s.id = r.source_id
                WHERE r.repo_id = ? AND s.kind = ? AND (? = 0 OR r.result IN ('ok', 'partial'))
                ORDER BY r.id DESC LIMIT 1""",
                (repo_id, source_kind, int(good_only)),
            ).fetchone()
        if row is None:
            return None
        return RunRow(
            source_kind=source_kind,
            repo_id=row["repo_id"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            result=row["result"],
            api_calls=row["api_calls"],
            error_kind=row["error_kind"],
            truncated=bool(row["truncated"]),
            cursor=row["cursor"],
        )


def load_registry(state_dir: Path) -> list[str]:
    """등록된 로컬 경로. 파일이 없거나 형식이 다르면 빈 목록이다."""
    try:
        data = json.loads((state_dir / REGISTRY_NAME).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return []
    if not isinstance(data, dict) or data.get("version") != _REGISTRY_VERSION:
        return []
    paths = data.get("paths")
    if not isinstance(paths, list) or not all(isinstance(item, str) for item in paths):
        return []
    return list(paths)


def save_registry(state_dir: Path, paths: Sequence[str]) -> None:
    """임시 파일을 0600으로 만들어 쓴 뒤 바꿔치기한다(읽는 쪽이 쓰다 만 파일을 보지 않게)."""
    _make_state_dir(state_dir)
    tmp = state_dir / f".{REGISTRY_NAME}.{uuid.uuid4().hex}.tmp"
    fd = privacy.open_file(tmp, os.O_CREAT | os.O_WRONLY | os.O_EXCL)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"version": _REGISTRY_VERSION, "paths": sorted(set(paths))}, fh, ensure_ascii=False)
        oscompat.replace_file(tmp, state_dir / REGISTRY_NAME)
    finally:
        oscompat.discard_temp(tmp)
