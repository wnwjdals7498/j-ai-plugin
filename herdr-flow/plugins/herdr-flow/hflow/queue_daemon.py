"""데몬 전용 큐 동작. CLI(`hflow queue`)에는 없고 5단계 제어 데몬(과 3·4단계 코드)이 라이브러리로 부른다.

리스 획득·연장·만료 회수, DONE 판정, 실패 분류, 백오프 후 PENDING 복귀, MAX_ATTEMPTS·MAX_HANDOFFS 처리,
선행 실패 후속 목록, 취소 연쇄, L1 훅의 권한 요청과 일회성 허용 소비.
모든 메서드가 쓰기 트랜잭션(BEGIN IMMEDIATE) 안에서 상태를 다시 확인하므로 여러 프로세스가 동시에 불러도 안전하다.
"""
from __future__ import annotations

import json

from . import db, scope as scope_mod
from .queue_ops import DAEMON, ERROR_CODES, PATH_ACTIONS, Queue, TransitionError, ValidationError


def _path_key(path):
    text = path.replace('\\', '/')
    return text.casefold() if len(text) > 1 and text[1] == ':' else text


def _path_permitted(target, items):
    key = _path_key(target)
    if key.startswith('/') or (len(key) > 1 and key[1] == ':'):
        return any(_path_key(item) == key for item in items)
    return scope_mod.in_scope(target, items)


class LeaseError(TransitionError):
    """리스를 잡지 못했다(이미 다른 작업자가 잡았거나 실행 가능 상태가 아님)."""


class DaemonQueue(Queue):
    # ---- 리스 ---------------------------------------------------------------

    def acquire_lease(self, task_id, worker_id):
        """PENDING -> IN_PROGRESS. 실행 가능 상태일 때만 성공한다. 실패하면 LeaseError."""
        if not worker_id:
            raise ValidationError('WORKER_REQUIRED', 'worker_id가 필요하다')
        with self.txn():
            task = self._get(task_id)
            if task['status'] != 'PENDING':
                raise LeaseError('NOT_PENDING', '%s는 PENDING이 아니다(%s)' % (task_id, task['status']))
            info = self.derived().get(task_id)
            if info is None or info['state'] != 'READY':
                raise LeaseError('NOT_READY', '%s는 실행 가능 상태가 아니다: %s' % (task_id, ','.join(info['reasons']) if info else '?'))
            return self._lease(task, worker_id)

    def _lease(self, task, worker_id):
        stamp = self.now()
        # CONTEXT_HANDOFF 뒤 재개는 같은 시도의 연장이라 attempt를 올리지 않는다.
        resume = task['error_code'] == 'CONTEXT_HANDOFF' and task['handoff_count'] > 0
        fields = {'worker_id': worker_id, 'lease_expires_at': db.add_seconds(stamp, self.params['LEASE_TTL']),
                  'attempt': task['attempt'] if resume else task['attempt'] + 1, 'next_attempt_at': None,
                  'report_kind': None, 'report_at': None}
        result = self.move(task['task_id'], 'IN_PROGRESS', DAEMON, fields,
                           {'worker': worker_id, 'attempt': fields['attempt'], 'lease_expires_at': fields['lease_expires_at'],
                            'resume': resume})
        return result

    def release_lease(self, before, worker_id, *, reason):
        """`acquire_lease` 직후 세션을 띄우지 못하고 기다려야 할 때 되돌린다. `before`는 잡기 전의 작업이다."""
        with self.txn():
            task = self._get(before['task_id'])
            if task['status'] != 'IN_PROGRESS' or task['worker_id'] != worker_id:
                raise LeaseError('LEASE_LOST', '%s의 리스를 잃었다' % task['task_id'])
            fields = {'attempt': before['attempt'], 'error_code': before['error_code']}
            return self.move(task['task_id'], 'PENDING', DAEMON, fields, {'released': reason})

    def claim_next(self, worker_id):
        """실행 가능한 작업 중 우선순위가 가장 높은 것의 리스를 잡는다. 없으면 None."""
        with self.txn():
            ready = self.ready_tasks(limit=1)
            return self._lease(ready[0], worker_id) if ready else None

    def extend_lease(self, task_id, worker_id):
        """출력 활동이 있을 때마다 데몬이 부른다. 새 만료 시각을 돌려준다(events에는 남기지 않는다)."""
        with self.txn():
            task = self._get(task_id)
            if task['status'] != 'IN_PROGRESS' or task['worker_id'] != worker_id:
                raise LeaseError('LEASE_LOST', '%s의 리스를 잃었다(%s, %s)' % (task_id, task['status'], task['worker_id']))
            expires = db.add_seconds(self.now(), self.params['LEASE_TTL'])
            self.conn.execute('UPDATE tasks SET lease_expires_at = ? WHERE task_id = ?', (expires, task_id))
            return expires

    def reclaim_expired(self):
        """리스가 만료된 IN_PROGRESS를 FAILED_RETRYABLE(TIMEOUT)로 회수한다. 회수한 task_id 목록.

        종료 보고(`report_kind`)를 이미 낸 작업은 병합 관문을 기다리는 중이라 회수하지 않는다.
        """
        stamp = self.now()
        reclaimed = []
        with self.txn():
            rows = self.conn.execute(
                "SELECT task_id FROM tasks WHERE status = 'IN_PROGRESS' AND lease_expires_at IS NOT NULL "
                "AND report_kind IS NULL AND lease_expires_at <= ? ORDER BY task_id", (stamp,)).fetchall()
            for row in rows:
                self.fail_task(row['task_id'], 'TIMEOUT', summary='리스 만료로 회수', extra={'lease_expired': True})
                reclaimed.append(row['task_id'])
        return reclaimed

    # ---- 종료 판정 ----------------------------------------------------------

    def mark_done(self, task_id, *, outputs=None):
        """병합 관문을 통과한 작업을 DONE으로. 차단이 풀려 실행 가능해진 후속 작업을 'unblocked'로 알린다."""
        with self.txn():
            fields = {'error_code': None, 'next_attempt_at': None}
            if outputs is not None:
                fields['outputs'] = json.dumps(list(outputs), ensure_ascii=False, separators=(',', ':'))
            result = self.move(task_id, 'DONE', DAEMON, fields)
            states = self.derived()
            result['unblocked'] = sorted(t for t, info in states.items()
                                         if info['state'] == 'READY' and task_id in self._task_deps(t))
            return result

    def _task_deps(self, task_id):
        return [r[0] for r in self.conn.execute('SELECT depends_on FROM task_deps WHERE task_id = ?', (task_id,))]

    def fail_task(self, task_id, code, *, summary=None, log=None, retryable=None, extra=None, log_stored=None):
        """데몬이 기록하는 실패(IN_PROGRESS -> FAILED_*). retryable이 None이면 4.6 분류와 반복 규칙으로 정한다.

        `log`는 작업 폴더 안 경로(검사한다). `log_stored`는 이미 저장 형식인 값(`@flow/...` 등)을 그대로 쓴다.
        """
        if code not in ERROR_CODES:
            raise ValidationError('BAD_CODE', '알 수 없는 error_code: %s' % code)
        summary = summary or code
        return self._fail(task_id, code=code, retryable=retryable, summary=summary[:self.params['SUMMARY_MAX']], log=log,
                          actor=DAEMON, extra=extra, log_stored=log_stored)

    def note_event(self, task_id, type, payload=None):
        """상태를 바꾸지 않는 데몬 이벤트(병합 관문의 보류·보정 기록 등)를 남긴다."""
        with self.txn():
            if task_id:
                self._get(task_id)
            self._emit(DAEMON, type, task_id, payload)

    def settle_retryable(self):
        """FAILED_RETRYABLE를 정리한다: 횟수 초과·인계 초과는 FAILED_FATAL, 백오프가 끝난 것은 PENDING.

        돌려주는 값: {'pending': [...], 'fatal': [...]}.
        """
        stamp = self.now()
        pending, fatal = [], []
        with self.txn():
            rows = self.conn.execute("SELECT * FROM tasks WHERE status = 'FAILED_RETRYABLE' ORDER BY updated_at, task_id").fetchall()
            for row in rows:
                task = dict(row)
                outcome = self._settle(task, stamp)
                if outcome:
                    (pending if outcome == 'PENDING' else fatal).append(task['task_id'])
        return {'pending': pending, 'fatal': fatal}

    def _settle(self, task, stamp):
        """FAILED_RETRYABLE 하나를 정리한다. 옮긴 상태(PENDING|FAILED_FATAL), 백오프가 남았으면 None."""
        handoff = task['error_code'] == 'CONTEXT_HANDOFF'
        if handoff and task['handoff_count'] > self.params['MAX_HANDOFFS']:
            self.move(task['task_id'], 'FAILED_FATAL', DAEMON,
                      {'error_code': 'TASK_TOO_LARGE', 'summary': '인계 한도 초과: 재분할 필요'}, {'handoffs': task['handoff_count']})
            return 'FAILED_FATAL'
        if not handoff and task['attempt'] >= task['max_attempts']:
            self.move(task['task_id'], 'FAILED_FATAL', DAEMON, None, {'retries_exhausted': True})
            return 'FAILED_FATAL'
        if not task['next_attempt_at'] or task['next_attempt_at'] <= stamp:
            self.move(task['task_id'], 'PENDING', DAEMON, None, {'retry': True})
            return 'PENDING'
        return None

    def reclaim(self, task_id, *, force=False):
        """데몬 없이 손으로 돌릴 때 멈춘 작업을 되돌린다(`hflow queue reclaim`, 메인 전용).

        보고 없이 끝난 서브의 IN_PROGRESS는 리스가 만료됐거나 `force`면 TIMEOUT 실패로 기록한다. FAILED_RETRYABLE은
        백오프가 끝났으면 PENDING(횟수를 다 썼으면 FAILED_FATAL)으로 옮긴다.
        """
        with self.txn():
            task = self._get(task_id)
            if task['status'] == 'IN_PROGRESS':
                if task['report_kind']:
                    raise TransitionError('ALREADY_REPORTED', '%s는 종료 보고(%s)가 있다. `hflow gate`로 처리한다' % (
                        task_id, task['report_kind']))
                if not force and task['lease_expires_at'] and task['lease_expires_at'] > self.now():
                    raise TransitionError('LEASE_ACTIVE', '%s의 리스가 %s까지 살아 있다. 서브가 끝난 것을 확인했으면 --force' % (
                        task_id, task['lease_expires_at']))
                self.fail_task(task_id, 'TIMEOUT', summary='메인이 회수', extra={'reclaimed': True, 'forced': bool(force)})
            elif task['status'] != 'FAILED_RETRYABLE':
                raise TransitionError('NOT_RECLAIMABLE', '%s: %s 상태는 reclaim 대상이 아니다' % (task_id, task['status']))
            task = self._get(task_id)
            if task['status'] == 'FAILED_RETRYABLE':
                self._settle(dict(task), self.now())
            return self._parsed(self._get(task_id))

    # ---- 실패 전파·취소 연쇄 --------------------------------------------------

    def failed_dependents(self, task_id):
        """FAILED_FATAL·NEEDS_HUMAN 작업에 직간접으로 의존하는 미완료 작업 목록(DEPENDENCY_FAILED 이벤트 내용)."""
        return self.dependents(task_id)

    def cancel_cascade(self, task_id, reason=None):
        """CANCELLED된 작업의 후속(PENDING)을 모두 취소한다. 취소한 task_id 목록. 각 취소를 events에 남긴다."""
        cancelled = []
        with self.txn():
            if self._get(task_id)['status'] != 'CANCELLED':
                raise TransitionError('NOT_CANCELLED', '%s는 CANCELLED가 아니다' % task_id)
            for dep in self.dependents(task_id):
                if dep['status'] == 'PENDING':
                    self.move(dep['task_id'], 'CANCELLED', DAEMON, None, {'cascade_from': task_id, 'reason': reason or '선행 작업 취소'})
                    cancelled.append(dep['task_id'])
        return cancelled

    def cascade_cancelled(self):
        """CANCELLED 작업 전체에 대해 연쇄 취소를 적용한다(데몬 루프용). 취소한 task_id 목록."""
        done = []
        with self.txn():
            for row in self.conn.execute("SELECT task_id FROM tasks WHERE status = 'CANCELLED' ORDER BY task_id").fetchall():
                done.extend(self.cancel_cascade(row['task_id']))
        return done

    # ---- 신호 보조 ----------------------------------------------------------

    def is_drained(self):
        """QUEUE_DRAINED 조건: 실행 가능·진행 중·재시도 대기·백오프 대기 작업이 없고 작업이 하나 이상 있다."""
        with self.txn():
            if not self.conn.execute('SELECT 1 FROM tasks LIMIT 1').fetchone():
                return False
            if self.conn.execute("SELECT 1 FROM tasks WHERE status IN ('IN_PROGRESS','FAILED_RETRYABLE') LIMIT 1").fetchone():
                return False
            return not any(info['state'] == 'READY' or 'BACKOFF' in info['reasons'] for info in self.derived().values())

    def proposals_pending(self):
        """열린 제안 수가 PROPOSAL_BATCH 이상인가."""
        return len(self.proposals('OPEN')) >= self.params['PROPOSAL_BATCH']

    def receive_human_decision(self, task_id, decision):
        """사용자 결정을 NEEDS_HUMAN 작업에 기록하고 HUMAN_DECISION_RECEIVED 이벤트를 남긴다(상태는 그대로)."""
        text = self._text(decision, 'decision', 500)
        with self.txn():
            task = self._get(task_id)
            if task['status'] != 'NEEDS_HUMAN':
                raise TransitionError('NOT_NEEDS_HUMAN', '%s는 NEEDS_HUMAN이 아니다(%s)' % (task_id, task['status']))
            self.conn.execute('UPDATE tasks SET human_decision = ?, updated_at = ? WHERE task_id = ?', (text, self.now(), task_id))
            self._emit(DAEMON, 'HUMAN_DECISION_RECEIVED', task_id, {'decision': text})

    # ---- 세션 기록(sessions)·열린 허용 요청 -----------------------------------------

    def session_start(self, session_id, role, task_id=None):
        """세션 시작을 sessions에 기록한다(role은 main|sub). session_started 이벤트를 남긴다."""
        if role not in ('main', 'sub'):
            raise ValidationError('BAD_ROLE', 'role은 main|sub 중 하나여야 한다: %s' % role)
        with self.txn():
            self.conn.execute('INSERT INTO sessions(session_id, role, task_id, started_at) VALUES (?,?,?,?)',
                              (session_id, role, task_id, self.now()))

    def session_usage(self, session_id, *, peak_ctx_pct=None, input_tokens=None, output_tokens=None):
        """컨텍스트 측정(6단계)이 최고 사용률·토큰 수를 갱신한다. 최고 사용률은 낮아지지 않는다."""
        with self.txn():
            self.conn.execute(
                'UPDATE sessions SET peak_ctx_pct = CASE WHEN ? IS NULL THEN peak_ctx_pct WHEN peak_ctx_pct IS NULL OR ? > peak_ctx_pct THEN ? ELSE peak_ctx_pct END, '
                'input_tokens = COALESCE(?, input_tokens), output_tokens = COALESCE(?, output_tokens) WHERE session_id = ?',
                (peak_ctx_pct, peak_ctx_pct, peak_ctx_pct, input_tokens, output_tokens, session_id))

    def session_end(self, session_id, end_reason):
        with self.txn():
            self.conn.execute('UPDATE sessions SET ended_at = ?, end_reason = ? WHERE session_id = ? AND ended_at IS NULL',
                              (self.now(), str(end_reason)[:60], session_id))

    def sessions(self, task_id=None, open_only=False):
        sql, args = 'SELECT * FROM sessions WHERE 1 = 1', []
        if task_id:
            sql += ' AND task_id = ?'
            args.append(task_id)
        if open_only:
            sql += ' AND ended_at IS NULL'
        return [dict(r) for r in self.conn.execute(sql + ' ORDER BY started_at, session_id', args)]

    def open_permissions(self):
        """아직 결정되지 않은 허용 요청(L2 대기 중)."""
        return [dict(r) for r in self.conn.execute("SELECT * FROM permission_requests WHERE status = 'OPEN' ORDER BY req_id")]

    # ---- L1 훅: 권한 요청과 일회성 허용 --------------------------------------

    def request_permission(self, task_id, *, action, target, reason=None):
        """L1이 판정하지 못한 호출을 L2(메인)로 올린다. REQ id를 돌려주고 PERMISSION_ESCALATED 이벤트를 남긴다."""
        with self.txn():
            self._get(task_id)
            req_id = db.next_id(self.conn, 'REQ')
            self.conn.execute(
                "INSERT INTO permission_requests(req_id, task_id, action, target, reason, status, created_at) VALUES (?,?,?,?,?,'OPEN',?)",
                (req_id, task_id, str(action), str(target), reason, self.now()))
            self._emit(DAEMON, 'PERMISSION_ESCALATED', task_id, {'req_id': req_id, 'action': str(action), 'target': str(target)})
            return req_id

    def expire_request(self, req_id, reason='MAIN_PERMISSION_WAIT 초과'):
        """기다리다 시간이 지난 요청을 거부로 닫는다(나중에 메인이 허용해도 토큰이 생기지 않게). 이미 결정됐으면 None."""
        with self.txn():
            request = self.permission_request(req_id)
            if request['status'] != 'OPEN':
                return None
            self.conn.execute("UPDATE permission_requests SET status = 'DENIED', decided_at = ?, decided_by = ?, decision_reason = ? "
                              "WHERE req_id = ? AND status = 'OPEN'", (self.now(), DAEMON.label, reason, req_id))
            self._emit(DAEMON, 'permit_expired', request['task_id'], {'req_id': req_id, 'reason': reason})
            return self.permission_request(req_id)

    def consume_permit(self, task_id, *, action, target):
        """허용 토큰이 있으면 1회 소비하고 token_id를 돌려준다. 없으면 None(= 허용 아님).

        문자열이 같으면 맞다. 경로 작업(read/write/edit/delete)은 그 밖에 상대 경로면 범위 glob에, 작업 폴더 밖의 절대 경로면
        구분자(Windows 경로는 대소문자도)를 맞춘 같은 경로여야 한다. 절대 경로 허용은 glob으로 넓어지지 않는다.
        """
        stamp = self.now()
        with self.txn():
            rows = self.conn.execute(
                'SELECT * FROM permit_tokens WHERE task_id = ? AND action = ? AND uses_left > 0 AND expires_at > ? ORDER BY token_id',
                (task_id, str(action), stamp)).fetchall()
            for row in rows:
                items = json.loads(row['scope'])
                hit = str(target) in items or (action in PATH_ACTIONS and _path_permitted(str(target), items))
                if hit:
                    self.conn.execute('UPDATE permit_tokens SET uses_left = uses_left - 1, used_at = ? WHERE token_id = ? AND uses_left > 0',
                                      (stamp, row['token_id']))
                    self._emit(DAEMON, 'permit_used', task_id, {'token_id': row['token_id'], 'req_id': row['req_id'], 'target': str(target)})
                    return row['token_id']
        return None
