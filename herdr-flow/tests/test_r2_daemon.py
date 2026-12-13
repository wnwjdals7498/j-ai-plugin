"""2차 검토·실사용 시험 결함 재현(데몬): 메인 권한(M3), 메인 실패(M4·M6·D2·D3), 창·패널 대기(M5), 관문 상태(M8), 환경(6·D4)."""
import contextlib
import io
import json
import os
from pathlib import Path
import unittest
from unittest import mock

import dsupport
from dsupport import EXIT, HANG, IDLE, OUT, good_sub
from hflow import cli, daemon_cli, dispatch, guard, sessions
from hflow.queue_ops import MAIN
import support  # noqa: F401


def crash_main(ctx):
    yield EXIT(1)


def silent_main(ctx):
    yield OUT          # 아무것도 하지 않고 정상 종료


class MainRuleTest(dsupport.DaemonCase):
    def test_main_tool_rule_covers_only_queue_commands(self):
        args = self.d._main_tool_args()
        self.assertIn('Bash(hflow queue:*)', args)
        self.assertNotIn('Bash(hflow:*)', args)

    def test_cli_refuses_everything_but_queue_for_the_daemon_main(self):
        for argv in (['install-hosts'], ['gate', 'T-001'], ['worktree', 'list'], ['crew', 'status'], ['daemon', 'stop']):
            err = io.StringIO()
            with mock.patch.dict(os.environ, {'HFLOW_ROLE': guard.MAIN_ROLE}), contextlib.redirect_stderr(err):
                self.assertEqual(cli.main(argv), 4, argv)
            self.assertIn('queue', err.getvalue())


class MainPathTest(dsupport.DaemonCase):
    env_extra = {'HFLOW_EVENT_COALESCE': '5'}

    def test_prompt_and_permission_rule_name_the_same_real_folder(self):
        tid = self.commit_spec_task()
        self.backend.subs[tid] = [HumanSub.script]
        self.until(lambda: self.backend.main_specs(), advance=10, what='메인 호출')
        spec = self.backend.main_specs()[0]
        report = os.path.join(os.path.realpath(str(self.d.flow)), 'reports')
        self.assertIn(report, spec.prompt)
        self.assertEqual(spec.cwd, os.path.realpath(str(self.q.root)))
        self.assertIn('한 번에 한 명령', spec.prompt)
        self.assertIn('queue permit REQ-001 --once', spec.prompt)


class LimitWhileAskingTest(dsupport.DaemonCase):
    def test_a_sub_waiting_for_permission_is_not_killed_as_limited(self):
        tid = self.commit_spec_task()
        seen = {}

        def asks(ctx):
            yield OUT
            seen['req'] = self.d.q.request_permission(tid, action='command', target='make')
            yield IDLE
            ctx.limit = True
            seen['limit'] = True
            while True:
                yield IDLE

        def hang(ctx):
            yield HANG
        self.backend.subs[tid] = [asks]
        self.backend.perms = [hang]
        self.tick(count=6, advance=1)
        self.assertTrue(seen.get('limit'))
        self.assertEqual(self.d.q.permission_request(seen['req'])['status'], 'OPEN')
        self.assertFalse(self.backend.killed)
        self.d.q.expire_request(seen['req'], '시험')
        self.tick(advance=1)
        self.assertTrue(self.backend.killed, '요청이 닫히면 한도 판정이 다시 적용된다')


class StopIdentityTest(dsupport.DaemonCase):
    def test_stop_does_not_kill_a_pid_it_cannot_identify(self):
        self.d.state['pid'] = os.getppid()
        self.d.state['pid_token'] = 'not-that-process'
        self.d.save_state()
        with mock.patch.object(daemon_cli.daemon_mod, 'is_running', return_value=True), \
                mock.patch.object(daemon_cli, '_kill_pid') as kill:
            daemon_cli.main_daemon(['stop', '--wait', '0'], env=self.env, cwd=self.repo, out=io.StringIO(), err=io.StringIO())
        kill.assert_not_called()


class MainFailureTest(dsupport.DaemonCase):
    env_extra = {'HFLOW_EVENT_COALESCE': '5'}

    def ask(self, tid):
        def script(ctx):
            yield OUT
            self.d.q.request_permission(tid, action='command', target='make')
            while True:
                yield IDLE
        return script

    def test_failing_permission_main_does_not_drop_other_signals(self):
        tid = self.commit_spec_task()
        other = self.commit_spec_task(scope='b/**')
        self.backend.subs[tid] = [self.ask(tid)]
        self.backend.subs[other] = [HumanSub.script]
        self.backend.perms = [crash_main] * 10
        self.tick(count=12, advance=1)
        self.d.p['EVENT_COALESCE'] = 1000
        self.tick(count=10, advance=1)
        self.assertIn('NEEDS_HUMAN', [e['signal'] for e in self.d.pending_signals()])

    def test_request_waits_for_a_model_without_spending_attempts(self):
        tid = self.commit_spec_task()
        self.backend.subs[tid] = [self.ask(tid)]
        down = {'on': True}
        self.picker.script = lambda task, avoid: dispatch.Wait('BUSY', '없음') if down['on'] and task == dispatch.MAIN_CREW_TASK else None
        self.tick(count=20, advance=1)
        self.assertEqual(self.d.state['perm_attempts'], {})
        down['on'] = False
        self.tick(count=3, advance=10)
        self.assertTrue([s for s in self.backend.main_specs() if s.role == 'perm'])

    def test_permission_main_that_ends_without_deciding_is_denied_at_once(self):
        tid = self.commit_spec_task()
        self.backend.subs[tid] = [self.ask(tid)]
        self.backend.perms = [silent_main]
        self.until(lambda: self.d.q.permission_request('REQ-001')['status'] == 'DENIED' if self.d.q.conn.execute(
            'SELECT COUNT(*) FROM permission_requests').fetchone()[0] else False, limit=8, what='빠른 거부')


class UnhandledMainTest(dsupport.DaemonCase):
    env_extra = {'HFLOW_EVENT_COALESCE': '5'}

    def planner(self, ctx):
        yield OUT
        spec = ctx.write_local('spec/proposals/impl.md', '구현 명세\n')
        ctx.cli('propose', '--from', ctx.task_id, '--spec', spec, '--scope', 'src/impl/**', '--reason', '구현')
        ctx.cli('finish', ctx.task_id, '--summary', '계획')
        yield OUT

    def test_main_that_did_nothing_gets_the_events_again(self):
        plan = self.commit_spec_task(scope='outputs/p/**', type='PLAN')
        self.backend.subs[plan] = [self.planner]
        self.backend.mains = [silent_main] * 10
        self.tick(count=40, advance=10)
        signals = [s for kind, s in self.main_signals()]
        self.assertGreaterEqual(sum('PROPOSALS_PENDING' in s for s in signals), 2)
        self.assertLessEqual(len(signals), 8, '다시 내는 횟수에는 상한이 있다')
        events = self.d.q.events()
        failed = [e['event_id'] for e in events if e['type'] == 'main_failed']
        drained = [e['event_id'] for e in events if e['type'] == 'QUEUE_DRAINED']
        self.assertTrue(failed, '메인이 계속 일을 안 해 묶음을 넘겼다')
        self.assertTrue(not drained or drained[0] > failed[0], '메인이 아직 결정할 수 있는 동안에는 비었다고 하지 않는다')

    def test_open_proposal_after_a_busy_main_is_offered_again_and_spec_survives(self):
        plan = self.commit_spec_task(scope='outputs/p/**', type='PLAN')
        self.backend.subs[plan] = [self.planner]

        def only_logs(ctx):
            yield OUT
            ctx.cli('log', '나중에')

        def accepts(ctx):
            yield OUT
            ctx.cli('accept', 'P-001')
        self.backend.mains = [only_logs, accepts]
        seen = {}

        def impl(ctx):
            yield OUT
            seen['spec'] = [p.read_text(encoding='utf-8') for p in (ctx.cwd / '.hflow' / 'spec').rglob('*.md')]
            ctx.commit('src/impl/a.py', 'x\n')
            ctx.cli('finish', ctx.task_id, '--summary', '완료', '--outputs', 'src/impl/a.py')
        self.backend.default_sub = impl
        self.until(lambda: len(self.d.q.tasks()) == 2, advance=10, what='다시 올라온 제안 승인')
        new = [t for t in self.d.q.tasks() if t['task_id'] != plan][0]['task_id']
        self.until(lambda: self.status(new) == 'DONE', advance=10, what='승인한 작업 완료')
        self.assertIn('구현 명세\n', seen['spec'])


class HumanSub:
    @staticmethod
    def script(ctx):
        yield OUT
        doc = ctx.write_local('decisions/%s.md' % ctx.task_id, '질문\n')
        ctx.cli('human', ctx.task_id, '--doc', doc, '--summary', '결정 필요')


class StartWaitTest(dsupport.DaemonCase):
    env_extra = {'HFLOW_EVENT_COALESCE': '5'}

    def block(self, reason, role='sub'):
        real = self.backend.start
        state = {'on': True, 'calls': 0}

        def start(spec):
            if state['on'] and (spec.role == 'sub') == (role == 'sub'):
                state['calls'] += 1
                raise sessions.SessionWait(reason, '창이 떴다')
            return real(spec)
        self.backend.start = start
        return state

    def test_no_slot_and_trust_prompt_wait_without_spending_attempts(self):
        for reason in ('NO_SLOT', 'TRUST_PROMPT'):
            with self.subTest(reason):
                tid = self.commit_spec_task(scope=reason + '/**')
                self.backend.subs[tid] = [good_sub(reason + '/a.txt', '1\n')]
                state = self.block(reason)
                self.tick(count=30, advance=3)
                task = self.d.q.task(tid)
                self.assertEqual((task['status'], task['attempt'], task['error_code']), ('PENDING', 0, None))
                self.assertLessEqual(state['calls'], 3, '대기 간격이 늘어난다')
                holds = list(self.d.state['holds'].values())
                self.assertEqual(holds[0]['reason'], reason)
                self.assertTrue(holds[0]['action'])
                shown = daemon_cli.render_status(daemon_cli.collect_status(self.d.q, self.d.flow))
                self.assertIn('%s → 할 일' % reason, shown.replace(' — 창이 떴다', ''))
                state['on'] = False
                self.until(lambda: self.status(tid) == 'DONE', advance=400, what='풀린 뒤 완료')
                self.assertEqual(self.d.state['holds'], {})

    def test_blocked_main_start_keeps_the_signals_and_backs_off(self):
        tid = self.commit_spec_task()
        self.backend.subs[tid] = [HumanSub.script]
        self.until(lambda: self.status(tid) == 'NEEDS_HUMAN', what='사람 대기')
        state = self.block('TRUST_PROMPT', role='main')
        self.tick(count=60, advance=5)
        self.assertLessEqual(state['calls'], 4)
        self.assertNotIn('main_failed', [e['type'] for e in self.d.q.events()])
        self.assertIn('NEEDS_HUMAN', [e['signal'] for e in self.d.pending_signals()])


class GateStateTest(dsupport.DaemonCase):
    def test_manual_gate_clears_the_stuck_state(self):
        tid = self.commit_spec_task()
        self.d.state['gate_defer'][tid] = 3
        self.d.state['stuck'].append(tid)
        self.d.q.acquire_lease(tid, 'w1')
        self.d.q.fail_task(tid, 'SPEC_AMBIGUOUS', summary='x')
        self.tick()
        self.assertEqual((self.d.state['gate_defer'], self.d.state['stuck']), ({}, []))


class SessionEnvTest(dsupport.DaemonCase):
    env_extra = {'HERDR_ENV': '1', 'HFLOW_EVENT_COALESCE': '5'}

    def test_daemon_sessions_do_not_inherit_the_herdr_marker(self):
        tid = self.commit_spec_task()
        self.backend.subs[tid] = [HumanSub.script]
        self.until(lambda: self.backend.main_specs(), advance=10, what='메인 호출')
        for spec in self.backend.starts:
            self.assertNotIn('HERDR_ENV', spec.env)
            self.assertIn('HERDR_ENV', spec.env_extra)
            self.assertIsNone(spec.env_extra['HERDR_ENV'])
        sub = self.backend.sub_specs()[0]
        self.assertEqual(sub.env['PYTHONDONTWRITEBYTECODE'], '1')
        self.assertIn('Monitor', sub.extra_args)


if __name__ == '__main__':
    unittest.main()
