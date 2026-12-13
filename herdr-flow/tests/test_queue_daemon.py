"""DaemonQueue: 리스, 회수, DONE 판정, 백오프·재시도, 인계·TASK_TOO_LARGE, 취소 연쇄, 권한 토큰."""
import contextlib
import io
import unittest

import qsupport
from qsupport import DAEMON, MAIN, sub_actor
from hflow import queue_cli
from hflow.queue_daemon import DaemonQueue, LeaseError
from hflow.queue_ops import Queue, RoleError, TransitionError, ValidationError


class LeaseTest(qsupport.QueueCase):
    def test_acquire_sets_lease_and_attempt(self):
        tid = self.add()['task_id']
        task = self.q.acquire_lease(tid, 'w1')
        self.assertEqual((task['status'], task['worker_id'], task['attempt']), ('IN_PROGRESS', 'w1', 1))
        self.assertEqual(task['lease_expires_at'], qsupport.db.add_seconds(self.q.now(), 900))

    def test_second_acquire_fails(self):
        tid = self.add()['task_id']
        self.q.acquire_lease(tid, 'w1')
        with self.assertRaises(LeaseError) as ctx:
            self.q.acquire_lease(tid, 'w2')
        self.assertEqual(ctx.exception.code, 'NOT_PENDING')
        self.assertEqual(self.q.task(tid)['worker_id'], 'w1')

    def test_blocked_task_cannot_be_leased(self):
        a = self.add('a/**')['task_id']
        b = self.add('b/**', deps=[a])['task_id']
        with self.assertRaises(LeaseError) as ctx:
            self.q.acquire_lease(b, 'w1')
        self.assertEqual(ctx.exception.code, 'NOT_READY')
        self.assertEqual(self.q.task(b)['status'], 'PENDING')

    def test_overlapping_scope_cannot_run_together(self):
        a = self.add('src/**')['task_id']
        b = self.add('src/x/**')['task_id']
        self.q.acquire_lease(a, 'w1')
        with self.assertRaises(LeaseError):
            self.q.acquire_lease(b, 'w2')

    def test_claim_next_takes_highest_priority_ready(self):
        low = self.add('a/**', priority=200)['task_id']
        high = self.add('b/**', priority=10)['task_id']
        self.assertEqual(self.q.claim_next('w1')['task_id'], high)
        self.assertEqual(self.q.claim_next('w2')['task_id'], low)
        self.assertIsNone(self.q.claim_next('w3'))

    def test_extend_lease_moves_expiry_forward(self):
        tid = self.running()['task_id']
        before = self.q.task(tid)['lease_expires_at']
        self.clock.advance(300)
        after = self.q.extend_lease(tid, 'w1')
        self.assertGreater(after, before)
        self.assertEqual(self.q.task(tid)['lease_expires_at'], after)
        with self.assertRaises(LeaseError):
            self.q.extend_lease(tid, 'someone-else')

    def test_reclaim_expired_marks_timeout_with_backoff(self):
        tid = self.running()['task_id']
        self.clock.advance(899)
        self.assertEqual(self.q.reclaim_expired(), [])
        self.clock.advance(2)
        self.assertEqual(self.q.reclaim_expired(), [tid])
        task = self.q.task(tid)
        self.assertEqual((task['status'], task['error_code'], task['worker_id'], task['lease_expires_at']),
                         ('FAILED_RETRYABLE', 'TIMEOUT', None, None))
        self.assertEqual(task['next_attempt_at'], qsupport.db.add_seconds(self.q.now(), 60))

    def test_activity_keeps_lease_alive(self):
        tid = self.running()['task_id']
        for _ in range(5):
            self.clock.advance(600)
            self.q.extend_lease(tid, 'w1')
            self.assertEqual(self.q.reclaim_expired(), [])


class DoneAndRetryTest(qsupport.QueueCase):
    def test_mark_done_reports_unblocked_dependents(self):
        a = self.running('a/**')['task_id']
        b = self.add('b/**', deps=[a])['task_id']
        c = self.add('c/**', deps=[a, b])['task_id']
        self.q.finish(a, summary='끝', outputs=['a/x.py'], actor=sub_actor(a))
        result = self.q.mark_done(a, outputs=['a/x.py'])
        self.assertEqual((result['status'], result['error_code'], result['worker_id']), ('DONE', None, None))
        self.assertEqual(result['unblocked'], [b])
        self.assertEqual(result['outputs'], ['a/x.py'])
        self.assertNotIn(c, result['unblocked'])

    def test_mark_done_requires_in_progress(self):
        tid = self.add()['task_id']
        with self.assertRaises(TransitionError):
            self.q.mark_done(tid)

    def test_daemon_can_fail_after_sub_reported_finish(self):
        tid = self.running()['task_id']
        self.q.finish(tid, summary='끝', actor=sub_actor(tid))
        task = self.q.fail_task(tid, 'ACCEPTANCE_FAILED', summary='pytest 실패')
        self.assertEqual((task['status'], task['error_code']), ('FAILED_RETRYABLE', 'ACCEPTANCE_FAILED'))

    def test_scope_violation_first_retry_then_fatal(self):
        tid = self.running()['task_id']
        first = self.q.fail_task(tid, 'SCOPE_VIOLATION', summary='범위 밖 수정')
        self.assertEqual(first['status'], 'FAILED_RETRYABLE')
        self.set_status(tid, 'IN_PROGRESS', worker_id='w1')
        second = self.q.fail_task(tid, 'SCOPE_VIOLATION', summary='범위 밖 수정')
        self.assertEqual(second['status'], 'FAILED_FATAL')

    def test_fatal_class_codes_are_fatal(self):
        for code in ('SPEC_AMBIGUOUS', 'PERMISSION_DENIED', 'TASK_TOO_LARGE'):
            tid = self.add('d%s/**' % code)['task_id']
            self.q.acquire_lease(tid, 'w')
            self.assertEqual(self.q.fail_task(tid, code)['status'], 'FAILED_FATAL', code)

    def test_retry_codes_are_retryable(self):
        for code in ('TIMEOUT', 'CONTEXT_KILLED', 'TOOL_ERROR', 'MERGE_CONFLICT'):
            tid = self.add('d%s/**' % code)['task_id']
            self.q.acquire_lease(tid, 'w')
            self.assertEqual(self.q.fail_task(tid, code)['status'], 'FAILED_RETRYABLE', code)
        with self.assertRaises(ValidationError):
            self.q.fail_task('T-001', 'NOPE')

    def test_backoff_1_5_15_minutes_then_pending(self):
        tid = self.add()['task_id']
        for attempt, wait in ((1, 60), (2, 300)):
            self.q.acquire_lease(tid, 'w')
            self.assertEqual(self.q.task(tid)['attempt'], attempt)
            self.q.fail_task(tid, 'TOOL_ERROR')
            self.assertEqual(self.q.task(tid)['next_attempt_at'], qsupport.db.add_seconds(self.q.now(), wait))
            self.assertEqual(self.q.settle_retryable(), {'pending': [], 'fatal': []})
            self.clock.advance(wait - 1)
            self.assertEqual(self.q.settle_retryable(), {'pending': [], 'fatal': []})
            self.clock.advance(1)
            self.assertEqual(self.q.settle_retryable(), {'pending': [tid], 'fatal': []})
            self.assertEqual(self.q.task(tid)['status'], 'PENDING')
        self.q.acquire_lease(tid, 'w')
        self.q.fail_task(tid, 'TOOL_ERROR')     # 3번째 시도
        self.assertEqual(self.q.task(tid)['next_attempt_at'], qsupport.db.add_seconds(self.q.now(), 900))

    def test_attempts_exhausted_becomes_fatal(self):
        tid = self.add()['task_id']
        for _ in range(3):
            self.q.acquire_lease(tid, 'w')
            self.q.fail_task(tid, 'TOOL_ERROR')
            self.clock.advance(1000)
            result = self.q.settle_retryable()
        self.assertEqual(result, {'pending': [], 'fatal': [tid]})
        self.assertEqual(self.q.task(tid)['status'], 'FAILED_FATAL')
        self.assertEqual(self.q.task(tid)['error_code'], 'TOOL_ERROR')

    def test_max_attempts_per_task(self):
        tid = self.add(max_attempts=1)['task_id']
        self.q.acquire_lease(tid, 'w')
        self.q.fail_task(tid, 'TOOL_ERROR')
        self.assertEqual(self.q.settle_retryable()['fatal'], [tid])

    def test_pending_returns_with_error_note_for_next_attempt(self):
        tid = self.add()['task_id']
        self.q.acquire_lease(tid, 'w')
        self.q.fail_task(tid, 'TOOL_ERROR', summary='설치 실패', log='logs/T-001.md')
        self.clock.advance(61)
        self.q.settle_retryable()
        task = self.q.task(tid)
        self.assertEqual((task['status'], task['error_code'], task['detail_log'], task['summary']),
                         ('PENDING', 'TOOL_ERROR', 'logs/T-001.md', '설치 실패'))

    def test_handoff_resumes_same_attempt_without_backoff(self):
        tid = self.add()['task_id']
        self.q.acquire_lease(tid, 'w1')
        self.write('handoff/T-001.md')
        self.q.handoff(tid, note='handoff/T-001.md', actor=sub_actor(tid))
        self.assertEqual(self.q.settle_retryable(), {'pending': [tid], 'fatal': []})
        task = self.q.acquire_lease(tid, 'w2')
        self.assertEqual((task['attempt'], task['handoff_count'], task['worker_id']), (1, 1, 'w2'))
        self.assertIsNone(task['report_kind'])

    def test_third_handoff_is_task_too_large(self):
        tid = self.add()['task_id']
        self.write('handoff/T-001.md')
        for count in (1, 2):
            self.q.acquire_lease(tid, 'w')
            self.q.handoff(tid, note='handoff/T-001.md', actor=sub_actor(tid))
            self.assertEqual(self.q.settle_retryable()['pending'], [tid], count)
        self.q.acquire_lease(tid, 'w')
        self.q.handoff(tid, note='handoff/T-001.md', actor=sub_actor(tid))
        self.assertEqual(self.q.settle_retryable(), {'pending': [], 'fatal': [tid]})
        task = self.q.task(tid)
        self.assertEqual((task['status'], task['error_code'], task['handoff_count'], task['attempt']),
                         ('FAILED_FATAL', 'TASK_TOO_LARGE', 3, 1))

    def test_max_handoffs_is_configurable(self):
        self.q.params['MAX_HANDOFFS'] = 0
        tid = self.add()['task_id']
        self.write('handoff/T-001.md')
        self.q.acquire_lease(tid, 'w')
        self.q.handoff(tid, note='handoff/T-001.md', actor=sub_actor(tid))
        self.assertEqual(self.q.settle_retryable()['fatal'], [tid])

    def test_requeue_resets_failure_streak(self):
        tid = self.add()['task_id']
        self.q.acquire_lease(tid, 'w')
        self.q.fail_task(tid, 'ACCEPTANCE_FAILED')
        self.set_status(tid, 'FAILED_FATAL')
        self.q.requeue(tid, actor=MAIN)
        self.q.acquire_lease(tid, 'w')
        self.assertEqual(self.q.fail_task(tid, 'ACCEPTANCE_FAILED')['status'], 'FAILED_RETRYABLE')


class PropagationTest(qsupport.QueueCase):
    def test_failed_dependents_lists_transitive_unfinished(self):
        a = self.add('a/**')['task_id']
        b = self.add('b/**', deps=[a])['task_id']
        c = self.add('c/**', deps=[b])['task_id']
        d = self.add('d/**', deps=[a])['task_id']
        self.set_status(d, 'DONE')
        self.assertEqual(self.q.failed_dependents(a), [{'task_id': b, 'status': 'PENDING'}, {'task_id': c, 'status': 'PENDING'}])

    def test_cancel_cascade_cancels_pending_dependents_with_events(self):
        a = self.add('a/**')['task_id']
        b = self.add('b/**', deps=[a])['task_id']
        c = self.add('c/**', deps=[b])['task_id']
        free = self.add('f/**')['task_id']
        with self.assertRaises(TransitionError):
            self.q.cancel_cascade(a)
        self.q.cancel(a, actor=MAIN)
        self.assertEqual(self.q.cancel_cascade(a), [b, c])
        self.assertEqual([self.q.task(t)['status'] for t in (a, b, c, free)], ['CANCELLED', 'CANCELLED', 'CANCELLED', 'PENDING'])
        for tid in (b, c):
            moves = [e for e in self.q.events(tid) if e['type'] == 'transition' and e['payload']['to'] == 'CANCELLED']
            self.assertEqual(len(moves), 1)
            self.assertEqual(moves[0]['payload']['cascade_from'], a)

    def test_cascade_cancelled_sweeps_everything(self):
        a = self.add('a/**')['task_id']
        b = self.add('b/**', deps=[a])['task_id']
        self.q.cancel(a, actor=MAIN)
        self.assertEqual(self.q.cascade_cancelled(), [b])
        self.assertEqual(self.q.cascade_cancelled(), [])


class SignalTest(qsupport.QueueCase):
    def test_is_drained(self):
        self.assertFalse(self.q.is_drained())           # 작업이 없으면 비워진 게 아니다
        a = self.add('a/**')['task_id']
        self.assertFalse(self.q.is_drained())           # READY가 있다
        self.q.acquire_lease(a, 'w')
        self.assertFalse(self.q.is_drained())           # 진행 중
        self.q.fail_task(a, 'TOOL_ERROR')
        self.assertFalse(self.q.is_drained())           # 재시도 대기
        self.clock.advance(61)
        self.q.settle_retryable()
        self.assertFalse(self.q.is_drained())           # 다시 READY
        self.q.acquire_lease(a, 'w')
        self.q.mark_done(a)
        self.assertTrue(self.q.is_drained())
        b = self.add('b/**', deps=[a])['task_id']
        self.assertFalse(self.q.is_drained())
        self.set_status(a, 'FAILED_FATAL')
        self.set_status(b, 'PENDING')
        self.assertTrue(self.q.is_drained())            # 막힌 채 남은 작업만 있으면 비워진 것으로 본다

    def test_receive_human_decision(self):
        tid = self.add()['task_id']
        self.set_status(tid, 'NEEDS_HUMAN', decision_doc='d.md')
        self.q.receive_human_decision(tid, 'B안')
        self.assertEqual(self.q.task(tid)['human_decision'], 'B안')
        self.assertIn('HUMAN_DECISION_RECEIVED', self.types(tid))
        self.assertEqual(self.q.requeue(tid, actor=MAIN)['status'], 'PENDING')
        with self.assertRaises(TransitionError):
            self.q.receive_human_decision(tid, 'C안')


class PermissionTokenTest(qsupport.QueueCase):
    def request(self, action='write', target='docs/a.md'):
        tid = self.running()['task_id'] if not self.q.tasks() else 'T-001'
        return tid, self.q.request_permission(tid, action=action, target=target)

    def test_request_emits_escalation_event(self):
        tid, req = self.request()
        self.assertIn('PERMISSION_ESCALATED', self.types(tid))
        self.assertEqual(self.q.snapshot()['permission_open'][0]['req_id'], req)

    def test_token_is_consumed_once_and_only_in_scope(self):
        tid, req = self.request()
        self.q.permit(req, scope=['docs/**'], once=True, actor=MAIN)
        self.assertIsNone(self.q.consume_permit(tid, action='write', target='src/a.py'))
        self.assertIsNone(self.q.consume_permit(tid, action='delete', target='docs/a.md'))
        self.assertIsNotNone(self.q.consume_permit(tid, action='write', target='docs/a.md'))
        self.assertIsNone(self.q.consume_permit(tid, action='write', target='docs/a.md'))   # 1회뿐

    def test_token_expires(self):
        tid, req = self.request()
        self.q.permit(req, scope=['docs/**'], once=True, actor=MAIN)
        self.clock.advance(901)
        self.assertIsNone(self.q.consume_permit(tid, action='write', target='docs/a.md'))

    def test_token_belongs_to_one_task(self):
        tid, req = self.request()
        other = self.add('o/**', spec='specs/O.md')['task_id']
        self.q.permit(req, scope=['docs/**'], once=True, actor=MAIN)
        self.assertIsNone(self.q.consume_permit(other, action='write', target='docs/a.md'))

    def test_command_scope_is_exact_match(self):
        tid, req = self.request(action='install', target='pip install requests')
        self.q.permit(req, scope=['pip install requests'], once=True, actor=MAIN)
        self.assertIsNone(self.q.consume_permit(tid, action='install', target='pip install requests-evil'))
        self.assertIsNotNone(self.q.consume_permit(tid, action='install', target='pip install requests'))


class CliSurfaceTest(unittest.TestCase):
    """데몬 전용 동작은 CLI로 나갈 수 없다."""
    DAEMON_ONLY = ('acquire_lease', 'claim_next', 'extend_lease', 'reclaim_expired', 'mark_done', 'fail_task', 'settle_retryable',
                   'failed_dependents', 'cancel_cascade', 'cascade_cancelled', 'is_drained', 'request_permission', 'consume_permit',
                   'receive_human_decision', 'proposals_pending')

    def test_base_queue_has_no_daemon_methods(self):
        for name in self.DAEMON_ONLY:
            self.assertTrue(hasattr(DaemonQueue, name), name)
            self.assertFalse(hasattr(Queue, name), name)

    def test_cli_has_no_daemon_commands(self):
        parser = queue_cli.build_parser()
        names = set(next(a for a in parser._actions if getattr(a, 'choices', None)).choices)
        # `lease`·`reclaim`은 데몬 없이 손으로 돌리는 메인을 위한 메인 전용 예외다(역할 강제는 test_queue_cli·test_queue_recovery).
        self.assertEqual(names, {'init', 'path', 'show', 'add', 'lease', 'reclaim', 'accept', 'reject', 'requeue', 'cancel', 'permit', 'deny',
                                 'snapshot', 'log', 'ack', 'finish', 'fail', 'handoff', 'human', 'propose'})
        for name in ('done', 'settle', 'cascade', 'claim', 'extend'):
            self.assertNotIn(name, names)

    def test_cli_fail_has_no_daemon_codes(self):
        parser = queue_cli.build_parser()
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(['fail', 'T-001', '--code', 'TIMEOUT', '--summary', 'x'])


if __name__ == '__main__':
    unittest.main()
