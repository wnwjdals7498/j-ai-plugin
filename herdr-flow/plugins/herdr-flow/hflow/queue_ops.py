"""큐 코어: 전이표 검사, 검증, 파생 상태(READY/BLOCKED), events 자동 기록.

`Queue`가 LLM 세션(메인·서브)이 쓰는 쓰기 경로 전부이고 `hflow queue` CLI가 이것만 부른다.
데몬 전용 동작(리스, DONE 판정, 재시도 복귀 등)은 `queue_daemon.DaemonQueue`에만 있어 CLI로 나갈 수 없다.
"""
from __future__ import annotations

import collections
import contextlib
import json
import os
from pathlib import Path
import re
import shutil

from . import db, guard_paths, guard_secrets, guard_shell, params as params_mod, scope as scope_mod
from .guard_types import Context

STATUSES = ('PENDING', 'IN_PROGRESS', 'DONE', 'FAILED_RETRYABLE', 'FAILED_FATAL', 'NEEDS_HUMAN', 'CANCELLED')
TYPES = ('PLAN', 'RESEARCH', 'EDIT', 'DELETE', 'VERIFY')
SIZES = ('S', 'M', 'L')
FAIL_STATES = ('FAILED_FATAL', 'NEEDS_HUMAN', 'CANCELLED')  # 후속 작업이 영영 못 풀리는 선행 상태

# 4.4 허용 전이와 수행 주체(sub / main / daemon). 표에 없는 전이는 거부한다.
TRANSITIONS = {
    ('PENDING', 'IN_PROGRESS'): {'daemon'},
    ('PENDING', 'CANCELLED'): {'daemon', 'main'},
    ('IN_PROGRESS', 'DONE'): {'daemon'},
    ('IN_PROGRESS', 'PENDING'): {'daemon'},   # 세션을 띄우지 못하고 기다릴 때(시도 횟수를 쓰지 않는다)
    ('IN_PROGRESS', 'FAILED_RETRYABLE'): {'sub', 'daemon'},
    ('IN_PROGRESS', 'FAILED_FATAL'): {'sub', 'daemon'},
    ('IN_PROGRESS', 'NEEDS_HUMAN'): {'sub', 'daemon'},
    ('FAILED_RETRYABLE', 'PENDING'): {'daemon'},
    ('FAILED_RETRYABLE', 'FAILED_FATAL'): {'daemon'},
    ('FAILED_FATAL', 'PENDING'): {'main'},
    ('FAILED_FATAL', 'CANCELLED'): {'main'},
    ('FAILED_FATAL', 'NEEDS_HUMAN'): {'main'},
    ('NEEDS_HUMAN', 'PENDING'): {'main'},
    ('NEEDS_HUMAN', 'CANCELLED'): {'main'},
}

# 4.6 error_code 10종과 기본 분류.
CODE_CLASS = {
    'TIMEOUT': 'RETRY',
    'CONTEXT_HANDOFF': 'RETRY',
    'CONTEXT_KILLED': 'RETRY',
    'TOOL_ERROR': 'RETRY',
    'MERGE_CONFLICT': 'RETRY',
    'ACCEPTANCE_FAILED': 'RETRY',
    'SCOPE_VIOLATION': 'FATAL',
    'TASK_TOO_LARGE': 'FATAL',
    'SPEC_AMBIGUOUS': 'FATAL',
    'PERMISSION_DENIED': 'FATAL',
}
ERROR_CODES = tuple(CODE_CLASS)
REPEAT_FATAL_CODES = ('ACCEPTANCE_FAILED', 'SCOPE_VIOLATION')  # 반복되면 치명(4.6)
FIRST_RETRY_CODES = ('SCOPE_VIOLATION',)                       # 첫 위반만 재시도(7장 1번)
SUB_CODES = ('TOOL_ERROR', 'SPEC_AMBIGUOUS', 'PERMISSION_DENIED', 'ACCEPTANCE_FAILED')  # 서브가 보고할 수 있는 코드

REASON_LABEL = {'DEP_FAILED': '선행 실패', 'DEP_WAIT': '선행 대기', 'SCOPE_CONFLICT': '범위 충돌', 'BACKOFF': '백오프 중'}

TASK_ID = re.compile(r'^T-\d+$')
PROPOSAL_ID = re.compile(r'^P-\d+$')
REQUEST_ID = re.compile(r'^REQ-\d+$')

ARTIFACTS_DIR = 'artifacts'   # 큐 폴더 안: worktree를 지우기 전에 보존한 결정 문서·인계 노트·로그(`<작업>/files/<상대 경로>`)
FLOW_PREFIX = '@flow/'        # detail_log가 이 접두사로 시작하면 작업 폴더가 아니라 큐 폴더 기준 경로다
JSON_COLUMNS = ('target_scope', 'outputs')
SCOPE_CHECK_MAX = 200
PATH_ACTIONS = ('read', 'write', 'edit', 'delete')  # 허용 범위를 경로 glob으로 비교하는 요청 종류
PROPOSALS_DIR = 'proposals'   # 큐 폴더 안: 제안 명세의 사본(제안한 작업의 worktree가 지워져도 남는다)
SPEC_MAX_BYTES = 256 * 1024
HUMAN_PREFIX = '[사람] '      # `deny --human`: L1 훅이 이 거부를 받으면 작업을 NEEDS_HUMAN으로 넘긴다(L2 -> L3)


class QueueError(Exception):
    """큐 CLI가 거부하는 모든 오류. `exit_code`가 CLI 종료 코드다."""
    exit_code = 2

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class ValidationError(QueueError):
    exit_code = 2  # 입력 오류·대상 없음


class TransitionError(QueueError):
    exit_code = 3  # 현재 상태에서 할 수 없는 일


class RoleError(QueueError):
    exit_code = 4  # 이 주체가 할 수 없는 일


class Actor(collections.namedtuple('Actor', 'role label')):
    __slots__ = ()


DAEMON = Actor('daemon', 'daemon')
MAIN = Actor('main', 'main')


def sub_actor(task_id):
    return Actor('sub', 'sub-%s' % task_id)


def _dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


class Queue:
    def __init__(self, conn, root, params, flow, clock=None):
        self.conn = conn
        self.root = Path(root)
        self.params = params
        self.flow = Path(flow)
        self._clock = clock

    # ---- 열기·시간·트랜잭션 -------------------------------------------------

    @classmethod
    def open(cls, cwd=None, env=None, clock=None):
        env = os.environ if env is None else env
        flow = db.flow_dir(cwd, env)
        root = db.work_root(cwd, env)
        try:
            params = params_mod.load(flow, env)
        except params_mod.ParamsError as exc:
            raise ValidationError('BAD_PARAMS', str(exc))
        return cls(db.connect(flow, params['BUSY_TIMEOUT']), root, params, flow, clock)

    def close(self):
        self.conn.close()

    def now(self, value=None):
        """시각 문자열(UTC ISO). 시험은 `clock`이나 `value`로 시간을 고정한다."""
        if value is not None:
            return db.to_iso(value)
        return db.to_iso(self._clock() if self._clock else None)

    @contextlib.contextmanager
    def txn(self):
        with db.write_txn(self.conn):
            yield

    # ---- 읽기 ---------------------------------------------------------------

    def _get(self, task_id):
        row = self.conn.execute('SELECT * FROM tasks WHERE task_id = ?', (task_id,)).fetchone()
        if row is None:
            raise ValidationError('NOT_FOUND', '작업이 없다: %s' % task_id)
        return dict(row)

    def _parsed(self, raw):
        task = dict(raw)
        for key in JSON_COLUMNS:
            task[key] = json.loads(task[key]) if task.get(key) else []
        task['depends_on'] = [r[0] for r in self.conn.execute(
            'SELECT depends_on FROM task_deps WHERE task_id = ? ORDER BY depends_on', (task['task_id'],))]
        return task

    def task(self, task_id):
        return self._parsed(self._get(task_id))

    def tasks(self, status=None):
        sql = 'SELECT * FROM tasks'
        args = ()
        if status:
            sql += ' WHERE status = ?'
            args = (status,)
        rows = self.conn.execute(sql + ' ORDER BY priority, created_at, task_id', args).fetchall()
        return [self._parsed(dict(row)) for row in rows]

    def events(self, task_id=None, since=0, limit=None, type=None):
        sql, args = 'SELECT * FROM events WHERE event_id > ?', [since]
        if task_id:
            sql += ' AND task_id = ?'
            args.append(task_id)
        if type:
            sql += ' AND type = ?'
            args.append(type)
        sql += ' ORDER BY event_id'
        if limit:
            sql += ' LIMIT %d' % int(limit)
        out = []
        for row in self.conn.execute(sql, args):
            item = dict(row)
            item['payload'] = json.loads(item['payload']) if item['payload'] else None
            out.append(item)
        return out

    def _emit(self, actor, type, task_id=None, payload=None):
        label = actor.label if isinstance(actor, Actor) else str(actor)
        self.conn.execute('INSERT INTO events(ts, task_id, actor, type, payload) VALUES (?,?,?,?,?)',
                          (self.now(), task_id, label, type, _dumps(payload) if payload is not None else None))

    # ---- 검증 보조 ----------------------------------------------------------

    def rel_path(self, value, what):
        """작업 폴더 안의 경로인지 확인하고 `/` 구분 상대 경로로 돌려준다(링크가 밖을 가리켜도 거부)."""
        text = str(value).strip()
        if not text or '\0' in text:
            raise ValidationError('BAD_PATH', '%s 경로가 비어 있다' % what)
        path = Path(text)
        if not path.is_absolute():
            path = self.root / path
        real = os.path.normcase(os.path.realpath(path))
        base = os.path.normcase(os.path.realpath(self.root))
        try:
            inside = os.path.commonpath([real, base]) == base
        except ValueError:
            inside = False
        if not inside or real == base:
            raise ValidationError('PATH_OUTSIDE', '%s 경로가 작업 폴더 밖이다: %s' % (what, text))
        return os.path.relpath(os.path.realpath(path), os.path.realpath(self.root)).replace('\\', '/')

    def existing_file(self, value, what):
        rel = self.rel_path(value, what)
        target = self.root / rel
        if not target.is_file():
            raise ValidationError('FILE_MISSING', '%s 파일이 없다: %s' % (what, rel))
        return rel

    def _acceptance(self, value, scope=()):
        """등록할 acceptance 명령. L1의 거부 목록에 걸리는 것은 큐에 넣지 않는다(자동 허용과 병합 관문이 그대로 실행한다)."""
        text = (value or '').strip() or None
        if text is None:
            return None
        ctx = Context(task_id='T-0', worktree=str(self.root), scope=tuple(scope), flow_dir=str(self.flow), cwd=str(self.root),
                      bulk_threshold=int(self.params['BULK_DELETE_THRESHOLD']))
        denial = guard_shell.acceptance_denial(text, ctx)
        if denial:
            raise ValidationError('ACCEPTANCE_DENIED', 'acceptance가 거부 목록에 걸린다(%s): %s' % (denial.rule, denial.reason))
        return text

    def _not_protected(self, rel):
        """명세 경로가 비밀·큐·`.git`이면 거부한다(명세는 다른 세션의 작업 폴더로 복사된다)."""
        kind = guard_paths.protected_kind(guard_paths.parts_lower(rel))
        if kind in ('queue', 'git', 'secret'):
            raise ValidationError('SPEC_PROTECTED', '명세로 쓸 수 없는 경로다(%s): %s' % (kind, rel))

    def _scope(self, patterns):
        try:
            return scope_mod.normalize_scope(patterns)
        except scope_mod.ScopeError as exc:
            raise ValidationError('BAD_SCOPE', str(exc))

    def _text(self, value, name, limit, required=True):
        text = ' '.join(str(value or '').split())
        if required and not text:
            raise ValidationError('EMPTY_' + name.upper(), '%s가 비어 있다' % name)
        if len(text) > limit:
            raise ValidationError('%s_TOO_LONG' % name.upper(), '%s는 %d자 이하여야 한다(지금 %d자)' % (name, limit, len(text)))
        return text

    def _summary(self, value):
        return self._text(value, 'summary', self.params['SUMMARY_MAX'])

    def _choice(self, value, choices, what):
        if value not in choices:
            raise ValidationError('BAD_' + what.upper(), '%s는 %s 중 하나여야 한다: %r' % (what, '/'.join(choices), value))
        return value

    def _need_role(self, actor, roles, what):
        if actor.role not in roles:
            raise RoleError('ROLE_FORBIDDEN', '%s는 %s만 할 수 있다(지금 %s)' % (what, '/'.join(sorted(roles)), actor.role))

    def _check_worker(self, task, worker):
        if worker and task['worker_id'] != worker:
            raise RoleError('WORKER_MISMATCH', '%s는 다른 작업자(%s)의 것이다. 리스가 넘어갔을 수 있다' % (task['task_id'], task['worker_id']))

    def _check_pair(self, task, to, actor):
        pair = (task['status'], to)
        if pair not in TRANSITIONS:
            raise TransitionError('INVALID_TRANSITION', '%s: %s -> %s 전이는 허용되지 않는다' % (task['task_id'], pair[0], to))
        if actor.role not in TRANSITIONS[pair]:
            raise RoleError('ROLE_FORBIDDEN', '%s: %s -> %s 전이는 %s만 할 수 있다(지금 %s)' % (
                task['task_id'], pair[0], to, '/'.join(sorted(TRANSITIONS[pair])), actor.role))

    # ---- 전이 ---------------------------------------------------------------

    def move(self, task_id, to, actor, fields=None, extra=None):
        """전이표 검사를 거쳐 상태를 바꾸고 events에 기록한다(쓰기 트랜잭션 안에서 부른다).

        `fields`는 같은 갱신에서 함께 바꿀 열이다. 조건(결정 문서·인간 결정·재시도 횟수)은 바뀐 뒤 값으로 검사한다.
        """
        with self.txn():
            task = self._get(task_id)
            self._check_pair(task, to, actor)
            now = self.now()
            new = dict(task)
            new.update(fields or {})
            new['status'] = to
            new['updated_at'] = now
            if to == 'NEEDS_HUMAN':
                new['human_decision'] = None  # 앞 질문의 답으로 새 질문을 되살리지 않는다(값은 events에 남긴다)
            if task['status'] == 'IN_PROGRESS':
                new['worker_id'] = (fields or {}).get('worker_id')
                new['lease_expires_at'] = (fields or {}).get('lease_expires_at')
            self._check_conditions(task, new, now)
            changed = {key: value for key, value in new.items() if task.get(key) != value}
            assignments = ', '.join('%s = ?' % key for key in changed)
            cursor = self.conn.execute('UPDATE tasks SET %s WHERE task_id = ? AND status = ?' % assignments,
                                       list(changed.values()) + [task_id, task['status']])
            if cursor.rowcount != 1:
                raise TransitionError('STATE_CHANGED', '%s 상태가 그 사이에 바뀌었다' % task_id)
            payload = {'from': task['status'], 'to': to}
            if to == 'NEEDS_HUMAN' and task.get('human_decision'):
                payload['previous_decision'] = task['human_decision']
            if new.get('error_code'):
                payload['error_code'] = new['error_code']
            payload.update(extra or {})
            self._emit(actor, 'transition', task_id, payload)
            if to in ('FAILED_FATAL', 'NEEDS_HUMAN'):
                dependents = self.dependents(task_id)
                if dependents:
                    self._emit(DAEMON, 'DEPENDENCY_FAILED', task_id, {'failed': task_id, 'status': to, 'dependents': dependents})
            return self._parsed(self._get(task_id))

    def _check_conditions(self, old, new, now):
        pair = (old['status'], new['status'])
        if new['status'] == 'NEEDS_HUMAN' and not new.get('decision_doc'):
            raise ValidationError('DECISION_DOC_REQUIRED', 'NEEDS_HUMAN은 decision_doc이 있어야 한다')
        if pair == ('NEEDS_HUMAN', 'PENDING') and not (new.get('human_decision') or '').strip():
            raise ValidationError('HUMAN_DECISION_REQUIRED', 'NEEDS_HUMAN을 되살리려면 human_decision이 기록돼 있어야 한다')
        if pair == ('FAILED_RETRYABLE', 'PENDING'):
            if new.get('error_code') != 'CONTEXT_HANDOFF' and new['attempt'] >= new['max_attempts']:
                raise TransitionError('ATTEMPTS_EXHAUSTED', '재시도 횟수를 다 썼다(attempt %d/%d)' % (new['attempt'], new['max_attempts']))
            if new.get('next_attempt_at') and new['next_attempt_at'] > now:
                raise TransitionError('BACKOFF_ACTIVE', '백오프가 끝나지 않았다(%s까지)' % new['next_attempt_at'])
        if pair == ('FAILED_RETRYABLE', 'FAILED_FATAL'):
            exhausted = new['attempt'] >= new['max_attempts']
            too_large = new.get('error_code') == 'TASK_TOO_LARGE' and new['handoff_count'] > self.params['MAX_HANDOFFS']
            if not (exhausted or too_large):
                raise TransitionError('NOT_EXHAUSTED', '재시도가 남아 있어 치명으로 바꿀 수 없다')

    # ---- 파생 상태 ----------------------------------------------------------

    def derived(self, now=None):
        """PENDING 작업마다 {'state': READY|BLOCKED, 'reasons': [...]}. 저장하지 않고 조회할 때 계산한다."""
        now = self.now(now)
        rows = self.conn.execute('SELECT task_id, status, target_scope, next_attempt_at FROM tasks').fetchall()
        status = {r['task_id']: r['status'] for r in rows}
        deps = collections.defaultdict(list)
        for r in self.conn.execute('SELECT task_id, depends_on FROM task_deps'):
            deps[r['task_id']].append(r['depends_on'])
        running = [(r['task_id'], json.loads(r['target_scope'])) for r in rows if r['status'] == 'IN_PROGRESS']
        memo = {}

        def upstream_failed(tid, trail=()):
            if tid in memo:
                return memo[tid]
            result = False
            if tid not in trail:
                for dep in deps.get(tid, ()):
                    state = status.get(dep)
                    if state in FAIL_STATES or (state == 'PENDING' and upstream_failed(dep, trail + (tid,))):
                        result = True
                        break
            memo[tid] = result
            return result

        out = {}
        for r in rows:
            if r['status'] != 'PENDING':
                continue
            tid = r['task_id']
            reasons = []
            failed = waiting = False
            for dep in deps.get(tid, ()):
                state = status.get(dep)
                if state == 'DONE':
                    continue
                if state in FAIL_STATES or (state == 'PENDING' and upstream_failed(dep)):
                    failed = True
                else:
                    waiting = True
            if failed:
                reasons.append('DEP_FAILED')
            if waiting:
                reasons.append('DEP_WAIT')
            mine = json.loads(r['target_scope'])
            if any(other != tid and scope_mod.overlaps(mine, theirs) for other, theirs in running):
                reasons.append('SCOPE_CONFLICT')
            if r['next_attempt_at'] and r['next_attempt_at'] > now:
                reasons.append('BACKOFF')
            out[tid] = {'state': 'BLOCKED' if reasons else 'READY', 'reasons': reasons}
        return out

    def ready_tasks(self, now=None, limit=None):
        """실행 가능한 작업(우선순위, 등록 시각 순)."""
        states = self.derived(now)
        rows = [t for t in self.tasks('PENDING') if states[t['task_id']]['state'] == 'READY']
        return rows[:limit] if limit else rows

    def dependents(self, task_id):
        """직간접으로 이 작업에 의존하며 아직 끝나지 않은(DONE·CANCELLED 아닌) 작업 목록."""
        children = collections.defaultdict(list)
        for r in self.conn.execute('SELECT task_id, depends_on FROM task_deps'):
            children[r['depends_on']].append(r['task_id'])
        seen, order, stack = set(), [], [task_id]
        while stack:
            for child in sorted(children.get(stack.pop(), ())):
                if child not in seen:
                    seen.add(child)
                    order.append(child)
                    stack.append(child)
        status = {r['task_id']: r['status'] for r in self.conn.execute('SELECT task_id, status FROM tasks')}
        return [{'task_id': tid, 'status': status[tid]} for tid in order if status[tid] not in ('DONE', 'CANCELLED')]

    def _would_cycle(self, task_id, deps):
        """task_id가 deps에 의존하게 하면 순환이 생기는가(deps 중 task_id의 후손이 있는가)."""
        if task_id in deps:
            return True
        children = collections.defaultdict(list)
        for r in self.conn.execute('SELECT task_id, depends_on FROM task_deps'):
            children[r['depends_on']].append(r['task_id'])
        seen, stack = set(), [task_id]
        while stack:
            for child in children.get(stack.pop(), ()):
                if child in deps:
                    return True
                if child not in seen:
                    seen.add(child)
                    stack.append(child)
        return False

    def _deps(self, deps, task_id=None):
        result = []
        for dep in deps or ():
            for item in str(dep).split(','):
                item = item.strip()
                if item and item not in result:
                    result.append(item)
        for dep in result:
            if not TASK_ID.match(dep):
                raise ValidationError('BAD_DEP', '의존 작업 id 형식이 아니다: %s' % dep)
            row = self.conn.execute('SELECT status FROM tasks WHERE task_id = ?', (dep,)).fetchone()
            if row is None:
                raise ValidationError('NOT_FOUND', '의존 작업이 없다: %s' % dep)
            if row['status'] == 'CANCELLED':
                raise ValidationError('DEP_CANCELLED', '취소된 작업에는 의존할 수 없다: %s' % dep)
        if task_id and self._would_cycle(task_id, result):
            raise ValidationError('DEP_CYCLE', '의존성이 순환한다: %s' % task_id)
        return result

    # ---- 등록·제안 ----------------------------------------------------------

    def add_task(self, *, type, spec, scope, size, deps=(), acceptance=None, priority=100, parent=None,
                 max_attempts=None, actor=MAIN, stored_spec=None):
        """`stored_spec`은 큐 폴더 사본(`@flow/...`)을 명세로 쓰는 내부 경로다(`accept`만 준다)."""
        self._need_role(actor, {'main', 'daemon'}, 'add')
        type = self._choice(type, TYPES, 'type')
        size = self._choice(size, SIZES, 'size')
        with self.txn():
            spec_path = stored_spec or self.rel_path(spec, 'spec')
            if not stored_spec:
                self._not_protected(spec_path)
            patterns = self._scope(scope)
            command = self._acceptance(acceptance, patterns)
            dep_ids = self._deps(deps)
            if parent:
                self._get(parent)
            attempts = self.params['MAX_ATTEMPTS'] if max_attempts is None else max_attempts
            if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 1:
                raise ValidationError('BAD_MAX_ATTEMPTS', 'max_attempts는 1 이상의 정수여야 한다')
            if not isinstance(priority, int):
                raise ValidationError('BAD_PRIORITY', 'priority는 정수여야 한다')
            now = self.now()
            task_id = db.next_id(self.conn, 'T')
            self.conn.execute(
                'INSERT INTO tasks(task_id, parent_id, type, status, priority, size_budget, spec_path, target_scope, acceptance,'
                ' max_attempts, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                (task_id, parent, type, 'PENDING', priority, size, spec_path, _dumps(patterns),
                 command, attempts, now, now))
            for dep in dep_ids:
                self.conn.execute('INSERT INTO task_deps(task_id, depends_on) VALUES (?,?)', (task_id, dep))
            self._emit(actor, 'task_added', task_id, {'type': type, 'size': size, 'depends_on': dep_ids, 'parent': parent})
            return self.task(task_id)

    def propose(self, from_task, *, spec, scope, reason, type='EDIT', size='M', deps=(), acceptance=None,
                priority=100, actor):
        self._need_role(actor, {'sub', 'daemon'}, 'propose')
        type = self._choice(type, TYPES, 'type')
        size = self._choice(size, SIZES, 'size')
        with self.txn():
            task = self._get(from_task)
            if actor.role == 'sub' and task['status'] != 'IN_PROGRESS':
                raise TransitionError('NOT_IN_PROGRESS', '%s는 진행 중이 아니라 제안할 수 없다(%s)' % (from_task, task['status']))
            spec_path = self.existing_file(spec, 'spec')
            self._not_protected(spec_path)
            source = self.root / spec_path
            if source.stat().st_size > SPEC_MAX_BYTES:
                raise ValidationError('SPEC_TOO_LARGE', '명세가 %d바이트를 넘는다' % SPEC_MAX_BYTES)
            if guard_secrets.scan(source.read_text(encoding='utf-8', errors='replace'))[0]:
                raise ValidationError('SPEC_SECRET', '명세에 비밀 값이 들어 있다: %s' % spec_path)
            patterns = self._scope(scope)
            command = self._acceptance(acceptance, patterns)
            reason = self._text(reason, 'reason', self.params['REASON_MAX'])
            dep_ids = self._proposal_deps(deps)
            proposal_id = db.next_id(self.conn, 'P')
            now = self.now()
            saved = self.flow / PROPOSALS_DIR / proposal_id / Path(spec_path).name
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(str(source), str(saved))
            stored = FLOW_PREFIX + saved.relative_to(self.flow).as_posix()
            self.conn.execute(
                'INSERT INTO proposals(proposal_id, from_task, spec_path, target_scope, reason, status, created_at, type,'
                ' size_budget, acceptance, depends_on, priority) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                (proposal_id, from_task, stored, _dumps(patterns), reason, 'OPEN', now, type, size,
                 command, _dumps(dep_ids), priority))
            self._emit(actor, 'proposal_created', from_task, {'proposal_id': proposal_id})
            open_count = self.conn.execute("SELECT COUNT(*) FROM proposals WHERE status = 'OPEN'").fetchone()[0]
            if open_count >= self.params['PROPOSAL_BATCH']:
                self._emit(DAEMON, 'PROPOSALS_PENDING', None, {'open': open_count})
            return self.proposal(proposal_id)

    def _proposal_deps(self, deps):
        result = []
        for dep in deps or ():
            for item in str(dep).split(','):
                item = item.strip()
                if item and item not in result:
                    result.append(item)
        for dep in result:
            if TASK_ID.match(dep):
                self._deps([dep])
            elif PROPOSAL_ID.match(dep):
                row = self.conn.execute('SELECT status FROM proposals WHERE proposal_id = ?', (dep,)).fetchone()
                if row is None or row['status'] == 'REJECTED':
                    raise ValidationError('BAD_DEP', '의존 제안이 없거나 반려됐다: %s' % dep)
            else:
                raise ValidationError('BAD_DEP', '의존 id 형식이 아니다: %s' % dep)
        return result

    def proposal(self, proposal_id):
        row = self.conn.execute('SELECT * FROM proposals WHERE proposal_id = ?', (proposal_id,)).fetchone()
        if row is None:
            raise ValidationError('NOT_FOUND', '제안이 없다: %s' % proposal_id)
        item = dict(row)
        item['target_scope'] = json.loads(item['target_scope'])
        item['depends_on'] = json.loads(item['depends_on']) if item['depends_on'] else []
        item['spec_file'] = str(self.spec_file(item['spec_path']))
        return item

    def spec_file(self, spec_path):
        """저장된 명세 경로의 실제 파일 위치."""
        if spec_path.startswith(FLOW_PREFIX):
            return self.flow / spec_path[len(FLOW_PREFIX):]
        return self.root / spec_path

    def proposals(self, status='OPEN'):
        return [self.proposal(r[0]) for r in self.conn.execute(
            'SELECT proposal_id FROM proposals WHERE status = ? ORDER BY proposal_id', (status,))]

    def accept(self, proposal_id, *, edit_spec=None, scope=None, size=None, deps=None, acceptance=None,
               priority=None, actor=MAIN, no_acceptance=False):
        """제안이 acceptance를 냈으면 승인하는 쪽이 `acceptance`로 다시 적거나 `no_acceptance`로 빼야 한다(읽지 않고 승인할 수 없게)."""
        self._need_role(actor, {'main'}, 'accept')
        with self.txn():
            item = self.proposal(proposal_id)
            if item['status'] != 'OPEN':
                raise TransitionError('PROPOSAL_CLOSED', '%s는 이미 %s다' % (proposal_id, item['status']))
            if item['acceptance'] and acceptance is None and not no_acceptance:
                raise ValidationError('ACCEPTANCE_UNCONFIRMED', '제안이 acceptance를 냈다: `%s`. 읽어 보고 --acceptance "<명령>"으로 '
                                      '다시 적거나 --no-acceptance로 뺀다' % item['acceptance'])
            dep_ids = []
            for dep in (item['depends_on'] if deps is None else self._proposal_deps(deps)):
                if PROPOSAL_ID.match(dep):
                    mapped = self.conn.execute('SELECT accepted_task FROM proposals WHERE proposal_id = ?', (dep,)).fetchone()
                    if mapped is None or not mapped[0]:
                        raise ValidationError('DEP_NOT_ACCEPTED', '먼저 %s를 승인해야 한다' % dep)
                    dep = mapped[0]
                dep_ids.append(dep)
            stored = item['spec_path'] if not edit_spec and item['spec_path'].startswith(FLOW_PREFIX) else None
            task = self.add_task(
                type=item['type'], spec=edit_spec or item['spec_path'], stored_spec=stored, scope=scope or item['target_scope'],
                size=size or item['size_budget'], deps=dep_ids, acceptance=None if no_acceptance else acceptance,
                priority=item['priority'] if priority is None else priority, parent=item['from_task'], actor=actor)
            now = self.now()
            self.conn.execute("UPDATE proposals SET status = 'ACCEPTED', accepted_task = ?, decided_at = ? WHERE proposal_id = ?",
                              (task['task_id'], now, proposal_id))
            self._emit(actor, 'proposal_accepted', task['task_id'], {'proposal_id': proposal_id, 'edited': bool(edit_spec or scope or size or deps)})
            return task

    def reject(self, proposal_id, *, reason, actor=MAIN):
        self._need_role(actor, {'main'}, 'reject')
        with self.txn():
            item = self.proposal(proposal_id)
            if item['status'] != 'OPEN':
                raise TransitionError('PROPOSAL_CLOSED', '%s는 이미 %s다' % (proposal_id, item['status']))
            reason = self._text(reason, 'reason', self.params['DECISION_MAX'])
            self.conn.execute("UPDATE proposals SET status = 'REJECTED', decided_at = ?, decision_reason = ? WHERE proposal_id = ?",
                              (self.now(), reason, proposal_id))
            self._emit(actor, 'proposal_rejected', item['from_task'], {'proposal_id': proposal_id, 'reason': reason})
            return self.proposal(proposal_id)

    # ---- 서브 종료 보고 -----------------------------------------------------

    def finish(self, task_id, *, summary, outputs=(), log=None, actor, worker=None):
        """종료 보고만 기록한다. 상태는 IN_PROGRESS 그대로이고 DONE 판정은 데몬의 병합 관문이 한다."""
        self._need_role(actor, {'sub', 'daemon'}, 'finish')
        with self.txn():
            task = self._get(task_id)
            if task['status'] != 'IN_PROGRESS':
                raise TransitionError('NOT_IN_PROGRESS', '%s는 진행 중이 아니라 종료 보고를 할 수 없다(%s)' % (task_id, task['status']))
            self._check_worker(task, worker)
            self._not_reported(task, actor)
            summary = self._summary(summary)
            out = [self.rel_path(p, 'outputs') for p in (outputs or ())]
            log_path = self.rel_path(log, 'log') if log else None
            now = self.now()
            self.conn.execute(
                "UPDATE tasks SET report_kind = 'FINISH', report_at = ?, summary = ?, outputs = ?, "
                "detail_log = COALESCE(?, detail_log), updated_at = ? WHERE task_id = ?",
                (now, summary, _dumps(out), log_path, now, task_id))
            self._emit(actor, 'report', task_id, {'kind': 'FINISH', 'outputs': out})
            return self.task(task_id)

    def _not_reported(self, task, actor):
        if actor.role == 'sub' and task['report_kind']:
            raise TransitionError('ALREADY_REPORTED', '%s는 이미 종료 보고(%s)가 있다' % (task['task_id'], task['report_kind']))

    def failure_streak(self, task_id, code):
        """마지막 재등록 이후 같은 error_code로 연속 실패한 횟수."""
        count = 0
        for row in self.conn.execute(
                "SELECT type, payload FROM events WHERE task_id = ? AND type IN ('transition','requeue') ORDER BY event_id DESC",
                (task_id,)):
            if row['type'] == 'requeue':
                break
            payload = json.loads(row['payload'] or '{}')
            if payload.get('to') in ('FAILED_RETRYABLE', 'FAILED_FATAL'):
                if payload.get('error_code') != code:
                    break
                count += 1
        return count

    def retry_allowed(self, task_id, code):
        """이 실패를 재시도로 처리해도 되는가(4.6 분류, 반복 규칙, 7장 첫 위반 규칙)."""
        streak = self.failure_streak(task_id, code)
        if code in FIRST_RETRY_CODES:
            return streak == 0
        if CODE_CLASS[code] != 'RETRY':
            return False
        if code in REPEAT_FATAL_CODES:
            return streak + 1 < self.params['REPEAT_FATAL']
        return True

    def backoff_until(self, attempt, now=None):
        table = self.params['BACKOFF']
        seconds = table[min(max(attempt, 1), len(table)) - 1]
        return db.add_seconds(self.now(now), seconds)

    def _fail(self, task_id, *, code, retryable, summary, log, actor, worker=None, restrict_codes=None, extra=None,
              log_stored=None):
        code = self._choice(code, ERROR_CODES, 'code')
        if restrict_codes is not None and code not in restrict_codes:
            raise ValidationError('CODE_NOT_ALLOWED', '서브가 보고할 수 없는 코드다: %s(가능: %s)' % (code, ', '.join(restrict_codes)))
        if retryable is True and CODE_CLASS[code] != 'RETRY' and code not in FIRST_RETRY_CODES:
            raise ValidationError('CODE_NOT_RETRYABLE', '%s는 치명 분류라 --retryable을 쓸 수 없다' % code)
        with self.txn():
            task = self._get(task_id)
            self._check_pair(task, 'FAILED_FATAL', actor)
            self._check_worker(task, worker)
            self._not_reported(task, actor)
            summary = self._summary(summary)
            log_path = log_stored or (self.rel_path(log, 'log') if log else None)
            want_retry = (self.retry_allowed(task_id, code) if retryable is None else
                          bool(retryable) and self.retry_allowed(task_id, code))
            to = 'FAILED_RETRYABLE' if want_retry else 'FAILED_FATAL'
            now = self.now()
            fields = {'error_code': code, 'summary': summary,
                      'next_attempt_at': self.backoff_until(task['attempt']) if want_retry else None}
            if actor.role == 'sub':
                fields.update(report_kind='FAIL', report_at=now)
            if log_path:
                fields['detail_log'] = log_path
            return self.move(task_id, to, actor, fields, extra)

    def fail(self, task_id, *, code, retryable, summary, log=None, actor, worker=None):
        """서브용: IN_PROGRESS -> FAILED_RETRYABLE/FAILED_FATAL. 반복 규칙에 걸리면 --retryable이어도 치명이 된다."""
        restrict = SUB_CODES if actor.role == 'sub' else None
        return self._fail(task_id, code=code, retryable=bool(retryable), summary=summary, log=log, actor=actor,
                          worker=worker, restrict_codes=restrict)

    def handoff(self, task_id, *, note, summary=None, actor, worker=None):
        """서브용: 인계 노트를 남기고 종료. IN_PROGRESS -> FAILED_RETRYABLE(CONTEXT_HANDOFF), attempt는 그대로."""
        self._need_role(actor, {'sub', 'daemon'}, 'handoff')
        with self.txn():
            task = self._get(task_id)
            self._check_pair(task, 'FAILED_RETRYABLE', actor)
            self._check_worker(task, worker)
            self._not_reported(task, actor)
            note_path = self.existing_file(note, 'note')
            fields = {'error_code': 'CONTEXT_HANDOFF', 'handoff_note': note_path, 'handoff_count': task['handoff_count'] + 1,
                      'next_attempt_at': None, 'report_kind': 'HANDOFF', 'report_at': self.now()}
            if summary:
                fields['summary'] = self._summary(summary)
            return self.move(task_id, 'FAILED_RETRYABLE', actor, fields)

    def human(self, task_id, *, doc, summary, actor, worker=None):
        """결정 문서를 남기고 NEEDS_HUMAN으로. 서브는 IN_PROGRESS에서, 메인은 FAILED_FATAL에서 부른다."""
        with self.txn():
            task = self._get(task_id)
            self._check_pair(task, 'NEEDS_HUMAN', actor)
            if task['status'] == 'IN_PROGRESS':
                self._check_worker(task, worker)
                self._not_reported(task, actor)
            doc_path = self.existing_file(doc, 'doc')
            if not (self.root / doc_path).stat().st_size:
                raise ValidationError('DECISION_DOC_EMPTY', '결정 문서가 비어 있다: %s' % doc_path)
            fields = {'decision_doc': doc_path, 'summary': self._summary(summary)}
            if task['status'] == 'IN_PROGRESS':
                fields.update(report_kind='HUMAN', report_at=self.now())
            return self.move(task_id, 'NEEDS_HUMAN', actor, fields)

    # ---- 메인 판단 ----------------------------------------------------------

    def requeue(self, task_id, *, spec=None, scope=None, deps=None, acceptance=None, size=None, decision=None,
                actor=MAIN):
        """FAILED_FATAL / NEEDS_HUMAN -> PENDING. 명세·범위를 고쳐 재등록한다."""
        self._need_role(actor, {'main'}, 'requeue')
        with self.txn():
            task = self._get(task_id)
            if task['status'] not in ('FAILED_FATAL', 'NEEDS_HUMAN'):
                raise TransitionError('INVALID_TRANSITION', '%s: %s 상태는 requeue 대상이 아니다(FAILED_FATAL·NEEDS_HUMAN만)' % (task_id, task['status']))
            fields = {'worker_id': None, 'lease_expires_at': None, 'next_attempt_at': None,
                      'report_kind': None, 'report_at': None}
            if spec:
                fields['spec_path'] = self.rel_path(spec, 'spec')
            if scope:
                fields['target_scope'] = _dumps(self._scope(scope))
            if size:
                fields['size_budget'] = self._choice(size, SIZES, 'size')
            if acceptance is not None:
                patterns = json.loads(fields.get('target_scope') or task['target_scope'])
                fields['acceptance'] = self._acceptance(acceptance, patterns)
            if decision is not None:
                fields['human_decision'] = self._text(decision, 'decision', 500)
            if task['status'] == 'FAILED_FATAL':
                self._requeue_limit(task_id)
            # NEEDS_HUMAN은 모델의 실패가 아니라 사람에게 묻는 일이다. 결정이 있어야만 되살아나므로(HUMAN_DECISION_REQUIRED) 끝없이 돌지 않고,
            # 시도 횟수를 이어받으면 사람이 답한 작업이 `hard`(성능 L)로 올라가 배정이 막히거나 시도 상한을 먼저 쓴다.
            fields.update(attempt=0, handoff_count=0)
            if deps is not None:
                dep_ids = self._deps(deps, task_id)
                self.conn.execute('DELETE FROM task_deps WHERE task_id = ?', (task_id,))
                for dep in dep_ids:
                    self.conn.execute('INSERT INTO task_deps(task_id, depends_on) VALUES (?,?)', (task_id, dep))
            result = self.move(task_id, 'PENDING', actor, fields, {'requeue': True})
            self._emit(actor, 'requeue', task_id, {'from': task['status'], 'edited': sorted(k for k in ('spec_path', 'target_scope', 'size_budget', 'acceptance', 'human_decision') if k in fields)})
            return result

    def _requeue_limit(self, task_id):
        """실패한 작업을 사람 모르게 끝없이 다시 돌리지 않는다: 마지막 사람 결정 뒤 `MAX_REQUEUES`번까지."""
        count = 0
        for row in self.conn.execute(
                "SELECT type, payload FROM events WHERE task_id = ? AND type IN ('requeue','HUMAN_DECISION_RECEIVED') "
                "ORDER BY event_id DESC", (task_id,)):
            if row['type'] != 'requeue':
                break
            if json.loads(row['payload'] or '{}').get('from') == 'FAILED_FATAL':
                count += 1
        if count >= self.params['MAX_REQUEUES']:
            raise TransitionError('REQUEUE_LIMIT', '%s는 이미 %d번 다시 등록했다. 결정 문서를 쓰고 `queue human`으로 사람에게 넘긴다' % (task_id, count))

    def cancel(self, task_id, *, reason=None, cascade=False, actor=MAIN):
        """작업을 취소한다. `cascade`면 후속 PENDING도 함께 취소한다(설계서 4.5·8.2).

        연쇄는 한 트랜잭션이라 하나라도 거부되면 전부 되돌아간다. 취소할 수 없는 후속(진행 중 등)은 건드리지 않고
        `skipped`로 알린다. 데몬은 `DaemonQueue.cancel_cascade`로도 같은 일을 한다.
        """
        extra = {}
        if reason:
            extra['reason'] = self._text(reason, 'reason', self.params['DECISION_MAX'])
        with self.txn():
            result = self.move(task_id, 'CANCELLED', actor, None, extra)
            cascaded, skipped = [], []
            if cascade:
                for dep in self.dependents(task_id):
                    if dep['status'] == 'PENDING':
                        self.move(dep['task_id'], 'CANCELLED', actor, None,
                                  {'cascade_from': task_id, 'reason': extra.get('reason') or '선행 작업 취소'})
                        cascaded.append(dep['task_id'])
                    else:
                        skipped.append(dep)
            result['cascaded'] = cascaded
            result['skipped'] = skipped
            result['dependents'] = [d for d in self.dependents(task_id) if d['status'] == 'PENDING']
            return result

    # ---- 일회성 허용 요청(메인) ---------------------------------------------

    def permission_request(self, req_id):
        row = self.conn.execute('SELECT * FROM permission_requests WHERE req_id = ?', (req_id,)).fetchone()
        if row is None:
            raise ValidationError('NOT_FOUND', '권한 요청이 없다: %s' % req_id)
        return dict(row)

    def permit(self, req_id, *, scope, once, actor=MAIN):
        """범위와 횟수를 한정한 일회성 허용만 내린다(L2 규칙).

        경로 요청이 아니면 `scope`를 생략할 수 있다: 요청에 저장된 원문과 글자가 같은 호출 한 번만 허용한다.
        """
        self._need_role(actor, {'main'}, 'permit')
        if not once:
            raise ValidationError('ONCE_REQUIRED', '허용은 --once(1회성)로만 내릴 수 있다')
        items = [str(s).strip() for s in (scope or ()) if str(s).strip()]
        with self.txn():
            request = self.permission_request(req_id)
            if request['status'] != 'OPEN':
                raise TransitionError('REQUEST_CLOSED', '%s는 이미 %s다' % (req_id, request['status']))
            if not items:
                if request['action'] in PATH_ACTIONS:
                    raise ValidationError('SCOPE_REQUIRED', '경로 요청은 허용 범위(--scope)가 필요하다')
                items = [request['target']]
            if any(s != request['target'] and (len(s) > SCOPE_CHECK_MAX or '\n' in s) for s in items):
                raise ValidationError('BAD_SCOPE', '허용 범위는 한 줄 %d자 이하여야 한다(명령은 --scope를 빼면 요청 원문 그대로)' % SCOPE_CHECK_MAX)
            now = self.now()
            expires = db.add_seconds(now, self.params['PERMIT_TTL'])
            self.conn.execute("UPDATE permission_requests SET status = 'PERMITTED', decided_at = ?, decided_by = ? WHERE req_id = ?",
                              (now, actor.label, req_id))
            cursor = self.conn.execute(
                'INSERT INTO permit_tokens(req_id, task_id, action, scope, uses_left, expires_at, created_at) VALUES (?,?,?,?,?,?,?)',
                (req_id, request['task_id'], request['action'], _dumps(items), 1, expires, now))
            self._emit(actor, 'permit_granted', request['task_id'], {'req_id': req_id, 'scope': items, 'once': True, 'expires_at': expires})
            return {'req_id': req_id, 'token_id': cursor.lastrowid, 'task_id': request['task_id'], 'scope': items,
                    'uses_left': 1, 'expires_at': expires}

    def deny(self, req_id, *, reason, actor=MAIN, human=False):
        """요청을 거부한다. `human`이면 "판단할 수 없어 사람에게 넘긴다"이다(훅이 결정 문서를 쓰고 NEEDS_HUMAN으로 옮긴다)."""
        self._need_role(actor, {'main'}, 'deny')
        reason = self._text(reason, 'reason', self.params['DECISION_MAX'])
        if human:
            reason = HUMAN_PREFIX + reason
        with self.txn():
            request = self.permission_request(req_id)
            if request['status'] != 'OPEN':
                raise TransitionError('REQUEST_CLOSED', '%s는 이미 %s다' % (req_id, request['status']))
            self.conn.execute("UPDATE permission_requests SET status = 'DENIED', decided_at = ?, decided_by = ?, decision_reason = ? WHERE req_id = ?",
                              (self.now(), actor.label, reason, req_id))
            self._emit(actor, 'permit_denied', request['task_id'], {'req_id': req_id, 'reason': reason})
            return self.permission_request(req_id)

    # ---- 판단 이력 ----------------------------------------------------------

    def log_decision(self, text, *, task_id=None, actor=MAIN):
        """판단 1줄을 `decisions.log`에 덧붙인다(다음 메인 세션의 입력)."""
        self._need_role(actor, {'main', 'daemon'}, 'log')
        line = self._text(text, 'text', self.params['DECISION_MAX'])
        if task_id:
            self._get(task_id)
        with self.txn():
            stamp = self.now()
            entry = '%s\t%s\t%s\t%s\n' % (stamp, actor.label, task_id or '-', line)
            with open(str(self.flow / db.DECISIONS_LOG), 'a', encoding='utf-8', newline='\n') as stream:
                stream.write(entry)
            self._emit(actor, 'decision', task_id, {'text': line})
        return {'ts': stamp, 'actor': actor.label, 'task_id': task_id, 'text': line}

    def ack(self, event_id, *, actor=MAIN):
        """메인이 이벤트 처리를 데몬에 알린다(`main_ack`). 컨텍스트 한도로 일찍 끝난 메인의 처리 범위를 데몬이 아는 유일한 경로다."""
        self._need_role(actor, {'main', 'daemon'}, 'ack')
        if isinstance(event_id, bool) or not isinstance(event_id, int) or event_id < 1:
            raise ValidationError('BAD_EVENT', 'event_id는 1 이상의 정수여야 한다: %r' % (event_id,))
        with self.txn():
            if self.conn.execute('SELECT 1 FROM events WHERE event_id = ?', (event_id,)).fetchone() is None:
                raise ValidationError('EVENT_NOT_FOUND', '이벤트 %d가 없다' % event_id)
            self._emit(actor, 'main_ack', None, {'upto': event_id})
        return {'event_id': event_id}

    def recent_decisions(self, count=20):
        path = self.flow / db.DECISIONS_LOG
        if count <= 0 or not path.is_file():
            return []
        lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
        return lines[-count:]

    # ---- 조회 ---------------------------------------------------------------

    def show(self, task_id, events=10):
        task = self.task(task_id)
        info = self.derived().get(task_id)
        if info:
            task['derived'] = dict(info, labels=[REASON_LABEL[r] for r in info['reasons']])
        history = self.events(task_id)
        task['events'] = history[-events:] if events else []
        if task['spec_path'].startswith(FLOW_PREFIX):
            task['spec_file'] = str(self.spec_file(task['spec_path']))
        saved = self.flow / ARTIFACTS_DIR / task_id
        if saved.is_dir():
            task['artifacts_dir'] = str(saved)
        return task

    def snapshot(self, decisions=0, full=False):
        """메인 세션 입력용 요약: 상태별 개수 + 진행 중·실패·사람 대기 작업."""
        derived = self.derived()
        counts = {status: 0 for status in STATUSES}
        for row in self.conn.execute('SELECT status, COUNT(*) AS n FROM tasks GROUP BY status'):
            counts[row['status']] = row['n']
        by_reason = collections.Counter()
        for info in derived.values():
            for reason in info['reasons']:
                by_reason[reason] += 1

        def brief(task, *keys):
            item = {'task_id': task['task_id'], 'summary': task['summary'], 'error_code': task['error_code']}
            for key in keys:
                item[key] = task[key]
            return item

        tasks = self.tasks()
        result = {
            'counts': counts,
            'ready': sorted(t['task_id'] for t in tasks if derived.get(t['task_id'], {}).get('state') == 'READY'),
            'blocked': [{'task_id': t['task_id'], 'reasons': derived[t['task_id']]['reasons']}
                        for t in tasks if derived.get(t['task_id'], {}).get('state') == 'BLOCKED'],
            'blocked_reasons': dict(by_reason),
            'in_progress': [brief(t, 'worker_id', 'lease_expires_at', 'report_kind') for t in tasks if t['status'] == 'IN_PROGRESS'],
            'failed': [brief(t, 'status', 'attempt', 'detail_log') for t in tasks if t['status'] in ('FAILED_FATAL', 'FAILED_RETRYABLE')],
            'needs_human': [brief(t, 'decision_doc') for t in tasks if t['status'] == 'NEEDS_HUMAN'],
            'proposals_open': [{key: p[key] for key in ('proposal_id', 'from_task', 'reason', 'type', 'size_budget', 'priority',
                                                        'target_scope', 'acceptance', 'depends_on', 'spec_path', 'spec_file')}
                               for p in self.proposals('OPEN')],
            'permission_open': [{'req_id': r['req_id'], 'task_id': r['task_id'], 'action': r['action'], 'target': r['target']}
                                for r in self.conn.execute("SELECT * FROM permission_requests WHERE status = 'OPEN' ORDER BY req_id")],
            'decisions': self.recent_decisions(decisions),
        }
        if full:
            result['tasks'] = [brief(t, 'status', 'priority', 'depends_on') for t in tasks]
        return result
