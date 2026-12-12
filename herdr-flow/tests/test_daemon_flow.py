"""제어 데몬 수명주기 2: 사람 결정(비동기)·제안 승인·L2 허용·실패 전파·최종 보고·메인 호출 묶음·배정 점검."""
import json

import dsupport
from dsupport import EXIT, HANG, IDLE, OUT, good_sub
from hflow import dispatch, merge_gate
import support  # noqa: F401

DECISION = ('# 결정 문서\n\n## 배경\n어느 저장소 형식을 쓸지\n\n## 결정할 질문\nA와 B 중 무엇인가\n\n'
            '## 선택지\n- A: 빠름\n- B: 단순\n\n## 추천안과 이유\nB, 단순해서\n\n## 막히는 작업\n후속 작업\n')


def human_sub(question_doc=DECISION):
    def script(ctx):
        yield OUT
        doc = ctx.write_local('decisions/%s.md' % ctx.task_id, question_doc)
        ctx.cli('human', ctx.task_id, '--doc', doc, '--summary', '저장소 형식 결정 필요')
        yield OUT
    return script


def fail_sub(code='SPEC_AMBIGUOUS'):
    def script(ctx):
        yield OUT
        ctx.cli('fail', ctx.task_id, '--code', code, '--summary', '명세 모호')
        yield OUT
    return script


def logger_main(text='판단함', report='보고', commands=()):
    def script(ctx):
        yield OUT
        for args in commands:
            ctx.cli(*[a(ctx) if callable(a) else a for a in args])
        ctx.cli('log', text)
        ctx.report(report)
        yield OUT
    return script


class HumanDecisionTest(dsupport.DaemonCase):
    def test_needs_human_does_not_stop_other_tasks_and_resumes_after_decision(self):
        a = self.commit_spec_task(scope='a/**')
        b = self.commit_spec_task(scope='b/**')
        c = self.commit_spec_task(scope='c/**', deps=[a])
        self.backend.subs[a] = [human_sub(), good_sub('a/x.txt', '1\n')]
        self.backend.subs[b] = [good_sub('b/x.txt', '1\n')]
        self.backend.subs[c] = [good_sub('c/x.txt', '1\n')]
        self.backend.mains = [logger_main('사람 대기 보고'), logger_main('결정 반영', commands=[('requeue', a)])]
        self.until(lambda: self.status(a) == 'NEEDS_HUMAN', what='NEEDS_HUMAN')
        self.until(lambda: self.status(b) == 'DONE', what='무관한 작업 계속')
        self.assertEqual(self.status(c), 'PENDING', '선행이 사람 결정을 기다리므로 후속은 멈춘다')
        # 결정 문서는 worktree가 정리돼도 남도록 보존된다
        saved = self.d.flow / 'artifacts' / a / 'files' / '.hflow' / 'decisions' / (a + '.md')
        self.assertTrue(saved.is_file())
        # 이벤트 묶음 시간(EVENT_COALESCE)이 지나야 메인이 불린다
        self.until(lambda: self.backend.main_specs(), advance=30, what='메인 호출')
        first = self.backend.main_specs()[0]
        self.assertIn('NEEDS_HUMAN', first.prompt)
        self.assertIn('DEPENDENCY_FAILED', first.prompt)
        self.assertIn(json.dumps(str(saved))[1:-1], first.prompt)
        self.until(lambda: not self.d.runs, advance=30)
        self.assertTrue(list((self.d.flow / 'reports').glob('*.md')))
        # 사용자가 결정을 입력한다 -> HUMAN_DECISION_RECEIVED -> 메인이 requeue
        self.d.q.receive_human_decision(a, 'B로 간다')
        self.until(lambda: len(self.backend.main_specs()) >= 2, advance=30, what='결정 반영 메인')
        self.assertIn('HUMAN_DECISION_RECEIVED', self.backend.main_specs()[1].prompt)
        self.until(lambda: self.status(a) == 'DONE', advance=30, what='재개한 작업 완료')
        resumed = self.backend.sub_specs(a)[1]
        self.assertIn('B로 간다', resumed.prompt)
        self.assertIn('사람의 결정', resumed.prompt)
        self.assertIn(str(saved), resumed.prompt)
        self.until(lambda: self.status(c) == 'DONE', advance=30, what='후속 작업')

    def test_events_are_coalesced_into_one_main_session(self):
        a = self.commit_spec_task(scope='a/**')
        b = self.commit_spec_task(scope='b/**')
        self.backend.subs[a] = [human_sub()]
        self.backend.subs[b] = [human_sub()]
        self.backend.mains = [logger_main()]
        self.until(lambda: self.status(a) == 'NEEDS_HUMAN' and self.status(b) == 'NEEDS_HUMAN', what='둘 다 사람 대기')
        self.assertFalse(self.backend.main_specs(), '묶음 시간이 지나기 전에는 메인을 부르지 않는다')
        self.until(lambda: self.backend.main_specs(), advance=30, what='메인 호출')
        self.until(lambda: not self.d.runs, advance=30)
        self.tick(count=10, advance=30)
        needs_human = [s for kind, s in self.main_signals() if 'NEEDS_HUMAN' in s]
        self.assertEqual(len(needs_human), 1, '두 건은 한 세션으로 묶인다')
        prompt = self.backend.main_specs()[0].prompt
        self.assertIn(a, prompt)
        self.assertIn(b, prompt)

    def test_main_prompt_carries_snapshot_and_decision_history(self):
        a = self.commit_spec_task(scope='a/**')
        self.backend.subs[a] = [human_sub()]
        self.d.q.log_decision('앞선 메인의 판단 한 줄')
        self.backend.mains = [logger_main()]
        self.until(lambda: self.backend.main_specs(), advance=30)
        spec = self.backend.main_specs()[0]
        self.assertIn('앞선 메인의 판단 한 줄', spec.prompt)
        self.assertIn('"counts"', spec.prompt)
        self.assertIn('기억이 없다', spec.prompt)
        self.assertEqual(spec.env['HFLOW_ROLE'], 'daemon-main')
        self.assertNotIn('HERDR_CREW_ROLE', spec.env)
        self.assertNotIn('HFLOW_TASK', spec.env)

    def test_main_own_transition_does_not_call_main_again(self):
        a = self.commit_spec_task(scope='a/**')
        b = self.commit_spec_task(scope='b/**', deps=[a])
        self.backend.subs[a] = [fail_sub()]
        self.backend.mains = [logger_main('사람에게 넘김', commands=[
            ('human', a, '--doc', lambda ctx: ctx.write_local('decisions/%s.md' % a, DECISION), '--summary', '사람 판단 필요')])]
        self.until(lambda: self.status(a) == 'FAILED_FATAL', what='치명 실패')
        self.until(lambda: self.backend.main_specs(), advance=30)
        self.until(lambda: self.status(a) == 'NEEDS_HUMAN', advance=30, what='메인이 사람에게 넘김')
        self.tick(count=10, advance=30)
        later = [s for kind, s in self.main_signals()[1:]]
        self.assertTrue(all(s == ['QUEUE_DRAINED'] for s in later), '메인 자신이 낸 전이·부수 이벤트로 메인을 또 부르면 안 된다: %s' % later)


class ProposalTest(dsupport.DaemonCase):
    def test_plan_proposals_are_approved_by_main_and_executed(self):
        plan = self.commit_spec_task(scope='outputs/p/**', type='PLAN')

        def planner(ctx):
            yield OUT
            spec = ctx.write_local('spec/proposals/impl.md', '구현 명세\n')
            ctx.cli('propose', '--from', ctx.task_id, '--spec', spec, '--scope', 'src/impl/**',
                    '--reason', '구현이 필요하다', '--type', 'EDIT', '--size', 'S')
            ctx.cli('finish', ctx.task_id, '--summary', '계획 제안')
            yield OUT
        self.backend.subs[plan] = [planner]
        self.backend.mains = [logger_main('제안 승인', commands=[('accept', 'P-001')])]
        self.until(lambda: self.status(plan) == 'DONE', what='PLAN 완료')
        self.assertEqual(len(self.d.q.proposals('OPEN')), 1)
        self.until(lambda: self.backend.main_specs(), advance=30, what='제안 승인 메인')
        self.assertIn('PROPOSALS_PENDING', self.backend.main_specs()[0].prompt)
        self.until(lambda: len(self.d.q.tasks()) == 2, advance=30, what='승인된 작업 등록')
        new = [t for t in self.d.q.tasks() if t['task_id'] != plan][0]
        self.backend.subs[new['task_id']] = [good_sub('src/impl/a.py', 'x\n')]
        self.until(lambda: self.status(new['task_id']) == 'DONE', advance=30, what='승인된 작업 실행')


class PermissionTest(dsupport.DaemonCase):
    env_extra = {'HFLOW_IDLE_TIMEOUT': '60', 'HFLOW_LEASE_TTL': '600'}

    def test_l2_request_calls_main_without_waiting_and_sub_survives_the_wait(self):
        tid = self.commit_spec_task()
        outcome = {}

        def asks(ctx):
            yield OUT
            req = self.d.q.request_permission(tid, action='command', target='pytest -q', reason='시험')
            outcome['req'] = req
            for _ in range(40):
                if self.d.q.consume_permit(tid, action='command', target='pytest -q'):
                    outcome['allowed'] = True
                    break
                yield IDLE           # 훅이 동기로 기다리는 동안 출력이 없다
            ctx.commit('src/new.py', 'x\n')
            ctx.cli('finish', ctx.task_id, '--summary', '완료', '--outputs', 'src/new.py')
            yield OUT

        def perm_main(ctx):
            for _ in range(4):
                yield OUT
            ctx.cli('permit', outcome['req'], '--once', '--scope', 'pytest -q')
            ctx.cli('log', 'pytest 한 번 허용', '--task', tid)
            yield OUT
        self.backend.subs[tid] = [asks]
        self.backend.perms = [perm_main]
        self.until(lambda: 'req' in outcome, what='허용 요청')
        asked_at = self.clock()
        self.until(lambda: self.backend.main_specs(), limit=5, what='L2 메인(묶음 시간을 기다리지 않는다)')
        self.assertLess((self.clock() - asked_at).total_seconds(), 30)
        spec = self.backend.main_specs()[0]
        self.assertEqual(spec.role, 'perm')
        self.assertIn('PERMISSION_ESCALATED', spec.prompt)
        self.assertIn(outcome['req'], spec.prompt)
        self.until(lambda: self.status(tid) == 'DONE', advance=20, what='허용 뒤 완료')
        self.assertTrue(outcome.get('allowed'))
        self.assertFalse(self.backend.killed, '권한 대기 중에는 IDLE_TIMEOUT으로 죽이지 않는다')
        self.assertEqual([k for k, _s in self.main_signals()], ['perm'])

    def test_unanswered_request_is_retried_a_bounded_number_of_times(self):
        tid = self.commit_spec_task()

        def asks(ctx):
            yield OUT
            self.d.q.request_permission(tid, action='command', target='make')
            yield HANG
        self.backend.subs[tid] = [asks]
        def crash(ctx):
            yield EXIT(1)
        self.backend.perms = [crash] * 5
        self.tick(count=10, advance=5)   # IDLE_TIMEOUT(60초) 안: 거부 뒤에도 같은 서브가 살아 있다
        self.assertEqual([k for k, _s in self.main_signals()], ['perm'] * 3)
        self.assertEqual(self.d.q.permission_request('REQ-001')['status'], 'DENIED', '시도를 다 쓰면 바로 거부한다')


class DependencyFailureTest(dsupport.DaemonCase):
    def test_fatal_failure_reports_dependents_then_cancel_cascades(self):
        a = self.commit_spec_task(scope='a/**')
        b = self.commit_spec_task(scope='b/**', deps=[a])
        c = self.commit_spec_task(scope='c/**', deps=[b])
        d = self.commit_spec_task(scope='d/**')
        self.backend.subs[a] = [fail_sub()]
        self.backend.subs[d] = [good_sub('d/x.txt', '1\n')]
        self.backend.mains = [logger_main('선행 취소', commands=[('cancel', a, '--reason', '불필요')])]
        self.until(lambda: self.status(a) == 'FAILED_FATAL', what='치명 실패')
        self.until(lambda: self.status(d) == 'DONE', what='무관한 작업은 계속')
        self.assertEqual((self.status(b), self.status(c)), ('PENDING', 'PENDING'))
        self.until(lambda: self.backend.main_specs(), advance=30)
        prompt = self.backend.main_specs()[0].prompt
        self.assertIn('DEPENDENCY_FAILED', prompt)
        self.assertIn(b, prompt)
        self.assertIn(c, prompt)
        self.until(lambda: self.status(c) == 'CANCELLED', advance=30, what='연쇄 취소')
        self.assertEqual((self.status(a), self.status(b)), ('CANCELLED', 'CANCELLED'))
        cascaded = [e for e in self.d.q.events(type='transition') if (e['payload'] or {}).get('cascade_from') == a]
        self.assertEqual(sorted(e['task_id'] for e in cascaded), [b, c])


class QueueDrainedTest(dsupport.DaemonCase):
    def test_final_report_is_requested_once_when_nothing_is_left(self):
        a = self.commit_spec_task(scope='a/**')
        b = self.commit_spec_task(scope='b/**')
        self.backend.subs[a] = [good_sub('a/x.txt', '1\n')]
        self.backend.subs[b] = [good_sub('b/x.txt', '1\n')]
        self.backend.mains = [logger_main('최종 보고', report='# 최종 보고\n완료 2건\n')]
        self.until(lambda: self.status(a) == 'DONE' and self.status(b) == 'DONE', what='모두 완료')
        self.until(lambda: self.backend.main_specs(), advance=30, what='최종 보고 메인')
        self.assertIn('QUEUE_DRAINED', self.backend.main_specs()[0].prompt)
        self.until(lambda: not self.d.runs, advance=30)
        self.tick(count=10, advance=30)
        self.assertEqual(len(self.d.q.events(type='QUEUE_DRAINED')), 1)
        self.assertEqual(len(self.backend.main_specs()), 1)
        reports = list((self.d.flow / 'reports').glob('*.md'))
        self.assertEqual(len(reports), 1)
        self.assertIn('완료 2건', reports[0].read_text(encoding='utf-8'))

    def test_new_work_after_drain_drains_again(self):
        a = self.commit_spec_task(scope='a/**')
        self.backend.subs[a] = [good_sub('a/x.txt', '1\n')]
        self.backend.mains = [logger_main(), logger_main()]
        self.until(lambda: self.backend.main_specs(), limit=40, advance=30)
        self.until(lambda: not self.d.runs, advance=30)
        b = self.commit_spec_task(scope='b/**')
        self.backend.subs[b] = [good_sub('b/x.txt', '1\n')]
        self.until(lambda: len(self.backend.main_specs()) == 2, limit=60, advance=30)
        self.assertEqual(len(self.d.q.events(type='QUEUE_DRAINED')), 2)

    def test_empty_queue_is_not_drained(self):
        self.tick(count=5, advance=60)
        self.assertEqual(self.d.q.events(type='QUEUE_DRAINED'), [])


class MainFailureTest(dsupport.DaemonCase):
    def test_failing_main_is_retried_then_events_are_given_up(self):
        a = self.commit_spec_task(scope='a/**')
        self.backend.subs[a] = [human_sub()]

        def broken(ctx):
            yield OUT
            yield EXIT(1)
        self.backend.mains = [broken] * 5
        self.until(lambda: len([1 for _k, s in self.main_signals() if 'NEEDS_HUMAN' in s]) == 3, limit=60, advance=30, what='3번 시도')
        self.until(lambda: self.d.q.events(type='main_failed'), limit=20, advance=30, what='포기 기록')
        self.tick(count=10, advance=30)
        tried = [s for kind, s in self.main_signals() if 'NEEDS_HUMAN' in s]
        self.assertEqual(len(tried), 3, '포기한 묶음은 다시 부르지 않는다')


class AssignmentGateTest(dsupport.DaemonCase):
    def test_failed_guard_check_blocks_launch_and_waits(self):
        tid = self.commit_spec_task()
        type(self).guard_problems = ['훅이 시작되지 않는다']
        self.addCleanup(setattr, type(self), 'guard_problems', None)
        self.tick(count=3)
        self.assertEqual(self.status(tid), 'PENDING')
        self.assertFalse(self.backend.starts)
        self.assertEqual(self.d.state['waiting'], {tid: 'GUARD_FAILED'})
        self.assertEqual(len([e for e in self.d.q.events(tid) if e['type'] == 'assign_waiting']), 1)
        self.assertEqual(self.d.q.task(tid)['attempt'], 0, '기다리는 동안 시도 횟수를 쓰지 않는다')
        type(self).guard_problems = []
        self.tick(advance=301)    # 점검 결과 재사용 시간(GUARD_CHECK_TTL)이 지난다
        self.until(lambda: self.status(tid) == 'DONE')

    def test_hosts_that_cannot_enforce_the_hook_are_never_assigned(self):
        self.picker.agent_hosts = {'codex-x': 'codex', 'agy-x': 'agy', 'claude-a': 'claude'}
        self.picker.script = lambda crew, avoid: dispatch.Pick('codex-x', 'm', 'codex-x:m', crew, False) if 'codex-x' not in avoid else None
        tid = self.commit_spec_task()
        self.until(lambda: self.status(tid) == 'DONE')
        avoided = self.picker.requests[0][1]
        self.assertTrue({'codex-x', 'agy-x'} <= avoided)
        self.assertEqual(self.backend.sub_specs(tid)[0].agent, 'claude-a')
        self.assertEqual(set(self.guard_calls), {'claude'})

    def test_all_gated_waits_without_spending_an_attempt_then_assigns(self):
        tid = self.commit_spec_task()
        gate = {'open': False}
        self.picker.script = lambda crew, avoid: None if gate['open'] else dispatch.Wait('ALL_GATED', '5h>=95%')
        self.tick(count=4)
        self.assertEqual((self.status(tid), self.d.q.task(tid)['attempt']), ('PENDING', 0))
        waits = [e for e in self.d.q.events(tid) if e['type'] == 'assign_waiting']
        self.assertEqual(len(waits), 1)
        self.assertEqual(waits[0]['payload']['reason'], 'ALL_GATED')
        gate['open'] = True
        self.until(lambda: self.status(tid) == 'DONE')

    def test_usage_limit_cools_the_agent_down_and_retries(self):
        tid = self.commit_spec_task()

        def limited(ctx):
            yield OUT
            ctx.limit = True
            yield EXIT(1)
        self.backend.subs[tid] = [limited, good_sub()]
        self.until(lambda: self.picker.cooldowns, what='쿨다운 기록')
        self.assertEqual(self.picker.cooldowns[0][0], 'claude-a')
        task = self.d.q.task(tid)
        self.assertEqual((task['status'], task['error_code'], task['summary']), ('FAILED_RETRYABLE', 'TOOL_ERROR', '사용량 한도'))
        self.until(lambda: self.status(tid) == 'DONE', limit=60, advance=30)


class GateDeferralTest(dsupport.DaemonCase):
    def test_deferred_gate_is_retried_and_stuck_is_reported(self):
        tid = self.commit_spec_task()
        calls = []
        original = self.d._gate_fn

        def scripted(task_id):
            calls.append(self.clock())
            if len(calls) <= 3:
                return merge_gate.GateResult(task_id, 'DEFERRED', reason='INTEGRATION_DIRTY')
            return original(task_id)
        self.d._gate_fn = scripted
        self.backend.mains = [logger_main('조치 요청')]
        self.until(lambda: self.status(tid) == 'DONE', limit=40, advance=30, what='보류 뒤 병합')
        self.assertEqual(len(calls), 4)
        gaps = [(b - a).total_seconds() for a, b in zip(calls, calls[1:])]
        self.assertTrue(all(g >= 60 for g in gaps), gaps)
        stuck = self.d.q.events(type='GATE_STUCK')
        self.assertEqual(len(stuck), 1)
        self.until(lambda: self.backend.main_specs(), limit=20, advance=30, what='GATE_STUCK 메인')
        self.assertIn('GATE_STUCK', self.backend.main_specs()[0].prompt)
