"""큐 코어: 전이표, 검증, 파생 상태, 서브 보고, 제안, 판단 기록, events."""
import json
import sqlite3
import unittest

import qsupport
from qsupport import DAEMON, MAIN, sub_actor
from hflow import queue_ops
from hflow.queue_ops import RoleError, TransitionError, ValidationError

SUB = sub_actor('T-001')
STATUSES = ['PENDING', 'IN_PROGRESS', 'DONE', 'FAILED_RETRYABLE', 'FAILED_FATAL', 'NEEDS_HUMAN', 'CANCELLED']

# 설계서 4.4 표(12행, 13쌍)를 구현과 따로 한 번 더 적어 둔다. 구현 표가 바뀌면 이 테스트가 깨진다.
EXPECTED = {
    ('PENDING', 'IN_PROGRESS'): {'daemon'},
    ('PENDING', 'CANCELLED'): {'daemon', 'main'},
    ('IN_PROGRESS', 'PENDING'): {'daemon'},   # 설계 표에 더한 전이: 세션을 띄우지 못하고 기다릴 때
    ('IN_PROGRESS', 'DONE'): {'daemon'},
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
ACTORS = {'sub': SUB, 'main': MAIN, 'daemon': DAEMON}


class TransitionTableTest(qsupport.QueueCase):
    def prepare(self, status, to):
        """status 상태의 작업을 만들고, status -> to 전이의 조건을 만족하는 열 값을 돌려준다."""
        task = self.add()
        cols = {}
        if status == 'NEEDS_HUMAN':
            cols.update(decision_doc='d.md', human_decision='결정')
        if status == 'FAILED_RETRYABLE':
            cols.update(attempt=1, error_code='TOOL_ERROR')
        if status == 'IN_PROGRESS':
            cols.update(worker_id='w', attempt=1)
        if status == 'FAILED_FATAL':
            cols.update(error_code='SPEC_AMBIGUOUS')
        self.set_status(task['task_id'], status, **cols)
        fields = {}
        if to == 'NEEDS_HUMAN':
            fields['decision_doc'] = 'd.md'
        if (status, to) == ('FAILED_RETRYABLE', 'FAILED_FATAL'):
            fields['attempt'] = 3
        return task['task_id'], fields

    def test_table_is_exactly_the_design_table(self):
        self.assertEqual(queue_ops.TRANSITIONS, EXPECTED)
        self.assertEqual(len(EXPECTED), 14)

    def test_every_allowed_transition_works_for_its_actors_only(self):
        for (src, dst), roles in EXPECTED.items():
            for role, actor in ACTORS.items():
                tid, fields = self.prepare(src, dst)
                if role in roles:
                    result = self.q.move(tid, dst, actor, fields)
                    self.assertEqual(result['status'], dst, '%s->%s %s' % (src, dst, role))
                else:
                    with self.assertRaises(RoleError, msg='%s->%s %s' % (src, dst, role)):
                        self.q.move(tid, dst, actor, fields)
                    self.assertEqual(self.q.task(tid)['status'], src)

    def test_every_other_transition_is_rejected(self):
        for src in STATUSES:
            for dst in STATUSES:
                if (src, dst) in EXPECTED:
                    continue
                for role, actor in ACTORS.items():
                    tid, fields = self.prepare(src, dst)
                    with self.assertRaises(TransitionError, msg='%s->%s %s' % (src, dst, role)):
                        self.q.move(tid, dst, actor, fields)
                    self.assertEqual(self.q.task(tid)['status'], src)

    def test_representative_forbidden_cases_by_name(self):
        # 서브는 DONE을 직접 기록할 수 없다. DONE·CANCELLED는 최종 상태다.
        tid, _ = self.prepare('IN_PROGRESS', 'DONE')
        with self.assertRaises(RoleError):
            self.q.move(tid, 'DONE', SUB)
        for final in ('DONE', 'CANCELLED'):
            tid, _ = self.prepare(final, 'PENDING')
            with self.assertRaises(TransitionError):
                self.q.move(tid, 'PENDING', MAIN)
        tid, _ = self.prepare('PENDING', 'DONE')
        with self.assertRaises(TransitionError):
            self.q.move(tid, 'DONE', DAEMON)
        tid, _ = self.prepare('IN_PROGRESS', 'CANCELLED')
        with self.assertRaises(TransitionError):  # 진행 중인 작업은 취소 전이가 없다
            self.q.move(tid, 'CANCELLED', MAIN)

    def test_conditions_are_enforced_on_every_path(self):
        tid, _ = self.prepare('IN_PROGRESS', 'NEEDS_HUMAN')
        with self.assertRaises(ValidationError) as ctx:
            self.q.move(tid, 'NEEDS_HUMAN', SUB)
        self.assertEqual(ctx.exception.code, 'DECISION_DOC_REQUIRED')
        tid = self.add()['task_id']
        self.set_status(tid, 'NEEDS_HUMAN', decision_doc='d.md')
        with self.assertRaises(ValidationError) as ctx:
            self.q.move(tid, 'PENDING', MAIN)
        self.assertEqual(ctx.exception.code, 'HUMAN_DECISION_REQUIRED')
        tid = self.add()['task_id']  # 재시도 횟수를 다 썼으면 PENDING 복귀 불가
        self.set_status(tid, 'FAILED_RETRYABLE', attempt=3, error_code='TOOL_ERROR')
        with self.assertRaises(TransitionError) as ctx:
            self.q.move(tid, 'PENDING', DAEMON)
        self.assertEqual(ctx.exception.code, 'ATTEMPTS_EXHAUSTED')
        tid = self.add()['task_id']  # 백오프 중
        self.set_status(tid, 'FAILED_RETRYABLE', attempt=1, error_code='TOOL_ERROR', next_attempt_at='2999-01-01T00:00:00.000Z')
        with self.assertRaises(TransitionError) as ctx:
            self.q.move(tid, 'PENDING', DAEMON)
        self.assertEqual(ctx.exception.code, 'BACKOFF_ACTIVE')
        tid = self.add()['task_id']  # 재시도가 남았으면 치명으로 못 바꿈
        self.set_status(tid, 'FAILED_RETRYABLE', attempt=1, error_code='TOOL_ERROR')
        with self.assertRaises(TransitionError) as ctx:
            self.q.move(tid, 'FAILED_FATAL', DAEMON)
        self.assertEqual(ctx.exception.code, 'NOT_EXHAUSTED')

    def test_rejected_transition_leaves_no_event_and_no_change(self):
        tid, _ = self.prepare('PENDING', 'DONE')
        before = len(self.q.events())
        with self.assertRaises(TransitionError):
            self.q.move(tid, 'DONE', DAEMON)
        self.assertEqual(len(self.q.events()), before)


class ErrorCodeTest(qsupport.QueueCase):
    def test_ten_codes_and_classes(self):
        self.assertEqual(queue_ops.CODE_CLASS, {
            'TIMEOUT': 'RETRY', 'CONTEXT_HANDOFF': 'RETRY', 'CONTEXT_KILLED': 'RETRY', 'TOOL_ERROR': 'RETRY',
            'MERGE_CONFLICT': 'RETRY', 'ACCEPTANCE_FAILED': 'RETRY', 'SCOPE_VIOLATION': 'FATAL',
            'TASK_TOO_LARGE': 'FATAL', 'SPEC_AMBIGUOUS': 'FATAL', 'PERMISSION_DENIED': 'FATAL'})
        self.assertEqual(len(queue_ops.ERROR_CODES), 10)

    def test_sub_can_only_report_its_own_codes(self):
        self.running()
        for code in ('TIMEOUT', 'CONTEXT_KILLED', 'MERGE_CONFLICT', 'SCOPE_VIOLATION', 'TASK_TOO_LARGE', 'CONTEXT_HANDOFF'):
            with self.assertRaises(ValidationError, msg=code) as ctx:
                self.q.fail('T-001', code=code, retryable=False, summary='x', actor=SUB)
            self.assertEqual(ctx.exception.code, 'CODE_NOT_ALLOWED')

    def test_fatal_class_cannot_be_retryable(self):
        self.running()
        with self.assertRaises(ValidationError) as ctx:
            self.q.fail('T-001', code='SPEC_AMBIGUOUS', retryable=True, summary='모호', actor=SUB)
        self.assertEqual(ctx.exception.code, 'CODE_NOT_RETRYABLE')
        with self.assertRaises(ValidationError):
            self.q.fail('T-001', code='NOPE', retryable=False, summary='x', actor=SUB)


class ValidationTest(qsupport.QueueCase):
    def test_summary_limit_is_30_characters(self):
        self.running()
        ok = '가' * 30
        task = self.q.finish('T-001', summary=ok, actor=SUB)
        self.assertEqual(task['summary'], ok)
        self.set_status('T-001', 'IN_PROGRESS', report_kind=None)
        with self.assertRaises(ValidationError) as ctx:
            self.q.finish('T-001', summary='가' * 31, actor=SUB)
        self.assertEqual(ctx.exception.code, 'SUMMARY_TOO_LONG')
        with self.assertRaises(ValidationError):
            self.q.finish('T-001', summary='   ', actor=SUB)

    def test_schema_also_enforces_30_and_60(self):
        self.add()
        with self.assertRaises(sqlite3.IntegrityError):
            self.q.conn.execute("UPDATE tasks SET summary = ? WHERE task_id = 'T-001'", ('x' * 31,))

    def test_reason_limit_is_60_characters(self):
        self.running()
        self.write('specs/P.md')
        self.q.propose('T-001', spec='specs/P.md', scope=['src/a.py'], reason='가' * 60, actor=SUB)
        with self.assertRaises(ValidationError) as ctx:
            self.q.propose('T-001', spec='specs/P.md', scope=['src/a.py'], reason='가' * 61, actor=SUB)
        self.assertEqual(ctx.exception.code, 'REASON_TOO_LONG')

    def test_paths_must_be_inside_work_folder(self):
        outside = self.tmp / 'outside.md'
        outside.write_text('x', encoding='utf-8')
        for bad in ('../outside.md', str(outside), 'a/../../outside.md'):
            with self.assertRaises(ValidationError, msg=bad) as ctx:
                self.q.add_task(type='EDIT', spec=bad, scope=['src/**'], size='S')
            self.assertEqual(ctx.exception.code, 'PATH_OUTSIDE')
        inside = self.root / 'specs' / 'in.md'
        inside.parent.mkdir()
        inside.write_text('x', encoding='utf-8')
        task = self.q.add_task(type='EDIT', spec=str(inside), scope=['src/**'], size='S')
        self.assertEqual(task['spec_path'], 'specs/in.md')

    def test_symlink_escape_is_rejected(self):
        outside = self.tmp / 'secret'
        outside.mkdir()
        link = self.root / 'link'
        try:
            link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('심볼릭 링크를 만들 수 없는 환경')
        with self.assertRaises(ValidationError) as ctx:
            self.q.add_task(type='EDIT', spec='link/spec.md', scope=['src/**'], size='S')
        self.assertEqual(ctx.exception.code, 'PATH_OUTSIDE')

    def test_outputs_and_log_paths_are_checked(self):
        self.running()
        with self.assertRaises(ValidationError):
            self.q.finish('T-001', summary='끝', outputs=['../x'], actor=SUB)
        with self.assertRaises(ValidationError):
            self.q.finish('T-001', summary='끝', log='../log.md', actor=SUB)
        self.assertEqual(self.q.task('T-001')['report_kind'], None)

    def test_decision_doc_must_exist_and_not_be_empty(self):
        self.running()
        with self.assertRaises(ValidationError) as ctx:
            self.q.human('T-001', doc='decisions/T-001.md', summary='결정 필요', actor=SUB)
        self.assertEqual(ctx.exception.code, 'FILE_MISSING')
        self.write('decisions/T-001.md', '')
        with self.assertRaises(ValidationError) as ctx:
            self.q.human('T-001', doc='decisions/T-001.md', summary='결정 필요', actor=SUB)
        self.assertEqual(ctx.exception.code, 'DECISION_DOC_EMPTY')
        self.write('decisions/T-001.md', '# 배경\n')
        task = self.q.human('T-001', doc='decisions/T-001.md', summary='결정 필요', actor=SUB)
        self.assertEqual((task['status'], task['decision_doc'], task['report_kind']), ('NEEDS_HUMAN', 'decisions/T-001.md', 'HUMAN'))
        self.assertIsNone(task['worker_id'])

    def test_scope_validation(self):
        for bad in ([], ['/abs'], ['../x'], [''], 'src/**'):
            with self.assertRaises(ValidationError, msg=repr(bad)) as ctx:
                self.q.add_task(type='EDIT', spec='specs/T.md', scope=bad, size='S')
            self.assertEqual(ctx.exception.code, 'BAD_SCOPE')

    def test_type_size_and_numbers(self):
        for kwargs in ({'type': 'OTHER'}, {'size': 'XL'}, {'priority': 'x'}, {'max_attempts': 0}):
            with self.assertRaises(ValidationError, msg=str(kwargs)):
                self.add(**kwargs)

    def test_ids_are_sequential(self):
        self.assertEqual([self.add()['task_id'] for _ in range(3)], ['T-001', 'T-002', 'T-003'])


class DependencyTest(qsupport.QueueCase):
    def test_missing_and_cancelled_dependency_rejected(self):
        with self.assertRaises(ValidationError) as ctx:
            self.add(deps=['T-099'])
        self.assertEqual(ctx.exception.code, 'NOT_FOUND')
        with self.assertRaises(ValidationError):
            self.add(deps=['bad'])
        task = self.add()
        self.q.cancel(task['task_id'], actor=MAIN)
        with self.assertRaises(ValidationError) as ctx:
            self.add(deps=[task['task_id']])
        self.assertEqual(ctx.exception.code, 'DEP_CANCELLED')

    def test_cycle_is_rejected_on_requeue(self):
        a = self.add()['task_id']
        b = self.add(deps=[a])['task_id']
        c = self.add(deps=[b])['task_id']
        self.set_status(a, 'FAILED_FATAL', error_code='SPEC_AMBIGUOUS')
        with self.assertRaises(ValidationError) as ctx:
            self.q.requeue(a, deps=[c], actor=MAIN)   # a -> c -> b -> a
        self.assertEqual(ctx.exception.code, 'DEP_CYCLE')
        with self.assertRaises(ValidationError) as ctx:
            self.q.requeue(a, deps=[a], actor=MAIN)   # 자기 자신
        self.assertEqual(ctx.exception.code, 'DEP_CYCLE')
        self.assertEqual(self.q.task(a)['status'], 'FAILED_FATAL')  # 거부되면 아무것도 안 바뀐다
        self.assertEqual(self.q.task(a)['depends_on'], [])

    def test_comma_separated_deps(self):
        a, b = self.add()['task_id'], self.add()['task_id']
        c = self.add(deps=['%s,%s' % (a, b)])
        self.assertEqual(c['depends_on'], [a, b])


class DerivedStateTest(qsupport.QueueCase):
    def reasons(self, tid):
        return self.q.derived()[tid]

    def test_ready_when_nothing_blocks(self):
        tid = self.add()['task_id']
        self.assertEqual(self.reasons(tid), {'state': 'READY', 'reasons': []})

    def test_waiting_for_dependency_then_ready_after_done(self):
        a = self.add('a/**')['task_id']
        b = self.add('b/**', deps=[a])['task_id']
        self.assertEqual(self.reasons(b), {'state': 'BLOCKED', 'reasons': ['DEP_WAIT']})
        self.set_status(a, 'DONE')
        self.assertEqual(self.reasons(b)['state'], 'READY')

    def test_failed_dependency_is_reported_as_dep_failed(self):
        a = self.add('a/**')['task_id']
        b = self.add('b/**', deps=[a])['task_id']
        c = self.add('c/**', deps=[b])['task_id']   # 간접 선행 실패
        for status in ('FAILED_FATAL', 'NEEDS_HUMAN', 'CANCELLED'):
            self.set_status(a, status)
            self.assertEqual(self.reasons(b)['reasons'], ['DEP_FAILED'], status)
            self.assertEqual(self.reasons(c)['reasons'], ['DEP_FAILED'], status)
        self.set_status(a, 'FAILED_RETRYABLE')  # 재시도 중이면 아직 기다리는 것
        self.assertEqual(self.reasons(b)['reasons'], ['DEP_WAIT'])

    def test_scope_conflict_with_running_task(self):
        self.running('src/**')
        other = self.add('src/auth/**')['task_id']
        free = self.add('docs/**')['task_id']
        self.assertEqual(self.reasons(other), {'state': 'BLOCKED', 'reasons': ['SCOPE_CONFLICT']})
        self.assertEqual(self.reasons(free)['state'], 'READY')

    def test_backoff_blocks_until_time_passes(self):
        tid = self.add()['task_id']
        until = self.q.backoff_until(1)
        self.set_status(tid, 'PENDING', next_attempt_at=until)
        self.assertEqual(self.reasons(tid), {'state': 'BLOCKED', 'reasons': ['BACKOFF']})
        self.clock.advance(61)
        self.assertEqual(self.reasons(tid)['state'], 'READY')

    def test_multiple_reasons_and_labels(self):
        a = self.add('a/**')['task_id']
        self.running('src/**', worker='w9')
        b = self.add('src/x/**', deps=[a])['task_id']
        self.assertEqual(self.reasons(b)['reasons'], ['DEP_WAIT', 'SCOPE_CONFLICT'])
        shown = self.q.show(b)
        self.assertEqual(shown['derived']['labels'], ['선행 대기', '범위 충돌'])

    def test_ready_order_is_priority_then_created(self):
        low = self.add('a/**', priority=200)['task_id']
        first = self.add('b/**', priority=50)['task_id']
        second = self.add('c/**', priority=50)['task_id']
        self.assertEqual([t['task_id'] for t in self.q.ready_tasks()], [first, second, low])

    def test_status_is_never_stored_as_blocked(self):
        a = self.add()['task_id']
        self.add(deps=[a])
        self.assertEqual({r[0] for r in self.q.conn.execute('SELECT DISTINCT status FROM tasks')}, {'PENDING'})


class SubReportTest(qsupport.QueueCase):
    def test_finish_only_records_report(self):
        self.running()
        self.write('src/a.py')
        task = self.q.finish('T-001', summary='수정 완료', outputs=['src/a.py'], log='logs/T-001.md', actor=SUB)
        self.assertEqual((task['status'], task['report_kind'], task['outputs'], task['detail_log']),
                         ('IN_PROGRESS', 'FINISH', ['src/a.py'], 'logs/T-001.md'))
        self.assertEqual(task['worker_id'], 'w1')
        self.assertEqual(self.types('T-001')[-1], 'report')

    def test_second_report_is_rejected(self):
        self.running()
        self.q.finish('T-001', summary='끝', actor=SUB)
        with self.assertRaises(TransitionError) as ctx:
            self.q.finish('T-001', summary='또', actor=SUB)
        self.assertEqual(ctx.exception.code, 'ALREADY_REPORTED')
        with self.assertRaises(TransitionError):
            self.q.fail('T-001', code='TOOL_ERROR', retryable=True, summary='x', actor=SUB)

    def test_report_needs_in_progress(self):
        task = self.add()
        with self.assertRaises(TransitionError):
            self.q.finish(task['task_id'], summary='끝', actor=SUB)

    def test_main_cannot_report_for_a_sub(self):
        self.running()
        with self.assertRaises(RoleError):
            self.q.finish('T-001', summary='끝', actor=MAIN)
        with self.assertRaises(RoleError):
            self.q.fail('T-001', code='TOOL_ERROR', retryable=True, summary='x', actor=MAIN)
        with self.assertRaises(RoleError):
            self.q.handoff('T-001', note='n.md', actor=MAIN)

    def test_stale_worker_is_rejected(self):
        self.running(worker='w1')
        with self.assertRaises(RoleError) as ctx:
            self.q.finish('T-001', summary='끝', actor=SUB, worker='w2')
        self.assertEqual(ctx.exception.code, 'WORKER_MISMATCH')

    def test_fail_retryable_schedules_backoff_and_clears_lease(self):
        self.running()
        task = self.q.fail('T-001', code='TOOL_ERROR', retryable=True, summary='설치 실패', log='logs/T-001.md', actor=SUB)
        self.assertEqual((task['status'], task['error_code'], task['report_kind']), ('FAILED_RETRYABLE', 'TOOL_ERROR', 'FAIL'))
        self.assertIsNone(task['worker_id'])
        self.assertIsNone(task['lease_expires_at'])
        self.assertEqual(task['next_attempt_at'], self.q.backoff_until(1))

    def test_fail_without_retryable_is_fatal(self):
        self.running()
        task = self.q.fail('T-001', code='TOOL_ERROR', retryable=False, summary='포기', actor=SUB)
        self.assertEqual(task['status'], 'FAILED_FATAL')
        self.assertIsNone(task['next_attempt_at'])

    def test_repeated_acceptance_failure_becomes_fatal(self):
        self.running()
        first = self.q.fail('T-001', code='ACCEPTANCE_FAILED', retryable=True, summary='테스트 실패', actor=SUB)
        self.assertEqual(first['status'], 'FAILED_RETRYABLE')
        self.set_status('T-001', 'IN_PROGRESS', worker_id='w1', report_kind=None)
        second = self.q.fail('T-001', code='ACCEPTANCE_FAILED', retryable=True, summary='테스트 실패', actor=SUB)
        self.assertEqual(second['status'], 'FAILED_FATAL')

    def test_other_code_in_between_resets_streak(self):
        self.running()
        self.q.fail('T-001', code='ACCEPTANCE_FAILED', retryable=True, summary='a', actor=SUB)
        self.set_status('T-001', 'IN_PROGRESS', worker_id='w1', report_kind=None)
        self.q.fail('T-001', code='TOOL_ERROR', retryable=True, summary='b', actor=SUB)
        self.set_status('T-001', 'IN_PROGRESS', worker_id='w1', report_kind=None)
        again = self.q.fail('T-001', code='ACCEPTANCE_FAILED', retryable=True, summary='c', actor=SUB)
        self.assertEqual(again['status'], 'FAILED_RETRYABLE')

    def test_handoff_counts_but_keeps_attempt(self):
        self.running()
        self.write('handoff/T-001.md')
        with self.assertRaises(ValidationError):
            self.q.handoff('T-001', note='handoff/none.md', actor=SUB)
        task = self.q.handoff('T-001', note='handoff/T-001.md', actor=SUB)
        self.assertEqual((task['status'], task['error_code'], task['handoff_count'], task['attempt'], task['handoff_note']),
                         ('FAILED_RETRYABLE', 'CONTEXT_HANDOFF', 1, 1, 'handoff/T-001.md'))
        self.assertIsNone(task['next_attempt_at'])

    def test_sub_cannot_use_main_transitions(self):
        task = self.add()
        self.set_status(task['task_id'], 'FAILED_FATAL', error_code='SPEC_AMBIGUOUS')
        self.write('decisions/d.md')
        with self.assertRaises(RoleError):
            self.q.human(task['task_id'], doc='decisions/d.md', summary='넘김', actor=SUB)
        with self.assertRaises(RoleError):
            self.q.requeue(task['task_id'], actor=SUB)
        with self.assertRaises(RoleError):
            self.q.cancel(task['task_id'], actor=SUB)


class MainDecisionTest(qsupport.QueueCase):
    def test_requeue_fatal_resets_attempts_and_edits_spec(self):
        tid = self.add()['task_id']
        self.set_status(tid, 'FAILED_FATAL', error_code='SPEC_AMBIGUOUS', attempt=3, handoff_count=2, worker_id=None)
        self.write('specs/v2.md')
        task = self.q.requeue(tid, spec='specs/v2.md', scope=['src/new/**'], size='L', actor=MAIN)
        self.assertEqual((task['status'], task['attempt'], task['handoff_count'], task['spec_path'], task['target_scope'], task['size_budget']),
                         ('PENDING', 0, 0, 'specs/v2.md', ['src/new/**'], 'L'))
        self.assertEqual(self.types(tid)[-2:], ['transition', 'requeue'])

    def test_requeue_needs_human_requires_a_decision(self):
        tid = self.add()['task_id']
        self.set_status(tid, 'NEEDS_HUMAN', decision_doc='d.md', attempt=1)
        with self.assertRaises(ValidationError) as ctx:
            self.q.requeue(tid, actor=MAIN)
        self.assertEqual(ctx.exception.code, 'HUMAN_DECISION_REQUIRED')
        task = self.q.requeue(tid, decision='A안으로 진행', actor=MAIN)
        self.assertEqual((task['status'], task['human_decision'], task['attempt'], task['decision_doc']),
                         ('PENDING', 'A안으로 진행', 0, 'd.md'))   # 사람이 답한 작업은 시도 횟수를 새로 센다(hf-f5 D4)

    def test_requeue_only_fatal_or_needs_human(self):
        tid = self.add()['task_id']
        for status in ('PENDING', 'IN_PROGRESS', 'DONE', 'FAILED_RETRYABLE', 'CANCELLED'):
            self.set_status(tid, status)
            with self.assertRaises(TransitionError, msg=status):
                self.q.requeue(tid, actor=MAIN)

    def test_main_can_hand_a_fatal_task_to_human(self):
        tid = self.add()['task_id']
        self.set_status(tid, 'FAILED_FATAL', error_code='TASK_TOO_LARGE')
        self.write('decisions/T.md')
        task = self.q.human(tid, doc='decisions/T.md', summary='재분할할지 결정', actor=MAIN)
        self.assertEqual(task['status'], 'NEEDS_HUMAN')

    def test_cancel_pending_fatal_needs_human_but_not_running(self):
        for status in ('PENDING', 'FAILED_FATAL', 'NEEDS_HUMAN'):
            tid = self.add()['task_id']
            self.set_status(tid, status, decision_doc='d.md')
            self.assertEqual(self.q.cancel(tid, reason='불필요', actor=MAIN)['status'], 'CANCELLED')
        running = self.running(worker='w5')
        with self.assertRaises(TransitionError):
            self.q.cancel(running['task_id'], actor=MAIN)

    def test_cancel_reports_pending_dependents(self):
        a = self.add()['task_id']
        b = self.add(deps=[a])['task_id']
        result = self.q.cancel(a, actor=MAIN)
        self.assertEqual(result['dependents'], [{'task_id': b, 'status': 'PENDING'}])
        self.assertEqual(self.q.task(b)['status'], 'PENDING')  # 연쇄 취소는 데몬이 한다

    def test_decision_log_line(self):
        self.add()
        entry = self.q.log_decision('T-001은 범위를 줄여 재등록', task_id='T-001', actor=MAIN)
        lines = self.q.recent_decisions(5)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].endswith('\tT-001\tT-001은 범위를 줄여 재등록'))
        self.assertEqual(entry['text'], 'T-001은 범위를 줄여 재등록')
        self.q.log_decision('두 번째\n줄', actor=MAIN)   # 개행은 공백으로 접어 한 줄을 유지한다
        self.assertEqual(len(self.q.recent_decisions(5)), 2)
        self.assertEqual(len(self.q.recent_decisions(1)), 1)
        with self.assertRaises(ValidationError):
            self.q.log_decision('', actor=MAIN)
        with self.assertRaises(ValidationError):
            self.q.log_decision('x' * 201, actor=MAIN)
        with self.assertRaises(RoleError):
            self.q.log_decision('x', actor=SUB)


class ProposalTest(qsupport.QueueCase):
    def propose(self, **kwargs):
        self.write('specs/P.md')
        args = dict(spec='specs/P.md', scope=['src/session.py'], reason='세션 만료 처리 누락', actor=SUB)
        args.update(kwargs)
        return self.q.propose('T-001', **args)

    def test_propose_accept_creates_child_task(self):
        self.running()
        item = self.propose(type='EDIT', size='S')
        self.assertEqual((item['proposal_id'], item['status']), ('P-001', 'OPEN'))
        task = self.q.accept('P-001', actor=MAIN)
        self.assertEqual((task['parent_id'], task['status'], task['target_scope'], task['size_budget']),
                         ('T-001', 'PENDING', ['src/session.py'], 'S'))
        self.assertEqual(self.q.proposal('P-001')['status'], 'ACCEPTED')
        self.assertEqual(self.q.proposal('P-001')['accepted_task'], task['task_id'])

    def test_accept_with_edits(self):
        self.running()
        self.propose()
        self.write('specs/P2.md')
        task = self.q.accept('P-001', edit_spec='specs/P2.md', scope=['src/other.py'], size='L', actor=MAIN)
        self.assertEqual((task['spec_path'], task['target_scope'], task['size_budget']), ('specs/P2.md', ['src/other.py'], 'L'))

    def test_reject_and_closed_proposals(self):
        self.running()
        self.propose()
        item = self.q.reject('P-001', reason='범위 밖', actor=MAIN)
        self.assertEqual((item['status'], item['decision_reason']), ('REJECTED', '범위 밖'))
        for call in (lambda: self.q.accept('P-001', actor=MAIN), lambda: self.q.reject('P-001', reason='x', actor=MAIN)):
            with self.assertRaises(TransitionError):
                call()

    def test_only_running_task_can_propose(self):
        task = self.add()
        with self.assertRaises(TransitionError):
            self.q.propose(task['task_id'], spec='specs/T.md', scope=['a'], reason='r', actor=sub_actor('T-001'))

    def test_proposal_dependencies_resolve_on_accept(self):
        self.running()
        self.propose()
        self.propose(deps=['P-001'])
        with self.assertRaises(ValidationError) as ctx:
            self.q.accept('P-002', actor=MAIN)
        self.assertEqual(ctx.exception.code, 'DEP_NOT_ACCEPTED')
        first = self.q.accept('P-001', actor=MAIN)
        second = self.q.accept('P-002', actor=MAIN)
        self.assertEqual(second['depends_on'], [first['task_id']])
        with self.assertRaises(ValidationError):
            self.propose(deps=['T-099'])

    def test_batch_threshold_emits_event(self):
        self.running()
        for _ in range(4):
            self.propose()
        self.assertNotIn('PROPOSALS_PENDING', self.types())
        self.propose()
        self.assertEqual(self.types().count('PROPOSALS_PENDING'), 1)
        self.assertTrue(self.q.proposals_pending())

    def test_main_only_commands_reject_sub_actor(self):
        self.running()
        self.propose()
        for call in (lambda: self.q.accept('P-001', actor=SUB), lambda: self.q.reject('P-001', reason='x', actor=SUB),
                     lambda: self.q.add_task(type='EDIT', spec='specs/T.md', scope=['a'], size='S', actor=SUB)):
            with self.assertRaises(RoleError):
                call()


class PermitTest(qsupport.QueueCase):
    def test_permit_is_once_and_scoped(self):
        task = self.running()
        req = self.q.request_permission(task['task_id'], action='write', target='docs/a.md', reason='문서 수정')
        self.assertEqual(req, 'REQ-001')
        with self.assertRaises(ValidationError):
            self.q.permit(req, scope=['docs/**'], once=False, actor=MAIN)
        with self.assertRaises(ValidationError):
            self.q.permit(req, scope=[], once=True, actor=MAIN)
        with self.assertRaises(RoleError):
            self.q.permit(req, scope=['docs/**'], once=True, actor=SUB)
        grant = self.q.permit(req, scope=['docs/**'], once=True, actor=MAIN)
        self.assertEqual((grant['uses_left'], grant['scope']), (1, ['docs/**']))
        with self.assertRaises(TransitionError):
            self.q.permit(req, scope=['docs/**'], once=True, actor=MAIN)

    def test_deny(self):
        task = self.running()
        req = self.q.request_permission(task['task_id'], action='install', target='left-pad')
        item = self.q.deny(req, reason='허용 목록 밖', actor=MAIN)
        self.assertEqual((item['status'], item['decision_reason']), ('DENIED', '허용 목록 밖'))
        with self.assertRaises(TransitionError):
            self.q.deny(req, reason='x', actor=MAIN)
        with self.assertRaises(ValidationError):
            self.q.deny('REQ-099', reason='x', actor=MAIN)


class EventsTest(qsupport.QueueCase):
    def test_events_are_recorded_automatically(self):
        task = self.running()
        self.q.finish(task['task_id'], summary='끝', actor=SUB)
        events = self.q.events(task['task_id'])
        self.assertEqual([e['type'] for e in events], ['task_added', 'transition', 'report'])
        self.assertEqual(events[1]['actor'], 'daemon')
        self.assertEqual(events[1]['payload']['to'], 'IN_PROGRESS')
        self.assertEqual(events[2]['actor'], 'sub-T-001')

    def test_events_are_append_only(self):
        self.add()
        with self.assertRaises(sqlite3.DatabaseError):
            self.q.conn.execute("UPDATE events SET type = 'x'")
        with self.assertRaises(sqlite3.DatabaseError):
            self.q.conn.execute('DELETE FROM events')

    def test_failed_operation_rolls_back_everything(self):
        a = self.add()['task_id']
        count = len(self.q.events())
        with self.assertRaises(ValidationError):
            self.q.add_task(type='EDIT', spec='specs/T.md', scope=['src/**'], size='S', deps=[a, 'T-099'])
        self.assertEqual(len(self.q.events()), count)
        self.assertEqual(self.q.add_task(type='EDIT', spec='specs/T.md', scope=['src/**'], size='S')['task_id'], 'T-002')

    def test_fatal_and_needs_human_emit_dependency_failed(self):
        a = self.running()['task_id']
        b = self.add('b/**', deps=[a])['task_id']
        c = self.add('c/**', deps=[b])['task_id']
        self.q.fail(a, code='SPEC_AMBIGUOUS', retryable=False, summary='모호', actor=sub_actor(a))
        event = [e for e in self.q.events(a) if e['type'] == 'DEPENDENCY_FAILED'][0]
        self.assertEqual(event['payload']['dependents'], [{'task_id': b, 'status': 'PENDING'}, {'task_id': c, 'status': 'PENDING'}])


class SnapshotTest(qsupport.QueueCase):
    def test_snapshot_contents(self):
        a = self.running('a/**', worker='w1')['task_id']
        b = self.add('b/**', deps=[a])['task_id']
        c = self.add('c/**')['task_id']
        d = self.add('d/**')['task_id']
        self.set_status(d, 'FAILED_FATAL', error_code='SPEC_AMBIGUOUS', summary='명세 모호')
        e = self.add('e/**')['task_id']
        self.set_status(e, 'NEEDS_HUMAN', decision_doc='decisions/e.md', summary='방식 결정')
        snap = self.q.snapshot(decisions=3, full=True)
        self.assertEqual(snap['counts']['PENDING'], 2)
        self.assertEqual(snap['counts']['IN_PROGRESS'], 1)
        self.assertEqual(snap['ready'], [c])
        self.assertEqual(snap['blocked'], [{'task_id': b, 'reasons': ['DEP_WAIT']}])
        self.assertEqual([t['task_id'] for t in snap['in_progress']], [a])
        self.assertEqual(snap['failed'][0]['error_code'], 'SPEC_AMBIGUOUS')
        self.assertEqual(snap['needs_human'][0]['decision_doc'], 'decisions/e.md')
        self.assertEqual(len(snap['tasks']), 5)
        json.dumps(snap, ensure_ascii=False)


if __name__ == '__main__':
    unittest.main()
