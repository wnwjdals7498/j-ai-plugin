"""hf-f4 결함 재현(데몬): 처리되지 않은 제안이 있어도 최종 보고가 나간다(R3-1), 승인 창이 뜬 패널을 닫지 않고 사람을 기다린다(S2 F1)."""
import unittest

import dsupport
from dsupport import OUT, good_sub
from hflow import daemon as daemon_mod, daemon_cli
from hflow.worktree import Worktrees
import support  # noqa: F401


def planner(ctx):
    """제안 1건을 내고 끝나는 PLAN 서브."""
    yield OUT
    spec = ctx.write_local('spec/proposals/impl.md', '구현 명세\n')
    ctx.cli('propose', '--from', ctx.task_id, '--spec', spec, '--scope', 'src/impl/**', '--reason', '구현')
    ctx.cli('finish', ctx.task_id, '--summary', '계획')
    yield OUT


def busy_main(ctx):
    """제안을 승인도 반려도 하지 않고 로그만 남기고 끝난다."""
    yield OUT
    ctx.cli('log', '나중에 본다')


def silent_main(ctx):
    yield OUT


def reporting_main(ctx):
    yield OUT
    ctx.cli('log', '최종 보고')
    ctx.report('# 최종 보고\n')
    yield OUT


def human_sub(ctx):
    yield OUT
    doc = ctx.write_local('decisions/%s.md' % ctx.task_id, '질문\n')
    ctx.cli('human', ctx.task_id, '--doc', doc, '--summary', '결정 필요')


class UnhandledProposalReportTest(dsupport.DaemonCase):
    env_extra = {'HFLOW_EVENT_COALESCE': '5'}

    def plan(self, mains):
        plan = self.commit_spec_task(scope='outputs/p/**', type='PLAN')
        self.backend.subs[plan] = [planner]
        self.backend.mains = mains
        self.until(lambda: self.d.q.events(type='QUEUE_DRAINED'), limit=120, advance=10, what='최종 보고 신호')
        return plan

    def check_reported(self):
        drained = self.d.q.events(type='QUEUE_DRAINED')
        self.assertEqual(len(drained), 1)
        self.assertEqual(drained[0]['payload']['proposals_unhandled'], ['P-001'])
        self.until(lambda: any('QUEUE_DRAINED' in s for _, s in self.main_signals()), advance=10, what='최종 보고 메인')
        final = [spec for spec in self.backend.main_specs() if 'QUEUE_DRAINED' in spec.prompt]
        self.assertTrue(final)
        self.assertIn('P-001', final[0].prompt)
        self.assertIn('처리되지 않은 제안', final[0].prompt)
        self.until(lambda: not self.d.runs, advance=10)
        self.assertEqual(self.d.q.proposals('OPEN')[0]['proposal_id'], 'P-001', '제안은 사람이 정하도록 열린 채 남는다')
        self.assertEqual(self.d.summary()['proposals_unhandled'], ['P-001'])
        shown = daemon_cli.render_status(daemon_cli.collect_status(self.d.q, self.d.flow))
        self.assertIn('처리되지 않은 제안', shown)
        self.assertIn('P-001', shown)

    def test_busy_main_that_leaves_the_proposal_open_does_not_stop_the_final_report(self):
        self.plan([busy_main] * 3 + [reporting_main])
        self.check_reported()

    def test_main_that_gives_up_on_the_proposal_does_not_stop_the_final_report(self):
        self.plan([silent_main] * 3 + [reporting_main])
        self.check_reported()

    def test_a_proposal_the_main_may_still_decide_holds_the_final_report_back(self):
        self.commit_spec_task(scope='outputs/p/**', type='PLAN')
        self.backend.subs['T-001'] = [planner]
        self.backend.mains = [busy_main] * 20
        self.tick(count=12, advance=10)    # 재시도 상한(3) 전까지
        self.assertEqual(self.d.q.events(type='QUEUE_DRAINED'), [])


class ParkedPaneTest(dsupport.DaemonCase):
    env_extra = {'HFLOW_EVENT_COALESCE': '5'}

    def parked_sub(self):
        tid = self.commit_spec_task()
        self.backend.subs[tid] = [good_sub('src/a.txt', '1\n')]
        self.backend.park_roles = {'sub'}
        self.until(lambda: self.backend.panes, what='패널 열기')
        return tid

    def test_pane_with_a_trust_prompt_is_kept_and_continues_when_a_person_approves(self):
        tid = self.parked_sub()
        pane = self.backend.panes[0]
        self.tick(count=60, advance=5)    # 5분 동안 사람이 안 눌렀다
        self.assertEqual(len(self.backend.panes), 1, '패널을 반복해서 새로 만들지 않는다')
        self.assertEqual(self.backend.discarded, [], '승인 창이 뜬 패널을 닫지 않는다')
        task = self.d.q.task(tid)
        self.assertEqual((task['status'], task['attempt']), ('IN_PROGRESS', 1), '기다리는 동안에도 세션 하나만큼의 시도만 쓴다')
        self.assertEqual(self.backend.starts, [])
        pane.state = 'READY'
        self.backend.park_roles = set()
        self.until(lambda: self.status(tid) == 'DONE', advance=10, what='승인 뒤 완료')
        self.assertEqual(len(self.backend.panes), 1)
        self.assertEqual(len(self.backend.sub_specs(tid)), 1, '같은 패널의 세션으로 이어진다')
        self.assertEqual(self.d.q.task(tid)['attempt'], 1)
        started = [e for e in self.d.q.events(tid, type='session_started')]
        self.assertEqual(started[0]['payload']['attempt'], 1)
        self.assertEqual(self.d.state['parked'], {})

    def test_status_tells_which_pane_needs_what(self):
        tid = self.parked_sub()
        shown = daemon_cli.render_status(daemon_cli.collect_status(self.d.q, self.d.flow))
        line = next(l for l in shown.splitlines() if l.startswith('사람이 눌러야 함'))
        self.assertIn(tid, line)
        self.assertIn('p1', line)
        self.assertIn('subs', line)
        self.assertIn('TRUST_PROMPT', line)
        self.assertIn('대신 승인하지 않', line)
        self.assertEqual(self.d.summary()['parked'][tid]['pane'], 'p1')

    def test_a_pane_a_person_closed_gives_the_lease_back_and_retries_after_a_backoff(self):
        tid = self.parked_sub()
        pane = self.backend.panes[0]
        pane.state = 'GONE'
        self.tick(advance=3)
        task = self.d.q.task(tid)
        self.assertEqual((task['status'], task['attempt'], task['error_code']), ('PENDING', 0, None))
        self.assertEqual(self.d.parked, {})
        self.assertIsNone(Worktrees(self.d.q, self.repo).find(tid), '새로 만든 worktree는 지운다')
        self.assertEqual(self.d.state['holds'][tid]['reason'], 'TRUST_PROMPT')
        self.tick(count=5, advance=3)
        self.assertEqual(len(self.backend.panes), 1, '대기 시간 안에는 새로 만들지 않는다')
        self.tick(count=2, advance=70)
        self.assertEqual(len(self.backend.panes), 2)

    def test_stopping_the_daemon_closes_the_kept_pane_and_gives_the_lease_back(self):
        tid = self.parked_sub()
        pane = self.backend.panes[0]
        self.d.shutdown()
        self.assertEqual(self.backend.discarded, [pane.ref])
        task = self.d.q.task(tid)
        self.assertEqual((task['status'], task['attempt']), ('PENDING', 0))
        self.assertIsNone(Worktrees(self.d.q, self.repo).find(tid))
        self.assertEqual(self.d.parked, {})

    def test_a_crashed_daemon_leaves_a_pane_that_the_next_daemon_closes(self):
        tid = self.parked_sub()
        pane = self.backend.panes[0]
        self.assertIn(tid, self.d.state['parked'])
        other = daemon_mod.Daemon(self.repo, dict(self.env, **self.env_extra), backend=self.backend, picker=self.picker,
                                  guard=self._guard, clock=self.clock, hflow='hflow')
        self.addCleanup(other.close)
        other.recover()
        self.assertIn(pane.ref, self.backend.terminated)
        task = other.q.task(tid)
        self.assertEqual((task['status'], task['attempt']), ('PENDING', 0))
        self.assertEqual(other.state['parked'], {})

    def test_task_that_ended_elsewhere_does_not_keep_its_pane(self):
        tid = self.parked_sub()
        self.d.q.fail_task(tid, 'SPEC_AMBIGUOUS', summary='사람이 중단')
        self.tick(advance=3)
        self.assertEqual(self.d.parked, {})
        self.assertEqual(len(self.backend.discarded), 1)

    def test_a_kept_pane_gets_no_work_once_its_agent_is_switched_off(self):
        self.picker.agent_hosts = {'claude-a': 'claude', 'claude-b': 'claude'}
        tid = self.parked_sub()
        first = self.backend.panes[0]
        self.picker.disabled = {'claude-a'}    # 기다리는 사이에 껐고, 그 뒤에 사람이 승인한다
        self.backend.subs[tid] = [good_sub('src/a.txt', '1\n')]
        first.state = 'READY'
        self.backend.park_roles = set()
        self.until(lambda: self.status(tid) == 'DONE', advance=10, what='다른 에이전트로 완료')
        self.assertEqual(len(self.backend.discarded), 1)
        self.assertEqual([spec.agent for spec in self.backend.sub_specs(tid)], ['claude-b'])
        self.assertEqual(self.d.q.task(tid)['attempt'], 1, '지시를 받지 않은 패널은 시도로 세지 않는다')

    def test_main_pane_with_a_trust_prompt_is_kept_too(self):
        tid = self.commit_spec_task()
        self.backend.subs[tid] = [human_sub]
        self.backend.park_roles = {'main'}
        self.until(lambda: self.backend.panes, advance=10, what='메인 패널')
        self.tick(count=60, advance=5)
        self.assertEqual(len(self.backend.panes), 1)
        self.assertEqual(self.backend.discarded, [])
        self.assertIn('main', self.d.state['parked'])
        self.assertIn('NEEDS_HUMAN', [e['signal'] for e in self.d.pending_signals()], '신호는 처리 전까지 남는다')

        def main(ctx):
            yield OUT
            ctx.cli('log', '결정 대기를 보고')
            ctx.report('보고')
            yield OUT
        self.backend.mains = [main]
        self.backend.panes[0].state = 'READY'
        self.backend.park_roles = set()
        self.until(lambda: self.backend.main_specs() and not self.d.runs, advance=10, what='승인 뒤 메인')
        self.assertEqual(len(self.backend.panes), 1)
        self.assertEqual(self.d.state['parked'], {})
        self.assertTrue(list((self.d.flow / 'reports').glob('*.md')))


if __name__ == '__main__':
    unittest.main()
