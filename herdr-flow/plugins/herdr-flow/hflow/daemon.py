"""제어 데몬(설계서 3.1·12장): 코드가 배정·리스·멈춤 감지·병합 관문·재시도·이벤트·세션 실행을 맡고, LLM은 이벤트 때만 부른다.

한 번의 `tick()`이 다음을 순서대로 한다.
  1. 살아 있는 세션 지켜보기: 출력 활동이 있으면 리스를 연장하고(LLM 하트비트 없음), `IDLE_TIMEOUT` 동안 조용하면 강제 종료한다.
  2. 끝난 세션 처리: 종료 보고(`report_kind`)로 갈라 `FINISH`면 병합 관문, 보고 없이 죽었으면 실패 기록.
  3. 병합 관문 결과 거두기와 보류(`DEFERRED`) 재시도, 재시작 뒤 보고만 남은 작업 처리.
  4. 만료 리스 회수, 백오프 끝난 재시도 복귀, 취소 연쇄.
  5. 배정: 실행 가능한 작업에 `MAX_WORKERS` 안에서 모델 선택 -> 리스 -> worktree -> 서브 기동.
     폴더 신뢰·승인 창에서 멈춘 herdr 패널은 닫지 않고 남겨(`parked`) 사람이 누르면 같은 패널에서 이어 간다(자동 승인 없음).
  6. 메인 호출: 이벤트를 `EVENT_COALESCE` 동안 모아 비상주 메인 1회(L2 권한 요청은 기다리지 않고 따로), `QUEUE_DRAINED` 최종 보고.
시계·잠자기·백엔드·모델 선택·훅 점검·병합 관문 실행기를 모두 바꿔 끼울 수 있어서 가짜 세션과 가짜 시계로 전 수명주기를 시험한다.
데몬은 저장소 하나에 하나만 뜬다(`<큐 폴더>/daemon.lock`).
"""
from __future__ import annotations

import concurrent.futures
import contextlib
import datetime as dt
import json
import os
from pathlib import Path
import re
import sys
import threading
import traceback
import uuid

from . import container, context, db, dispatch, filelock, guard, guard_hosts, prompts, sessions
from .merge_gate import MergeGate
from .queue_daemon import DaemonQueue, LeaseError
from .queue_ops import QueueError
from .util import expand, process_start
from .worktree import Worktrees

STATE_FILE = 'daemon-state.json'
LOCK_FILE = 'daemon.lock'
STOP_FILE = 'daemon.stop'
RUNS_DIR = 'runs'
REPORTS_DIR = 'reports'

# 메인 세션을 부르는 신호. `transition` 이벤트는 to가 NEEDS_HUMAN·FAILED_FATAL일 때만(메인 자신의 전이는 제외).
MAIN_SIGNALS = ('PERMISSION_ESCALATED', 'PROPOSALS_PENDING', 'DEPENDENCY_FAILED', 'HUMAN_DECISION_RECEIVED',
                'QUEUE_DRAINED', 'DOCUMENT_REGISTERED', 'GATE_STUCK')

HOLD_BACKOFF = (60, 300, 600)   # 초. 빈 패널·승인 창을 기다리며 다시 시도하는 간격
TRUST_ACTION = ('그 계정(CLAUDE_CONFIG_DIR)으로 원본 저장소에서 `claude`를 한 번 실행해 폴더 신뢰 창을 직접 확인한다'
                '(worktree는 원본 저장소의 신뢰를 따른다). 데몬은 대신 승인하지 않는다')
HOLD_ACTIONS = {'NO_SLOT': 'subs 탭의 패널을 하나 닫는다', 'TRUST_PROMPT': TRUST_ACTION, 'BLOCKED': TRUST_ACTION}
PARK_ACTIONS = {
    'TRUST_PROMPT': '패널 %s(subs 탭)의 폴더 신뢰 창에서 경로를 확인하고 직접 승인한다. 데몬은 대신 승인하지 않고, 승인하면 같은 패널에서 이어 간다',
    'BLOCKED': '패널 %s(subs 탭)에 뜬 승인 창을 읽고 직접 응답한다. 데몬은 대신 승인하지 않고, 응답하면 같은 패널에서 이어 간다',
}
WAIT = object()                 # 메인을 지금은 못 띄운다(실패가 아니다)


class DaemonRunning(RuntimeError):
    """같은 저장소에서 이미 다른 데몬이 돌고 있다."""


@contextlib.contextmanager
def daemon_lock(flow):
    """데몬 하나만 돌게 하는 잠금. 프로세스가 죽으면 OS가 풀어 준다."""
    path = Path(flow) / LOCK_FILE
    try:
        with filelock.locked(path, timeout=0):
            yield
    except filelock.LockTimeout:
        raise DaemonRunning('이 저장소에서 데몬이 이미 돌고 있다(%s)' % path)


def is_running(flow):
    """다른 프로세스가 데몬 잠금을 쥐고 있는가."""
    try:
        with filelock.locked(Path(flow) / LOCK_FILE, timeout=0):
            return False
    except filelock.LockTimeout:
        return True


def permission_path(path):
    """Claude Code 권한 규칙의 절대 경로 표기: `//<경로>`, Windows 드라이브는 `//c/...`."""
    text = Path(path).resolve().as_posix()
    if re.match(r'^[A-Za-z]:', text):
        text = '/' + text[0].lower() + text[2:]
    return '/' + text


def hflow_command(env=None):
    """세션 지시문에 적을 hflow 실행 명령 문자열(`<python> <scripts/hflow.py>`)."""
    python = guard_hosts.python_command(env) or ['python']
    script = (Path(__file__).resolve().parent.parent / 'scripts' / 'hflow.py').as_posix()
    return ' '.join(shell_word(p) for p in [python[0].replace('\\', '/')] + list(python[1:]) + [script])


def shell_word(text):
    """Git Bash·PowerShell·sh가 같은 뜻으로 읽는 단어. Windows 경로는 `/`로 적는다(bash는 `\\`를 먹는다)."""
    return text if re.fullmatch(r'[A-Za-z0-9_./:+-]+', text) else '"%s"' % text


def unhandled_ids(open_ids, offers, limit):
    """열린 제안 중 메인에 올린 횟수가 `limit`에 닿은 것(더는 다시 올리지 않는다)."""
    return [pid for pid in open_ids if offers.get(pid, 0) >= limit]


def _utc():
    return dt.datetime.now(dt.timezone.utc)


class Run:
    """살아 있는 세션 하나."""

    def __init__(self, kind, session_id, task_id, worker, handle, started, spec):
        self.kind = kind                # sub | main | perm
        self.session_id = session_id
        self.task_id = task_id
        self.worker = worker
        self.handle = handle
        self.started = started
        self.last_activity = started
        self.last_token = None
        self.closed_at = None           # 종료 보고·전이 뒤 스스로 끝나기를 기다리기 시작한 시각
        self.spec = spec
        self.bundle_last = 0            # 메인: 이 세션이 맡은 마지막 이벤트 id
        self.bundle = []                # 메인: 이 세션이 맡은 이벤트들
        self.report_path = None
        self.reason = None              # 강제 종료한 이유
        self.ctx_tokens = None          # 컨텍스트 실측(마지막 요청의 입력 토큰)과 사용률(%). 측정 전에는 None
        self.ctx_pct = None
        self.ctx_note = None            # 측정할 수 없는 이유(있으면 `hflow status`에 보인다)
        self.stage = 0                  # 이미 처리한 컨텍스트 단계: 1 soft, 2 hard, 3 kill

    def record(self):
        return {'session': self.session_id, 'kind': self.kind, 'task': self.task_id, 'worker': self.worker,
                'ref': self.handle.ref, 'agent': self.spec.agent, 'model': self.spec.model,
                'ctx_pct': self.ctx_pct, 'ctx_tokens': self.ctx_tokens, 'ctx_note': self.ctx_note}


class ParkedRun:
    """창이 뜬 채 닫지 않고 남긴 패널과, 그 패널로 시작하려던 세션의 맥락. 사람이 누르면 `resume`으로 이어 간다.

    서브는 리스를 쥔 채 기다린다(그 리스가 곧 이 세션의 시도 하나다. 패널이 닫히면 `before`로 되돌려 시도를 쓰지 않은 것으로 한다).
    """

    def __init__(self, role, key, wait, spec, pick, since, **extra):
        self.role = role                # sub | main
        self.key = key                  # 작업 id 또는 'main'
        self.parked = wait.parked
        self.reason = wait.reason
        self.spec = spec
        self.pick = pick
        self.since = since
        self.held_by_settings = False   # agents.json을 못 읽어 보류 중임을 한 번 알렸다
        self.task_id = extra.get('task_id')
        self.worker = extra.get('worker')
        self.leased = extra.get('leased')
        self.before = extra.get('before')
        self.reused = extra.get('reused', False)
        self.run_kind = extra.get('run_kind')       # 메인: main | perm
        self.bundle = extra.get('bundle')
        self.report = extra.get('report')
        self.open_proposals = extra.get('open_proposals', [])

    def action(self):
        return PARK_ACTIONS.get(self.reason, PARK_ACTIONS['BLOCKED']) % self.parked.pane

    def record(self):
        return {'role': self.role, 'kind': self.run_kind or 'sub', 'task': self.task_id, 'worker': self.worker, 'session': self.spec.session_id,
                'ref': self.parked.ref, 'pane': self.parked.pane, 'reason': self.reason, 'detail': self.parked.detail,
                'action': self.action(), 'since': db.to_iso(self.since), 'before': self.before, 'reused': self.reused}


class _Done:
    """이미 끝난 병합 관문 결과(동기 실행용)."""

    def __init__(self, value=None, error=None):
        self.value, self.error = value, error

    def done(self):
        return True

    def result(self):
        if self.error:
            raise self.error
        return self.value


class Daemon:
    def __init__(self, cwd=None, env=None, *, backend=None, picker=None, guard=None, clock=None, sleep=None,
                 gate_runner=None, threaded_gates=False, hflow=None, log=None, sandbox=None):
        # 링크 경로(예: Windows에서 `C:\\Users` -> `D:\\Users`)로 불러도 실제 경로로 푼다. 메인에게 주는 지시문의 경로와 `Edit(...)` 권한 규칙이
        # 같은 표기여야 한다(Claude Code는 규칙을 글자로 견주고, 링크 표기의 파일 쓰기는 푼 경로 규칙에도 걸리지 않았다. hf-s1 D3, hf-f5).
        self.cwd = Path(cwd).resolve() if cwd else Path.cwd().resolve()
        self.env = dict(os.environ if env is None else env)
        self.clock = clock or _utc
        self.sleep = sleep
        self.gate_runner = gate_runner
        self.q = DaemonQueue.open(cwd=self.cwd, env=self.env, clock=self.clock)
        self.p = self.q.params
        # 선택형 컨테이너(L0): 켜져 있으면 acceptance 실행기를 컨테이너 샌드박스로 바꾼다. 관문은 다른 스레드에서 돌 수 있어
        # 샌드박스가 알리는 일은 목록에 쌓았다가 틱에서 큐에 적는다(SQLite 연결은 스레드마다 따로다).
        self._sandbox_events = []
        self._sandbox_lock = threading.Lock()
        self.sandbox = sandbox or (container.Sandbox(self.p, clock=self.clock, ttl=self.p['GUARD_CHECK_TTL'], on_event=self._sandbox_event)
                                   if self.p['CONTAINER'] else None)
        if self.gate_runner is None and self.sandbox is not None:
            self.gate_runner = self.sandbox.run
        self.flow = Path(self.q.flow)
        self.backend = backend or sessions.choose_backend(self.p['BACKEND'], self.env, self.p['HEADLESS_COMMAND'] or None)
        self.picker = picker or dispatch.CrewPicker(self.p['STALE_CATALOG'], clock=self.clock)
        self.guard = guard or self._real_guard
        self.hflow = hflow or hflow_command(self.env)
        self.python = self.env.get('HFLOW_PYTHON') or sys.executable  # 띄우는 세션의 훅이 쓸 Python
        self.runs = {}                  # session_id -> Run
        self.parked = {}                # 작업 id 또는 'main' -> ParkedRun (승인 창이 뜬 채 남겨 둔 패널)
        self.inflight = {}              # task_id -> future (병합 관문)
        self.gate_due = {}              # task_id -> 다시 시도할 시각
        self.guard_cache = {}           # 에이전트(계정) -> (시각, 문제 목록)
        self.main_retry_at = None
        self.perm_retry_at = None
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=self.p['GATE_WORKERS']) if threaded_gates else None
        self._log = log or (lambda text: None)
        self.last = {}
        self.state = self._load_state()

    # ---- 상태 파일 ----------------------------------------------------------

    def _load_state(self):
        base = {'main_cursor': 0, 'drained_event': 0, 'runs': {}, 'gate_defer': {}, 'waiting': {}, 'main_fail': 0,
                'perm_attempts': {}, 'proposal_offers': {}, 'holds': {}, 'parked': {}, 'stuck': [], 'pid': None, 'started_at': None, 'errors': []}
        try:
            data = json.loads((self.flow / STATE_FILE).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return base
        if isinstance(data, dict):
            base.update(data)
        return base

    def _sandbox_event(self, kind, payload):
        with self._sandbox_lock:
            self._sandbox_events.append((kind, payload))

    def _flush_sandbox(self):
        with self._sandbox_lock:
            events, self._sandbox_events = self._sandbox_events, []
        for kind, payload in events:
            self.q.note_event(None, kind, payload)
            if payload.get('state') in ('refused', 'fallback'):
                self.log('컨테이너 격리를 쓸 수 없다(%s): %s' % (payload['state'], payload.get('reason')))

    def sandbox_state(self):
        """`hflow status`가 보일 격리 상태. 컨테이너가 꺼져 있으면 acceptance는 호스트에서 실행된다."""
        return self.sandbox.describe() if self.sandbox is not None else {'state': 'off', 'reason': '', 'runtime': None, 'image': None,
                                                                          'network': None, 'strict': None}

    def save_state(self):
        self.state['sandbox'] = self.sandbox_state()
        self.state['runs'] = {run.session_id: run.record() for run in self.runs.values()}
        self.state['parked'] = {key: item.record() for key, item in self.parked.items()}
        self.state['updated_at'] = db.to_iso(self.clock())
        path = self.flow / STATE_FILE
        tmp = path.with_name(path.name + '.%d.tmp' % os.getpid())
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), encoding='utf-8')
        os.replace(str(tmp), str(path))

    def log(self, text):
        self._log(text)
        self.last.setdefault('log', []).append(text)

    # ---- 시간 ---------------------------------------------------------------

    def now(self):
        value = self.clock()
        return value if value.tzinfo else value.astimezone()

    def _age(self, since):
        return (self.now() - since).total_seconds()

    # ---- 시작 때 복구 -------------------------------------------------------

    def recover(self):
        """데몬이 (재)시작될 때: 이전 데몬이 남긴 세션을 끝내고, 보고 없이 남은 작업과 만료된 리스를 회수한다."""
        recovered = []
        # 비정상 종료로 남은 세션(핸들 참조 `ref`가 있어 끝낸다)과, 정상 `shutdown`이 이미 끝내 둔 세션(참조 없음)
        leftovers = list(self.state.get('runs', {}).items()) + [('', dict(rec, ref='')) for rec in self.state.get('stopped', [])]
        for session_id, rec in leftovers:
            if rec.get('ref'):
                with contextlib.suppress(Exception):
                    self.backend.terminate(rec['ref'])
            if session_id:
                with contextlib.suppress(Exception):
                    self.q.session_end(session_id, 'daemon_restart')
            tid = rec.get('task')
            if rec.get('kind') == 'sub' and tid:
                task = self.q.task(tid)
                if task['status'] == 'IN_PROGRESS' and task['worker_id'] == rec.get('worker') and not task['report_kind']:
                    self.q.fail_task(tid, 'TIMEOUT', summary='데몬 재시작으로 회수', extra={'restart_recovered': True})
                    recovered.append(tid)
        for key, rec in list(self.state.get('parked', {}).items()):
            self._recover_parked(rec)
        self.state['parked'] = {}
        self.state['runs'] = {}
        self.state['stopped'] = []
        self.state['holds'] = {}   # 사용자가 조치하고 데몬을 다시 띄우면 바로 다시 시도한다
        recovered += self.q.reclaim_expired()
        self.state['pid'] = os.getpid()
        self.state['pid_token'] = process_start(os.getpid())
        self.state['started_at'] = db.to_iso(self.clock())
        if self.sandbox is not None:
            self.sandbox.refresh(force=True)
        self.save_state()
        if recovered:
            self.log('재시작 복구: %s' % ', '.join(recovered))
        return recovered

    def _recover_parked(self, rec):
        """비정상 종료로 남은 패널을 닫고 리스를 돌려놓는다(시도를 쓰지 않은 것으로 되돌린다)."""
        if rec.get('ref'):
            with contextlib.suppress(Exception):
                self.backend.terminate(rec['ref'])
        tid = rec.get('task')
        if rec.get('role') != 'sub' or not tid or not rec.get('before'):
            return
        with contextlib.suppress(QueueError):
            task = self.q.task(tid)
            if task['status'] == 'IN_PROGRESS' and task['worker_id'] == rec.get('worker') and not task['report_kind']:
                self.q.release_lease(rec['before'], rec['worker'], reason='daemon_restart')
                if not rec.get('reused'):
                    Worktrees(self.q, self.cwd).remove(tid, force=True)

    # ---- 훅 배정 전 점검 ----------------------------------------------------

    def _real_guard(self, host, settings_files=(), account=None):
        return guard_hosts.check(host, env=self.env, settings_files=settings_files, account=account)

    def _guard_problems(self, host, settings_files, agent, account):
        cached = self.guard_cache.get(agent)
        if cached and self._age(cached[0]) < self.p['GUARD_CHECK_TTL']:
            return cached[1]
        problems = list(self.guard(host, settings_files, account))
        self.guard_cache[agent] = (self.now(), problems)
        return problems

    def _settings_files(self, tiers, agent):
        files = []
        config_dir = tiers['agents'].get(agent, {}).get('config_dir')
        if config_dir:
            files.append(str(expand(config_dir) / 'settings.json'))
        for name in ('settings.json', 'settings.local.json'):
            files.append(str(Path(self.q.root) / '.claude' / name))
        return files

    def _probe_account(self, tiers, agent):
        """배정 전 로드 점검에 쓸 (argv, env, cwd): 서브를 띄울 때와 같은 계정·플러그인."""
        config, account = self._account(tiers, agent)
        env_changes, argv = sessions.claude_command(config, self.p['HEADLESS_COMMAND'] or None)
        env = self._base_env()
        for key, value in dict(account, HFLOW_PYTHON=self.python, **env_changes).items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        argv = argv + ['-p', '--output-format', 'stream-json', '--verbose', '--plugin-dir', str(guard_hosts.PLUGIN_ROOT)]
        return argv, env, str(self.q.root)

    def _unassignable(self):
        """훅을 강제할 수 없는 호스트의 에이전트(codex·agy·opencode). L0 컨테이너 없이는 데몬 모드 서브로 쓰지 않는다."""
        blocked = set(guard_hosts.unassignable_hosts())
        hosts = self.picker.agents()
        return {agent for agent, host in hosts.items() if host in blocked or host not in guard_hosts.SUPPORT}

    # ---- 한 바퀴 ------------------------------------------------------------

    def tick(self):
        """한 바퀴. 무슨 일이 있었는지 요약 딕셔너리를 돌려준다."""
        self.last = {'log': []}
        try:
            self._flush_sandbox()
            self._poll_sessions()
            self._poll_parked()
            self._collect_gates()
            self._submit_pending_gates()
            self._maintain()
            self._assign()
            self._dispatch_mains()
        except QueueError as exc:
            self._error('큐 오류: %s' % exc)
        self._flush_sandbox()
        self.save_state()
        return self.last

    def _error(self, text):
        self.log(text)
        errors = self.state.setdefault('errors', [])
        errors.append({'ts': db.to_iso(self.clock()), 'text': text[:300]})
        del errors[:-20]

    def stop_requested(self):
        return (self.flow / STOP_FILE).exists()

    def clear_stop(self):
        with contextlib.suppress(OSError):
            (self.flow / STOP_FILE).unlink()

    def run(self, max_ticks=None, until=None):
        """루프. `STOP_FILE`이 생기거나 `max_ticks`·`until()`이 차면 끝난다. 데몬 잠금은 호출한 쪽이 잡는다."""
        import time
        sleeper = self.sleep or time.sleep
        count = 0
        self.recover()
        while True:
            try:
                self.tick()
            except Exception as exc:  # 한 바퀴의 예상 못 한 오류가 데몬을 죽이지 않게 한다
                self._error('tick 오류: %s: %s' % (type(exc).__name__, exc))
                self.last.setdefault('log', []).append(traceback.format_exc(limit=3))
            count += 1
            if self.stop_requested() or (max_ticks and count >= max_ticks) or (until and until()):
                break
            sleeper(self.p['DAEMON_TICK'])
        return count

    def shutdown(self, reason='daemon_stop'):
        """세션을 모두 끝낸다. 작업 행은 그대로 두고, 다음 시작의 `recover()`가 회수한다."""
        stopped = self.state.setdefault('stopped', [])
        for run in list(self.runs.values()):
            with contextlib.suppress(Exception):
                run.handle.kill()
            with contextlib.suppress(Exception):
                run.handle.close()
            with contextlib.suppress(Exception):
                self.q.session_end(run.session_id, reason)
            if run.kind == 'sub':
                stopped.append({'kind': 'sub', 'task': run.task_id, 'worker': run.worker})
        self.runs.clear()
        # 남겨 둔 패널: 데몬이 멈추면 지켜볼 이가 없다. 닫고 리스를 돌려, 다음 데몬이 새로 시작하게 한다(승인은 사람이 그때 다시 한다).
        for item in list(self.parked.values()):
            self._drop_parked(item)
        if self._pool:
            self._pool.shutdown(wait=False)
        self.save_state()

    def close(self):
        self.shutdown()
        self.q.close()

    # ---- 1~2. 세션 지켜보기·끝난 세션 처리 ------------------------------------

    def _poll_sessions(self):
        open_requests = {r['task_id'] for r in self.q.open_permissions()}
        for run in list(self.runs.values()):
            token = run.handle.activity()
            now = self.now()
            if self._measure(run):
                continue          # 컨텍스트 90%로 강제 종료했다
            if token != run.last_token:
                run.last_token = token
                run.last_activity = now
                active = True
            else:
                active = False
            if run.kind == 'sub' and run.task_id in open_requests:
                run.last_activity = now   # L2 허용을 기다리는 동안은 활동이다(훅이 동기로 기다린다)
                active = True
            code = run.handle.exited()
            if code is not None:
                self._finish_run(run, code)
                continue
            if run.kind == 'sub':
                self._watch_sub(run, active, run.task_id in open_requests)
            elif self._age(run.started) >= self.p['MAIN_RUN_LIMIT']:
                run.reason = 'run_limit'
                run.handle.kill()
                self._finish_run(run, 124)
            elif self._age(run.last_activity) >= self.p['IDLE_TIMEOUT']:
                run.reason = 'idle'
                run.handle.kill()
                self._finish_run(run, 124)

    def _watch_sub(self, run, active, asking):
        task = self.q.task(run.task_id)
        mine = task['status'] == 'IN_PROGRESS' and task['worker_id'] == run.worker
        if mine and active and not task['report_kind']:
            try:
                self.q.extend_lease(run.task_id, run.worker)
            except LeaseError:
                mine = False
        if not mine or task['report_kind']:
            # 종료 보고를 냈거나(또는 훅·서브가 이미 전이시켰거나) 리스를 잃었다: 스스로 끝나기를 잠시 기다린 뒤 끈다.
            if run.closed_at is None:
                run.closed_at = self.now()
            elif self._age(run.closed_at) >= self.p['REPORT_GRACE']:
                run.reason = 'report_grace'
                run.handle.kill()
                self._finish_run(run, 0)
            return
        if not asking and run.handle.limit_hit():
            run.reason = 'limit'
            run.handle.kill()
            self._finish_run(run, 1)
        elif self._age(run.last_activity) >= self.p['IDLE_TIMEOUT']:
            run.reason = 'idle'
            run.handle.kill()
            self._finish_run(run, 124)

    def _finish_run(self, run, code):
        self.runs.pop(run.session_id, None)
        for key, hold in list(self.state['holds'].items()):
            if hold['reason'] == 'NO_SLOT':
                del self.state['holds'][key]   # 패널이 하나 비었다
        limit = run.reason is None and code != 0 and run.handle.limit_hit()
        with contextlib.suppress(Exception):
            run.handle.close()
        reason = run.reason or ('limit' if limit else ('exit' if code == 0 else 'exit_%s' % code))
        if limit:
            run.reason = 'limit'
        with contextlib.suppress(QueueError):
            self.q.session_end(run.session_id, reason)
        self.q.note_event(run.task_id, 'session_ended', {'session': run.session_id, 'role': run.kind, 'reason': reason, 'code': code})
        self.last.setdefault('finished', []).append(run.session_id)
        if run.kind == 'sub':
            self._after_sub(run, code)
        else:
            self._after_main(run, code)

    def _after_sub(self, run, code):
        tid = run.task_id
        task = self.q.task(tid)
        if run.reason == 'limit':
            with contextlib.suppress(Exception):
                self.picker.cooldown(run.spec.agent, self.p['LIMIT_COOLDOWN'], '서브가 사용량 한도를 만났다')
        if task['status'] == 'IN_PROGRESS' and task['worker_id'] == run.worker:
            if task['report_kind'] == 'FINISH':
                self._submit_gate(tid)
            elif not task['report_kind']:
                self._record_silent_exit(run, task, code)
        elif task['status'] == 'NEEDS_HUMAN':
            self._preserve(tid)
        self._propose_pending(tid)

    def _record_silent_exit(self, run, task, code):
        tid = task['task_id']
        try:
            if run.reason == 'idle':
                self.q.fail_task(tid, 'TIMEOUT', summary='출력 없음 %d분' % max(1, self.p['IDLE_TIMEOUT'] // 60),
                                 extra={'idle_seconds': self.p['IDLE_TIMEOUT']})
            elif run.reason == 'limit':
                self.q.fail_task(tid, 'TOOL_ERROR', summary='사용량 한도', retryable=True, extra={'agent': run.spec.agent})
            elif run.reason == 'context_killed':
                self.q.fail_task(tid, 'CONTEXT_KILLED', summary='컨텍스트 %s%%에서 강제 종료' % run.ctx_pct,
                                 extra={'ctx_pct': run.ctx_pct, 'ctx_tokens': run.ctx_tokens})
                self._keep_worktree(tid)
            else:
                self.q.fail_task(tid, 'TOOL_ERROR', summary='보고 없이 종료(코드 %s)' % code, extra={'exit_code': code})
        except QueueError as exc:
            self.log('%s 실패 기록 건너뜀: %s' % (tid, exc))

    def _keep_worktree(self, tid):
        """CONTEXT_KILLED(설계서 5.2): worktree는 조사용으로 보존하고, 재시도는 새 worktree에서 시작한다."""
        try:
            Worktrees(self.q, self.cwd).keep(tid, reason='CONTEXT_KILLED')
        except QueueError as exc:
            self.log('%s worktree 보존 실패: %s' % (tid, exc))

    def _preserve(self, tid):
        """결정 문서·인계 노트를 큐 폴더로 보존한다(worktree가 정리되기 전에)."""
        try:
            Worktrees(self.q, self.cwd).preserve_artifacts(tid)
        except QueueError as exc:
            self.log('%s 문서 보존 실패: %s' % (tid, exc))

    def _propose_pending(self, tid):
        """제안을 낸 작업이 끝나면(설계서 10장) 열린 제안이 적어도 PROPOSALS_PENDING을 낸다."""
        mine = [p for p in self.q.proposals('OPEN') if p['from_task'] == tid]
        if mine:
            self.q.note_event(None, 'PROPOSALS_PENDING', {'open': len(self.q.proposals('OPEN')), 'from_task': tid})

    # ---- 컨텍스트 측정·집행(설계서 5장) ------------------------------------------------

    def _measure(self, run):
        """실측 토큰으로 사용률을 구해 `sessions`에 적고 단계(60·80·90%)를 집행한다. 강제 종료했으면 True.

        LLM에게 사용률을 묻지 않는다. 측정할 수 없는 세션은 그 사실을 한 번 기록하고(`context_unmeasured`) 집행하지 않는다.
        """
        handle = run.handle
        if handle.unmeasurable:
            self._unmeasured(run, handle.unmeasurable)
            return False
        try:
            reading = handle.context()
        except Exception as exc:  # noqa: BLE001 - 측정 실패가 데몬을 죽이지 않게 한다
            self.log('%s 컨텍스트 측정 오류: %s' % (run.session_id, exc))
            reading = None
        if reading is None:
            if run.ctx_tokens is None and not run.ctx_note and self._age(run.started) >= self.p['CONTEXT_FIRST_READ']:
                self._unmeasured(run, '실측값이 %d초 안에 나오지 않았다' % self.p['CONTEXT_FIRST_READ'])
            return False
        run.ctx_note = None
        limit = context.limit_for(run.spec.model, self.p)
        pct = context.percent(reading.tokens, limit)
        if reading.tokens != run.ctx_tokens:
            self.q.session_usage(run.session_id, peak_ctx_pct=pct, input_tokens=reading.tokens, output_tokens=reading.output)
        run.ctx_tokens, run.ctx_pct = reading.tokens, pct
        stage = context.sub_stage(pct, self.p) if run.kind == 'sub' else context.main_stage(pct, self.p)
        rank = {'soft': 1, 'hard': 2, 'kill': 3}.get(stage, 0)
        if rank <= run.stage:
            return False
        run.stage = rank
        return self._enforce_context(run, stage, limit)

    def _unmeasured(self, run, reason):
        if run.ctx_note:
            return
        run.ctx_note = reason
        self.q.note_event(run.task_id, 'context_unmeasured', {'session': run.session_id, 'role': run.kind, 'reason': reason})
        self.log('%s 컨텍스트를 측정할 수 없다: %s' % (run.session_id, reason))

    def _write_notice(self, run, kind, text):
        """L1 훅이 다음 도구 호출 결과 옆에 붙일 안내를 세션 폴더에 쓴다(훅 응답 방식: herdr·headless가 같다)."""
        folder = Path(run.spec.log_dir) if run.spec.log_dir else self._session_dir(run.session_id)
        with contextlib.suppress(OSError):
            (folder / context.NOTICE_SEEN).unlink()
        (folder / context.NOTICE_FILE).write_text(json.dumps({'kind': kind, 'text': text}, ensure_ascii=False), encoding='utf-8')

    def _enforce_context(self, run, stage, limit):
        info = {'session': run.session_id, 'role': run.kind, 'pct': run.ctx_pct, 'tokens': run.ctx_tokens, 'limit': limit}
        if run.kind != 'sub':
            if stage == 'soft':
                self._write_notice(run, 'finish', prompts.main_finish_notice(run.ctx_pct, self.p['MAIN_LIMIT']))
                self.q.note_event(None, 'context_soft', dict(info, action='main_finish_notice'))
            return False
        tid = run.task_id
        if stage == 'soft':
            self.q.note_event(tid, 'context_soft', dict(info, action='record'))      # 원칙상 세션당 작업이 1개라 기록용이다
            return False
        task = self.q.task(tid)
        if not (task['status'] == 'IN_PROGRESS' and task['worker_id'] == run.worker and not task['report_kind']):
            return False                    # 이미 보고했거나 리스를 잃었다: 지시도 종료도 필요 없다
        if stage == 'hard':
            self._write_notice(run, 'handoff', prompts.handoff_notice(tid, run.ctx_pct))
            self.q.note_event(tid, 'context_handoff_requested', dict(info, action='handoff_notice'))
            return False
        run.reason = 'context_killed'
        self.q.note_event(tid, 'context_killed', dict(info, action='kill'))
        run.handle.kill()
        self._finish_run(run, 1)
        return True

    # ---- 3. 병합 관문 ---------------------------------------------------------

    def _gate_fn(self, tid):
        queue = DaemonQueue.open(cwd=self.cwd, env=self.env, clock=self.clock)
        try:
            return MergeGate(queue, self.cwd, runner=self.gate_runner).run(tid)
        finally:
            queue.close()

    def _submit_gate(self, tid):
        if tid in self.inflight:
            return
        if self._pool:
            self.inflight[tid] = self._pool.submit(self._gate_fn, tid)
        else:
            try:
                self.inflight[tid] = _Done(self._gate_fn(tid))
            except Exception as exc:
                self.inflight[tid] = _Done(error=exc)
        self.last.setdefault('gates', []).append(tid)

    def _submit_pending_gates(self):
        """보고(FINISH)만 남고 살아 있는 세션이 없는 작업(재시작 뒤·보류 재시도)을 관문에 보낸다."""
        live = {run.task_id for run in self.runs.values()}
        for task in self.q.tasks('IN_PROGRESS'):
            tid = task['task_id']
            if task['report_kind'] != 'FINISH' or tid in live or tid in self.inflight:
                continue
            due = self.gate_due.get(tid)
            if due is None or self.now() >= due:
                self._submit_gate(tid)

    def _collect_gates(self):
        for tid, future in list(self.inflight.items()):
            if not future.done():
                continue
            del self.inflight[tid]
            try:
                result = future.result()
            except Exception as exc:
                self._gate_deferred(tid, '관문 오류 %s: %s' % (type(exc).__name__, exc))
                continue
            self.last.setdefault('gate_results', {})[tid] = result.outcome
            if result.outcome == 'DEFERRED':
                self._gate_deferred(tid, result.reason or '보류')
            else:
                self.gate_due.pop(tid, None)
                self.state['gate_defer'].pop(tid, None)
                if tid in self.state['stuck']:
                    self.state['stuck'].remove(tid)
                self._propose_pending(tid)

    def _gate_deferred(self, tid, reason):
        self.gate_due[tid] = self.now() + dt.timedelta(seconds=self.p['GATE_RETRY'])
        count = self.state['gate_defer'].get(tid, 0) + 1
        self.state['gate_defer'][tid] = count
        self.log('%s 병합 관문 보류(%d회): %s' % (tid, count, reason))
        if count >= self.p['GATE_DEFER_NOTIFY'] and tid not in self.state['stuck']:
            self.state['stuck'].append(tid)
            self.q.note_event(tid, 'GATE_STUCK', {'reason': reason, 'count': count})

    # ---- 4. 유지 보수 ---------------------------------------------------------

    def _prune_gate_state(self):
        """관문을 기다리지 않게 된 작업(손으로 `hflow gate` 처리·실패·취소)의 보류 기록을 지운다."""
        waiting = {t['task_id'] for t in self.q.tasks('IN_PROGRESS') if t['report_kind'] == 'FINISH'}
        for tid in [t for t in self.state['gate_defer'] if t not in waiting]:
            del self.state['gate_defer'][tid]
        self.state['stuck'] = [t for t in self.state['stuck'] if t in waiting]
        for tid in [t for t in self.gate_due if t not in waiting]:
            del self.gate_due[tid]

    def _maintain(self):
        self._prune_gate_state()
        for tid in self.q.reclaim_expired():
            self.last.setdefault('reclaimed', []).append(tid)
            for run in [r for r in self.runs.values() if r.task_id == tid]:
                # 리스가 만료됐는데 프로세스가 남아 있다. 죽이고 기록만 정리한다(작업은 이미 TIMEOUT으로 회수됐다).
                self.runs.pop(run.session_id, None)
                with contextlib.suppress(Exception):
                    run.handle.kill()
                    run.handle.close()
                with contextlib.suppress(QueueError):
                    self.q.session_end(run.session_id, 'lease_expired')
        settled = self.q.settle_retryable()
        if settled['pending']:
            self.last['retried'] = settled['pending']
        if settled['fatal']:
            self.last['fatal'] = settled['fatal']
        cancelled = self.q.cascade_cancelled()
        if cancelled:
            self.last['cascaded'] = cancelled

    # ---- 5. 배정 --------------------------------------------------------------

    def _live_subs(self):
        return sum(1 for run in self.runs.values() if run.kind == 'sub') + sum(1 for item in self.parked.values() if item.role == 'sub')

    def _assign(self):
        free = self.p['MAX_WORKERS'] - self._live_subs()
        waiting = {}
        details = {}
        holds = self.state['holds']
        pending = {t['task_id'] for t in self.q.tasks('PENDING')}
        for key in [k for k in holds if k != 'main' and k not in pending]:
            del holds[key]
        ready = self.q.ready_tasks() if free > 0 else []
        if ready:
            try:
                tiers = self.picker.tiers()
            except Exception as exc:
                self._error('모델 설정을 읽지 못했다: %s' % exc)
                return
            static_avoid = self._unassignable()
            live = {run.task_id for run in self.runs.values() if run.kind == 'sub'}
            for task in ready:
                if free <= 0:
                    break
                tid = task['task_id']
                if tid in live:
                    continue      # 인계·실패 보고를 낸 앞 세션이 아직 끝나는 중이다. 같은 worktree에 둘을 띄우지 않는다
                held = self._held(tid) or next((h for h in holds.values() if h['reason'] == 'NO_SLOT' and not self._due(h)), None)
                if held:
                    waiting[tid] = held['reason']
                    continue
                outcome = self._pick_and_start(task, tiers, static_avoid)
                if isinstance(outcome, dispatch.Wait):
                    waiting[tid] = outcome.reason
                    details[tid] = outcome.detail
                    self._note_waiting(tid, outcome)
                elif isinstance(outcome, sessions.SessionWait):
                    if outcome.parked is None:
                        self._hold(tid, outcome)
                    else:
                        free -= 1      # 남겨 둔 패널이 이 서브의 자리를 쥐고 있다
                    waiting[tid] = outcome.reason
                elif outcome:
                    holds.pop(tid, None)
                    free -= 1
        self.state['waiting'] = waiting
        self.state['waiting_detail'] = details

    def _due(self, hold):
        return self.now() >= db.from_iso(hold['retry_at'])

    def _held(self, key):
        """아직 기다려야 하는 대기 기록. 다시 시도할 때가 됐으면 None(기록은 횟수를 위해 남긴다)."""
        hold = self.state['holds'].get(key)
        return hold if hold and not self._due(hold) else None

    def _hold(self, key, wait):
        old = self.state['holds'].get(key)
        count = old['count'] + 1 if old and old['reason'] == wait.reason else 1
        delay = HOLD_BACKOFF[min(count, len(HOLD_BACKOFF)) - 1]
        self.state['holds'][key] = {'reason': wait.reason, 'detail': wait.detail[:200], 'count': count,
                                    'action': HOLD_ACTIONS.get(wait.reason, ''),
                                    'retry_at': db.to_iso(self.now() + dt.timedelta(seconds=delay))}
        if count == 1:
            self.q.note_event(None if key == 'main' else key, 'session_waiting', {'reason': wait.reason, 'detail': wait.detail[:200]})
            self.log('%s 세션을 띄우려면 기다려야 한다(%s): %s' % (key, wait.reason, HOLD_ACTIONS.get(wait.reason, wait.detail)))

    def _note_waiting(self, tid, wait):
        if self.state['waiting'].get(tid) != wait.reason:
            self.q.note_event(tid, 'assign_waiting', {'reason': wait.reason, 'detail': wait.detail})
        self.last.setdefault('waiting', {})[tid] = wait.reason
        self.last.setdefault('waiting_detail', {})[tid] = wait.detail

    def _pick_and_start(self, task, tiers, static_avoid):
        avoid = set(static_avoid)
        crew = dispatch.crew_task(task)
        hosts = self.picker.agents()
        problems_seen = []
        while True:
            pick = self.picker.pick(crew, avoid)
            if isinstance(pick, dispatch.Wait):
                if problems_seen:
                    return dispatch.Wait('GUARD_FAILED', '; '.join(problems_seen)[:300])
                if crew == 'hard' and dispatch.CREW_TASK[task['type']] != 'hard':
                    return dispatch.Wait(pick.reason, '%s (지난 시도 %d번째 이후라 hard로 올렸다: 성능 L 모델이 필요하다)' % (pick.detail, task['attempt']))
                return pick
            problems = self._guard_problems(hosts.get(pick.agent, pick.agent), self._settings_files(tiers, pick.agent),
                                            pick.agent, self._probe_account(tiers, pick.agent))
            if not problems:
                break
            problems_seen.append('%s: %s' % (pick.agent, problems[0]))
            avoid.add(pick.agent)
        return self._start_sub(task, pick, tiers)

    def _session_dir(self, session_id):
        path = self.flow / RUNS_DIR / session_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _base_env(self):
        env = dict(self.env)
        # HERDR_ENV: 데몬이 띄운 세션에 옛 herdr-crew 훅의 "너는 메인이다" 문구가 섞이지 않게 한다
        for key in ('HFLOW_TASK', 'HFLOW_WORKER', 'HFLOW_ROLE', 'HERDR_CREW_ROLE', 'HFLOW_ROOT', 'HFLOW_SESSION', 'HERDR_ENV'):
            env.pop(key, None)
        return env

    def _account(self, tiers, agent):
        config = tiers['agents'].get(agent, {})
        extra = {}
        if config.get('kind') == 'claude' and config.get('config_dir'):
            extra['CLAUDE_CONFIG_DIR'] = str(expand(config['config_dir']))
        return config, extra

    def _make_spec(self, *, role, task_id, session_id, cwd, extra, prompt, pick, tiers, label, extra_args=()):
        config, account = self._account(tiers, pick.agent)
        extra = dict(account, **extra)
        env = self._base_env()
        for key, value in extra.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        folder = self._session_dir(session_id)
        prompt_file = folder / 'prompt.md'
        prompt_file.write_text(prompt, encoding='utf-8', newline='\n')
        return sessions.SessionSpec(session_id=session_id, role=role, task_id=task_id, cwd=cwd, env=env, env_extra=extra,
                                    prompt=prompt, prompt_file=prompt_file, agent=pick.agent, model=pick.model, config=config,
                                    tiers=tiers, extra_args=extra_args, label=label, log_dir=folder,
                                    done_idle=self.p['MAIN_DONE_IDLE'] if role in ('main', 'perm') else 0)

    def _start_sub(self, task, pick, tiers):
        tid = task['task_id']
        worker = 'hflow-%s' % uuid.uuid4().hex[:8]
        session_id = 'S-%s' % uuid.uuid4().hex[:8]
        try:
            leased = self.q.acquire_lease(tid, worker)
        except LeaseError:
            return False
        try:
            info = Worktrees(self.q, self.cwd).add(tid)
            extra = {'HERDR_CREW_ROLE': 'sub', 'HFLOW_TASK': tid, 'HFLOW_WORKER': worker, 'HFLOW_ROOT': info['path'],
                     'HFLOW_DIR': str(self.flow), 'HFLOW_PYTHON': self.python, 'HFLOW_SESSION': session_id,
                     'HERDR_ENV': None, 'PYTHONDONTWRITEBYTECODE': '1'}
            prompt = prompts.sub_prompt(self.q, leased, info, self.hflow, prompts.done_marker(tid))
            spec = self._make_spec(role='sub', task_id=tid, session_id=session_id, cwd=info['path'], extra=extra, prompt=prompt,
                                   pick=pick, tiers=tiers, label=tid,
                                   extra_args=self._plugin_args() + ['--disallowedTools', 'Monitor'])
            handle = self.backend.start(spec)
        except sessions.SessionWait as wait:
            if wait.parked is not None:
                self._park('sub', tid, wait, spec, pick, task_id=tid, worker=worker, leased=leased, reused=info['reused'],
                           before={key: task[key] for key in ('task_id', 'attempt', 'error_code')})
                return wait
            with contextlib.suppress(QueueError):
                if not info['reused']:
                    Worktrees(self.q, self.cwd).remove(tid, force=True)
            with contextlib.suppress(QueueError):
                self.q.release_lease(task, worker, reason=wait.reason)
            return wait
        except (QueueError, sessions.SessionStartError, OSError) as exc:
            self.log('%s 서브 기동 실패: %s' % (tid, exc))
            with contextlib.suppress(QueueError):
                self.q.fail_task(tid, 'TOOL_ERROR', summary='서브 기동 실패', log=None, extra={'start_error': str(exc)[:200]})
            return False
        self._enter_sub(task, leased, worker, spec, pick, handle)
        return True

    def _enter_sub(self, task, leased, worker, spec, pick, handle):
        tid, session_id = task['task_id'], spec.session_id
        run = Run('sub', session_id, tid, worker, handle, self.now(), spec)
        self.runs[session_id] = run
        self.q.session_start(session_id, 'sub', tid)
        self.q.note_event(tid, 'session_started', {'session': session_id, 'role': 'sub', 'agent': pick.agent, 'model': pick.model,
                                                     'crew_task': pick.crew_task, 'size_budget': task['size_budget'],
                                                     'backend': self.backend.name, 'attempt': leased['attempt']})
        self.last.setdefault('started', []).append(tid)

    def _plugin_args(self):
        """herdr 패널에서 띄우는 claude에 훅이 로드되도록 플러그인 폴더를 준다(headless는 백엔드가 직접 준다)."""
        if self.backend.name == 'herdr':
            return ['--plugin-dir', str(Path(__file__).resolve().parent.parent)]
        return []

    # ---- 남겨 둔 패널(폴더 신뢰·승인 창) ---------------------------------------------

    def _park(self, role, key, wait, spec, pick, **extra):
        """창이 뜬 패널을 닫지 않고 남긴다. 같은 일을 위해 패널을 다시 만들지 않고, 사람이 누르기를 기다린다."""
        item = ParkedRun(role, key, wait, spec, pick, self.now(), **extra)
        self.parked[key] = item
        self.q.note_event(item.task_id, 'session_waiting', {'reason': wait.reason, 'detail': wait.detail[:200], 'pane': item.parked.pane,
                                                              'kept': True})
        self.log('%s 패널을 남겨 두고 사람을 기다린다(%s): %s' % (key, wait.reason, item.action()))
        return item

    def _poll_parked(self):
        for item in list(self.parked.values()):
            if item.role == 'sub' and not self._keep_lease(item):
                self._drop_parked(item, release=False)    # 작업이 이미 다른 상태가 됐다
                continue
            try:
                status = self.backend.check(item.parked)
            except Exception as exc:  # noqa: BLE001 - 패널을 못 읽은 것이 데몬을 죽이지 않게 한다
                self.log('%s 남겨 둔 패널을 읽지 못했다: %s' % (item.key, exc))
                status = sessions.PARK_WAIT
            if status == sessions.PARK_READY:
                self._resume_parked(item)
            elif status == sessions.PARK_GONE:
                self._drop_parked(item, hold='남겨 둔 패널이 닫혔다')

    def _keep_lease(self, item):
        """사람을 기다리는 동안에도 리스를 이어 둔다. 작업이 내 것이 아니게 됐으면 False."""
        try:
            task = self.q.task(item.task_id)
            if task['status'] != 'IN_PROGRESS' or task['worker_id'] != item.worker or task['report_kind']:
                return False
            self.q.extend_lease(item.task_id, item.worker)
        except (QueueError, LeaseError):
            return False
        return True

    def _drop_parked(self, item, release=True, hold=None):
        """남겨 둔 패널을 닫고 맥락을 되돌린다. 서브는 리스를 돌려(시도를 쓰지 않은 것으로) PENDING으로, 새로 만든 worktree는 지운다."""
        self.parked.pop(item.key, None)
        with contextlib.suppress(Exception):
            self.backend.discard(item.parked)
        if item.role == 'sub' and release:
            with contextlib.suppress(QueueError):
                self.q.release_lease(item.before, item.worker, reason=item.reason)
                if not item.reused:
                    Worktrees(self.q, self.cwd).remove(item.task_id, force=True)
        if hold:
            self._hold(item.key, sessions.SessionWait(item.reason, hold))

    def _resume_parked(self, item):
        """사람이 승인했다: 같은 패널에 지시문을 보내고 정상 세션으로 이어 간다."""
        try:
            disabled = self.picker.is_disabled(item.pick.agent)
        except ValueError as exc:
            if not item.held_by_settings:
                self.log('%s 지시를 보류한다: %s' % (item.key, exc))
                item.held_by_settings = True
            return
        if disabled:   # 기다리는 사이에 꺼졌다: 패널을 닫고 리스를 돌려 다른 에이전트를 다시 고른다
            self.log('%s 승인됐지만 %s는 꺼 둔 에이전트라 지시를 보내지 않는다' % (item.key, item.pick.agent))
            self._drop_parked(item)
            return
        if item.role == 'main':
            self._write_main_prompt(item.spec, item.run_kind, item.bundle, item.report)
        try:
            handle = self.backend.resume(item.parked, item.spec)
        except sessions.SessionStartError as exc:
            self.log('%s 남겨 둔 패널을 이어 쓰지 못했다: %s' % (item.key, exc))
            self._drop_parked(item, hold=str(exc)[:200])
            return
        self.parked.pop(item.key, None)
        self.log('%s 승인되어 이어 간다' % item.key)
        if item.role == 'sub':
            self._enter_sub(self.q.task(item.task_id), item.leased, item.worker, item.spec, item.pick, handle)
        else:
            self._enter_main(item.run_kind, item.bundle, item.spec, item.pick, handle, item.report, item.open_proposals)

    # ---- 6. 메인 호출 ---------------------------------------------------------

    def pending_signals(self):
        """메인이 아직 처리하지 않은 신호 이벤트(권한 요청 제외). 각 항목에 `signal`(종류)이 붙는다."""
        events = self.q.events(since=self.state['main_cursor'])
        found = []
        previous = None
        for event in events:
            kind = None
            payload = event['payload'] or {}
            if event['type'] in MAIN_SIGNALS and event['type'] != 'PERMISSION_ESCALATED':
                kind = event['type']
                if kind == 'DEPENDENCY_FAILED' and previous and previous['type'] == 'transition' and \
                        previous['task_id'] == event['task_id'] and previous['actor'] == 'main':
                    kind = None   # 메인 자신의 전이가 낸 부수 이벤트다
            elif event['type'] == 'transition' and payload.get('to') in ('NEEDS_HUMAN', 'FAILED_FATAL') and event['actor'] != 'main':
                kind = payload['to']
            if kind:
                found.append(dict(event, signal=kind))
            previous = event
        return found

    def unhandled_proposals(self, open_proposals=None):
        """메인이 `MAIN_MAX_RETRY`번 다뤘는데도 결정하지 않아 열려 있는 제안 id. 더는 메인에 다시 올리지 않는다."""
        offers = self.state['proposal_offers']
        return unhandled_ids([p['proposal_id'] for p in (self.q.proposals('OPEN') if open_proposals is None else open_proposals)],
                             offers, self.p['MAIN_MAX_RETRY'])

    def _drained_check(self, pending):
        """실행 가능·진행 중인 작업이 없고 처리할 신호도 없으면 QUEUE_DRAINED를 한 번 낸다.

        메인이 아직 결정할 수 있는 열린 제안(다시 올리기를 다 쓰지 않은 것)이 있으면 비었다고 하지 않는다.
        다시 올리기를 다 쓴 제안은 막지 않고 최종 보고에 "처리되지 않은 제안"으로 싣는다(영영 멈춘 채 있지 않게).
        """
        opened = self.q.proposals('OPEN')
        unhandled = self.unhandled_proposals(opened)
        if pending or self.runs or self.parked or self.inflight or self.state['gate_defer'] or len(opened) > len(unhandled):
            return
        if not self.q.is_drained():
            return
        last = self.state['drained_event']
        newer = [e for e in self.q.events(since=last) if e['type'] in ('task_added', 'transition', 'requeue')]
        if last and not newer:
            return
        self.q.note_event(None, 'QUEUE_DRAINED', {'counts': self.q.snapshot()['counts'], 'proposals_unhandled': unhandled})
        self.state['drained_event'] = self.q.events(type='QUEUE_DRAINED')[-1]['event_id']

    def _dispatch_mains(self):
        self._dispatch_perm()
        general = [r for r in self.runs.values() if r.kind == 'main']
        pending = self.pending_signals()
        if not general:
            self._drained_check(pending)
            pending = self.pending_signals()
        if general or not pending:
            return
        if self.main_retry_at and self.now() < self.main_retry_at:
            return
        oldest = db.from_iso(pending[0]['ts'])
        if (self.now() - oldest).total_seconds() < self.p['EVENT_COALESCE']:
            return
        self._start_main('main', pending)

    def _dispatch_perm(self):
        if any(r.kind == 'perm' for r in self.runs.values()):
            return
        if self.perm_retry_at and self.now() < self.perm_retry_at:
            return
        attempts = self.state['perm_attempts']
        open_requests = [r for r in self.q.open_permissions() if attempts.get(r['req_id'], 0) < self.p['MAIN_MAX_RETRY']]
        if not open_requests:
            return
        wanted = {r['req_id'] for r in open_requests}
        bundle = [dict(e, signal='PERMISSION_ESCALATED') for e in self.q.events(type='PERMISSION_ESCALATED')
                  if (e['payload'] or {}).get('req_id') in wanted]
        if self._start_main('perm', bundle) is WAIT:
            return                       # 모델·패널이 없어 못 띄운 것은 시도로 세지 않는다
        self.perm_retry_at = None
        for req_id in wanted:
            attempts[req_id] = attempts.get(req_id, 0) + 1
        if not any(r.kind == 'perm' for r in self.runs.values()):
            self._give_up_requests(wanted, '메인을 띄우지 못했다')

    def _give_up_requests(self, req_ids, reason):
        """시도를 다 쓴 요청은 서브가 시간이 끝날 때까지 기다리지 않게 바로 거부로 닫는다."""
        for req_id in req_ids:
            if self.state['perm_attempts'].get(req_id, 0) >= self.p['MAIN_MAX_RETRY']:
                self.q.expire_request(req_id, reason)

    def _main_prompt(self, kind, bundle, session_id, report):
        snapshot = self.q.snapshot(decisions=0)
        decisions = self.q.recent_decisions(self.p['DECISIONS_TAIL'])
        return prompts.main_prompt(self.q, bundle, snapshot, decisions, self.hflow, str(report),
                                   prompts.done_marker(session_id), perm=kind == 'perm')

    def _write_main_prompt(self, spec, kind, bundle, report):
        """남겨 둔 패널을 이어 쓸 때: 기다린 동안 바뀐 큐 스냅샷으로 지시문을 다시 쓴다."""
        spec.prompt = self._main_prompt(kind, bundle, spec.session_id, report)
        Path(spec.prompt_file).write_text(spec.prompt, encoding='utf-8', newline='\n')

    def _start_main(self, kind, bundle):
        if 'main' in self.parked or self._held('main'):
            return WAIT     # 승인 창이 뜬 패널이 남아 있으면 새로 만들지 않는다
        tiers = self.picker.tiers()
        avoid = self._unassignable()
        pick = self.picker.pick(dispatch.MAIN_CREW_TASK, avoid)
        if isinstance(pick, dispatch.Wait):
            self.log('메인을 띄울 모델이 없다: %s %s' % (pick.reason, pick.detail))
            self._delay_main(kind)
            return WAIT
        session_id = 'S-%s' % uuid.uuid4().hex[:8]
        # 링크로 된 경로가 섞이면 지시문의 경로와 권한 규칙(실제 경로)이 어긋난다: 둘 다 실제 경로로 적는다
        report = Path(os.path.realpath(str(self.flow))) / REPORTS_DIR / ('%s-%s.md' % (session_id, kind))
        report.parent.mkdir(parents=True, exist_ok=True)
        prompt = self._main_prompt(kind, bundle, session_id, report)
        extra = {'HERDR_CREW_ROLE': None, 'HERDR_ENV': None, 'HFLOW_ROLE': guard.MAIN_ROLE, 'HFLOW_DIR': str(self.flow),
                 'HFLOW_ROOT': str(self.q.root), 'HFLOW_PYTHON': self.python, 'HFLOW_SESSION': session_id}
        try:
            spec = self._make_spec(role=kind, task_id=None, session_id=session_id, cwd=os.path.realpath(str(self.q.root)), extra=extra, prompt=prompt,
                                   pick=pick, tiers=tiers, label=session_id,
                                   extra_args=self._plugin_args() + self._main_tool_args())
            handle = self.backend.start(spec)
        except sessions.SessionWait as wait:
            if wait.parked is not None:
                self.state['holds'].pop('main', None)
                self._park('main', 'main', wait, spec, pick, run_kind=kind, bundle=bundle, report=report,
                           open_proposals=[p['proposal_id'] for p in self.q.proposals('OPEN')])
                return WAIT
            self._hold('main', wait)
            self._delay_main(kind)
            return WAIT
        except (sessions.SessionStartError, OSError) as exc:
            self.log('메인 기동 실패: %s' % exc)
            if kind == 'main':
                self._main_failed(bundle)
            return None
        self.state['holds'].pop('main', None)
        return self._enter_main(kind, bundle, spec, pick, handle, report, [p['proposal_id'] for p in self.q.proposals('OPEN')])

    def _enter_main(self, kind, bundle, spec, pick, handle, report, open_proposals):
        session_id = spec.session_id
        run = Run(kind, session_id, None, None, handle, self.now(), spec)
        run.bundle_last = max(e['event_id'] for e in bundle)
        run.report_path = report
        run.bundle = bundle
        run.open_proposals = open_proposals
        self.runs[session_id] = run
        self.q.session_start(session_id, 'main', None)
        self.q.note_event(None, 'session_started', {'session': session_id, 'role': 'main', 'kind': kind, 'agent': pick.agent,
                                                      'model': pick.model, 'events': [e['event_id'] for e in bundle],
                                                      'signals': sorted({e['signal'] for e in bundle}), 'backend': self.backend.name})
        self.last.setdefault('mains', []).append({'session': session_id, 'kind': kind, 'signals': sorted({e['signal'] for e in bundle})})
        return run

    def _main_tool_args(self):
        """메인의 권한: 읽기, `hflow queue`, 보고서·입력 문서 폴더의 편집만. 그 밖은 묻지 않고 거부한다(dontAsk).

        `Edit(경로)` 규칙은 파일을 고치는 모든 도구(Write 포함)에 걸린다. `//`는 파일시스템 절대 경로다(Windows는 `//c/...`).
        """
        rules = ['Edit(%s/**)' % permission_path(folder) for folder in guard.main_write_dirs(self.flow, self.q.root)]
        # herdr 패널의 셸은 PowerShell이라 메인이 Bash 대신 PowerShell 도구를 고르기도 한다. 두 도구 모두 `hflow queue`로 좁힌다.
        # PowerShell은 `queue *`(공백+별표) 형태다: 실제 `dontAsk` 실행에서 `; 명령`·`| 명령`·`&&`·`> 파일`·앞의 변수 대입이 거부됨을 확인했다.
        return (['--permission-mode', 'dontAsk', '--allowedTools', 'Read', 'Glob', 'Grep'] + rules
                + ['Bash(%s queue:*)' % self.hflow, 'PowerShell(%s queue *)' % self.hflow])

    def _delay_main(self, kind):
        """실패가 아닌 이유로 못 띄웠다: 잠시 뒤 다시 본다(권한 요청은 서브가 기다리므로 짧게)."""
        if kind == 'main':
            self.main_retry_at = self.now() + dt.timedelta(seconds=self.p['EVENT_COALESCE'])
        else:
            self.perm_retry_at = self.now() + dt.timedelta(seconds=min(self.p['EVENT_COALESCE'], 10))

    def _main_failed(self, bundle):
        """이벤트를 맡은 메인의 실패. 권한 메인의 실패는 여기로 오지 않는다(다른 신호를 버리지 않게)."""
        self.state['main_fail'] += 1
        if self.state['main_fail'] >= self.p['MAIN_MAX_RETRY']:
            last = max(e['event_id'] for e in bundle)
            self.q.note_event(None, 'main_failed', {'events': [e['event_id'] for e in bundle], 'upto': last})
            if any(e['signal'] == 'PROPOSALS_PENDING' for e in bundle):
                # 제안을 맡은 메인이 계속 실패해 묶음을 넘겼다: 다시 올리기를 다 쓴 것으로 본다(최종 보고가 막히지 않게)
                for proposal in self.q.proposals('OPEN'):
                    self.state['proposal_offers'][proposal['proposal_id']] = self.p['MAIN_MAX_RETRY']
            self.state['main_cursor'] = max(self.state['main_cursor'], last)
            self.state['main_fail'] = 0
            self.main_retry_at = None
        else:
            self.main_retry_at = self.now() + dt.timedelta(seconds=self.p['EVENT_COALESCE'])

    def _after_main(self, run, code):
        if run.kind == 'perm':
            self._after_perm(run, code)
            return
        if code == 0 and not run.stage and not self._produced(run):
            self.q.note_event(None, 'main_unproductive', {'session': run.session_id})
            self.log('%s 메인이 아무것도 남기지 않고 끝났다: 같은 이벤트를 다시 낸다' % run.session_id)
            code = None
        if code != 0:
            self._main_failed(run.bundle)
            return
        upto = run.bundle_last
        if run.stage and run.bundle:
            upto = self._acked_upto(run)    # 컨텍스트 한도로 일찍 끝났다: 처리했다고 알린 이벤트까지만 넘어간다
        self.state['main_cursor'] = max(self.state['main_cursor'], upto)
        self.state['main_fail'] = 0
        self.main_retry_at = None
        if run.report_path and Path(run.report_path).is_file():
            self.state.setdefault('reports', []).append(str(run.report_path))
            del self.state['reports'][:-20]
        self._offer_again(run)

    def _produced(self, run):
        """정상 종료만으로는 처리했다고 보지 않는다: 보고서를 쓰거나 큐에 무언가를 남겼어야 한다."""
        if run.report_path and Path(run.report_path).is_file():
            return True
        return any(event['actor'] == 'main' for event in self.q.events(since=run.bundle_last))

    def _offer_again(self, run):
        """제안을 맡았는데 열린 채 남겼으면 다시 올린다(제안 하나당 `MAIN_MAX_RETRY`번까지)."""
        if not any(e['signal'] == 'PROPOSALS_PENDING' for e in run.bundle):
            return
        offers = self.state['proposal_offers']
        still = [p['proposal_id'] for p in self.q.proposals('OPEN') if p['proposal_id'] in run.open_proposals]
        for proposal_id in still:
            offers[proposal_id] = offers.get(proposal_id, 0) + 1
        again = [p for p in still if offers[p] < self.p['MAIN_MAX_RETRY']]
        if again:
            self.q.note_event(None, 'PROPOSALS_PENDING', {'open': len(still), 'again': again})

    def _after_perm(self, run, code):
        ids = [(e['payload'] or {}).get('req_id') for e in run.bundle]
        still = [i for i in ids if i and self.q.permission_request(i)['status'] == 'OPEN']
        if code == 0:      # 결정하지 않고 정상 종료했다(명령이 거부됐을 때도 0이다): 다시 물어도 같으니 바로 거부한다
            for req_id in still:
                self.q.expire_request(req_id, '메인이 결정하지 않고 끝났다')
        else:
            self._give_up_requests(still, '메인이 %d번 실패했다' % self.p['MAIN_MAX_RETRY'])

    def _acked_upto(self, run):
        """컨텍스트 한도에 닿은 메인이 `queue ack`로 알린 마지막 이벤트 id(묶음 안). 하나도 없으면 첫 이벤트까지(멈추지 않게 한다)."""
        first = run.bundle[0]['event_id']
        acked = [e['payload']['upto'] for e in self.q.events(type='main_ack', since=first - 1)
                 if (e['payload'] or {}).get('upto') and first <= e['payload']['upto'] <= run.bundle_last]
        upto = max(acked) if acked else first
        if upto < run.bundle_last:
            self.q.note_event(None, 'main_partial', {'session': run.session_id, 'acked_upto': upto, 'bundle_last': run.bundle_last})
        return upto

    # ---- 조회 -----------------------------------------------------------------

    def idle(self):
        """지금 하고 있는 일도, 바로 할 일도 없다(백오프·사람 대기만 남은 것은 idle로 본다)."""
        if self.runs or self.inflight:
            return False
        if any(task['report_kind'] == 'FINISH' for task in self.q.tasks('IN_PROGRESS')):
            return False
        if self.pending_signals() or self.q.open_permissions():
            return False
        return not self.q.ready_tasks() or bool(self.state['waiting'])

    def summary(self):
        """`hflow daemon status`·`hflow status`가 보여 줄 데몬 상태."""
        return {
            'running': is_running(self.flow),
            'backend': self.backend.name,
            'pid': self.state.get('pid'),
            'started_at': self.state.get('started_at'),
            'updated_at': self.state.get('updated_at'),
            'sandbox': self.sandbox_state(),
            'sessions': [run.record() | {'started': db.to_iso(run.started)} for run in self.runs.values()],
            'waiting': self.state.get('waiting', {}),
            'holds': self.state.get('holds', {}),
            'parked': {key: item.record() for key, item in self.parked.items()},
            'proposals_unhandled': self.unhandled_proposals(),
            'gate_defer': self.state.get('gate_defer', {}),
            'stuck': self.state.get('stuck', []),
            'main_cursor': self.state.get('main_cursor'),
            'reports': self.state.get('reports', [])[-5:],
            'errors': self.state.get('errors', [])[-5:],
        }
