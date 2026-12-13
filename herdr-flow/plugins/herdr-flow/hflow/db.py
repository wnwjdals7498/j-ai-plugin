"""큐 저장소: SQLite(WAL) 파일 위치, 연결, 스키마, 쓰기 트랜잭션.

저장 위치는 `flow_dir()` 한 곳에서 정한다(컨테이너 모드는 이 폴더만 RW로 마운트하면 된다).
  1. 환경 변수 `HFLOW_DIR`
  2. 대상 저장소의 원본 폴더 `.herdr-flow/` (`git rev-parse --git-common-dir`; worktree에서도 같은 폴더)
  3. git이 아니면 현재 폴더의 `.herdr-flow/`
폴더 안에 `.gitignore`(`*`)를 만들어 대상 저장소를 더럽히지 않는다.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import os
from pathlib import Path
import sqlite3
import subprocess
import time

from . import proc
from .util import TEXT

SCHEMA_VERSION = 1
DB_NAME = 'queue.db'
DECISIONS_LOG = 'decisions.log'
DIR_NAME = '.herdr-flow'

# 설계서 4.2 스키마 + 2단계 추가(tasks.report_*, proposals 초안 열, 허용 요청·토큰, meta).
STATEMENTS = [
    """CREATE TABLE IF NOT EXISTS tasks (
  task_id          TEXT PRIMARY KEY,
  parent_id        TEXT,
  type             TEXT NOT NULL CHECK (type IN ('PLAN','RESEARCH','EDIT','DELETE','VERIFY')),
  status           TEXT NOT NULL CHECK (status IN
                     ('PENDING','IN_PROGRESS','DONE','FAILED_RETRYABLE',
                      'FAILED_FATAL','NEEDS_HUMAN','CANCELLED')),
  priority         INTEGER NOT NULL DEFAULT 100,
  size_budget      TEXT NOT NULL CHECK (size_budget IN ('S','M','L')),
  spec_path        TEXT NOT NULL,
  target_scope     TEXT NOT NULL,
  acceptance       TEXT,
  summary          TEXT CHECK (length(summary) <= 30),
  error_code       TEXT,
  outputs          TEXT,
  decision_doc     TEXT,
  human_decision   TEXT,
  detail_log       TEXT,
  handoff_note     TEXT,
  worker_id        TEXT,
  lease_expires_at TEXT,
  attempt          INTEGER NOT NULL DEFAULT 0,
  max_attempts     INTEGER NOT NULL DEFAULT 3,
  handoff_count    INTEGER NOT NULL DEFAULT 0,
  next_attempt_at  TEXT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL,
  report_kind      TEXT CHECK (report_kind IN ('FINISH','FAIL','HANDOFF','HUMAN')),
  report_at        TEXT
)""",
    """CREATE TABLE IF NOT EXISTS task_deps (
  task_id    TEXT NOT NULL REFERENCES tasks(task_id),
  depends_on TEXT NOT NULL REFERENCES tasks(task_id),
  PRIMARY KEY (task_id, depends_on)
)""",
    """CREATE TABLE IF NOT EXISTS proposals (
  proposal_id   TEXT PRIMARY KEY,
  from_task     TEXT NOT NULL REFERENCES tasks(task_id),
  spec_path     TEXT NOT NULL,
  target_scope  TEXT NOT NULL,
  reason        TEXT CHECK (length(reason) <= 60),
  status        TEXT NOT NULL CHECK (status IN ('OPEN','ACCEPTED','REJECTED')),
  created_at    TEXT NOT NULL,
  type          TEXT NOT NULL DEFAULT 'EDIT' CHECK (type IN ('PLAN','RESEARCH','EDIT','DELETE','VERIFY')),
  size_budget   TEXT NOT NULL DEFAULT 'M' CHECK (size_budget IN ('S','M','L')),
  acceptance    TEXT,
  depends_on    TEXT,
  priority      INTEGER NOT NULL DEFAULT 100,
  accepted_task TEXT,
  decided_at    TEXT,
  decision_reason TEXT
)""",
    """CREATE TABLE IF NOT EXISTS events (
  event_id   INTEGER PRIMARY KEY AUTOINCREMENT,
  ts         TEXT NOT NULL,
  task_id    TEXT,
  actor      TEXT NOT NULL,
  type       TEXT NOT NULL,
  payload    TEXT
)""",
    """CREATE TABLE IF NOT EXISTS sessions (
  session_id    TEXT PRIMARY KEY,
  role          TEXT NOT NULL CHECK (role IN ('main','sub')),
  task_id       TEXT,
  started_at    TEXT NOT NULL,
  ended_at      TEXT,
  peak_ctx_pct  REAL,
  input_tokens  INTEGER,
  output_tokens INTEGER,
  end_reason    TEXT
)""",
    """CREATE TABLE IF NOT EXISTS permission_requests (
  req_id        TEXT PRIMARY KEY,
  task_id       TEXT NOT NULL REFERENCES tasks(task_id),
  action        TEXT NOT NULL,
  target        TEXT NOT NULL,
  reason        TEXT,
  status        TEXT NOT NULL CHECK (status IN ('OPEN','PERMITTED','DENIED')),
  created_at    TEXT NOT NULL,
  decided_at    TEXT,
  decided_by    TEXT,
  decision_reason TEXT
)""",
    """CREATE TABLE IF NOT EXISTS permit_tokens (
  token_id   INTEGER PRIMARY KEY AUTOINCREMENT,
  req_id     TEXT NOT NULL REFERENCES permission_requests(req_id),
  task_id    TEXT NOT NULL,
  action     TEXT NOT NULL,
  scope      TEXT NOT NULL,
  uses_left  INTEGER NOT NULL CHECK (uses_left >= 0),
  expires_at TEXT NOT NULL,
  created_at TEXT NOT NULL,
  used_at    TEXT
)""",
    """CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
)""",
    'CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status)',
    'CREATE INDEX IF NOT EXISTS idx_deps_on ON task_deps(depends_on)',
    'CREATE INDEX IF NOT EXISTS idx_events_task ON events(task_id, event_id)',
    'CREATE INDEX IF NOT EXISTS idx_permit_task ON permit_tokens(task_id, action)',
    """CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'events는 추가만 할 수 있다'); END""",
    """CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'events는 추가만 할 수 있다'); END""",
]


# ---- 위치 ------------------------------------------------------------------

def _git(cwd, *args):
    try:
        result = proc.run(['git', '-C', str(cwd)] + list(args), capture_output=True, timeout=15, **TEXT)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def _cwd(cwd):
    return Path(cwd) if cwd is not None else Path.cwd()


def flow_dir(cwd=None, env=None):
    """큐 파일들이 있는 폴더(만들지는 않는다)."""
    env = os.environ if env is None else env
    override = env.get('HFLOW_DIR')
    if override:
        return Path(os.path.expandvars(override)).expanduser()
    base = _cwd(cwd)
    common = _git(base, 'rev-parse', '--git-common-dir')
    if common:
        common_path = Path(common)
        if not common_path.is_absolute():
            common_path = base / common_path
        common_path = Path(os.path.abspath(common_path))
        if common_path.name == '.git':
            return common_path.parent / DIR_NAME
        return common_path / 'herdr-flow'  # 맨 저장소·분리된 git 폴더는 git 폴더 안에 둔다
    return base / DIR_NAME


def work_root(cwd=None, env=None):
    """경로 검사 기준인 작업 폴더. `HFLOW_ROOT` > git 최상위(worktree면 그 worktree) > 현재 폴더."""
    env = os.environ if env is None else env
    override = env.get('HFLOW_ROOT')
    if override:
        return Path(os.path.expandvars(override)).expanduser()
    base = _cwd(cwd)
    top = _git(base, 'rev-parse', '--show-toplevel')
    return Path(top) if top else base


def ensure_dir(path):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    ignore = path / '.gitignore'
    if not ignore.exists():
        try:
            ignore.write_text('*\n', encoding='utf-8')
        except OSError:
            pass
    return path


# ---- 시간 ------------------------------------------------------------------

def to_iso(value=None):
    """UTC `2026-12-12T03:04:05.123Z`. 문자열 길이가 같아 사전순 비교가 시간순이다."""
    if value is None:
        value = dt.datetime.now(dt.timezone.utc)
    if isinstance(value, str):
        return value
    if value.tzinfo is None:
        value = value.astimezone()
    return value.astimezone(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'


def from_iso(text):
    return dt.datetime.strptime(text, '%Y-%m-%dT%H:%M:%S.%fZ').replace(tzinfo=dt.timezone.utc)


def add_seconds(value, seconds):
    base = from_iso(value) if isinstance(value, str) else value
    return to_iso(base + dt.timedelta(seconds=seconds))


# ---- 연결·스키마 -----------------------------------------------------------

def connect(flow, busy_timeout=30):
    """WAL 연결을 열고 스키마를 맞춘다. 쓰기는 `write_txn`으로 감싼다."""
    flow = ensure_dir(flow)
    conn = sqlite3.connect(str(flow / DB_NAME), timeout=busy_timeout, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA busy_timeout = %d' % int(busy_timeout * 1000))
    conn.execute('PRAGMA foreign_keys = ON')
    _enable_wal(conn, busy_timeout)
    conn.execute('PRAGMA synchronous = NORMAL')
    _init_schema(conn)
    return conn


def _enable_wal(conn, busy_timeout):
    """여러 프로세스가 동시에 처음 열 때 생기는 잠금 오류만 다시 시도한다."""
    deadline = time.monotonic() + busy_timeout
    while True:
        try:
            conn.execute('PRAGMA journal_mode = WAL').fetchone()
            return
        except sqlite3.OperationalError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


def _init_schema(conn):
    if conn.execute('PRAGMA user_version').fetchone()[0] >= SCHEMA_VERSION:
        return
    with write_txn(conn):
        if conn.execute('PRAGMA user_version').fetchone()[0] >= SCHEMA_VERSION:
            return
        for statement in STATEMENTS:
            conn.execute(statement)
        conn.execute('PRAGMA user_version = %d' % SCHEMA_VERSION)


@contextlib.contextmanager
def write_txn(conn):
    """즉시 쓰기 잠금을 잡는 트랜잭션. 이미 트랜잭션 안이면 바깥 것에 합류한다."""
    if conn.in_transaction:
        yield conn
        return
    conn.execute('BEGIN IMMEDIATE')
    try:
        yield conn
    except BaseException:
        conn.execute('ROLLBACK')
        raise
    conn.execute('COMMIT')


def next_id(conn, prefix, width=3):
    """`T-001`처럼 접두사별 순번 id. 쓰기 트랜잭션 안에서 부른다."""
    key = 'seq.' + prefix
    conn.execute('INSERT OR IGNORE INTO meta(key, value) VALUES (?, ?)', (key, '0'))
    conn.execute('UPDATE meta SET value = CAST(value AS INTEGER) + 1 WHERE key = ?', (key,))
    number = int(conn.execute('SELECT value FROM meta WHERE key = ?', (key,)).fetchone()[0])
    return '%s-%0*d' % (prefix, width, number)
