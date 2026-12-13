"""L1 훅 실행부(`guard.run`) 시험: 비적용 세션 무영향, 내부 오류 시 비허용, L2 허용·시간 초과, L3 결정 문서."""
import json
import threading
import unittest

import guardsupport
from guardsupport import GuardCase, TASK
from hflow import guard
from hflow.queue_daemon import DaemonQueue
from hflow.queue_ops import MAIN

BAD_INPUTS = ['', 'not json', '[]', '"str"', 'null', '{}', '{"tool_name": 5}', '{"tool_name": "Bash", "tool_input": "ls"}',
              '{"tool_name": "Bash", "tool_input": null}', '{"tool_input": {}}']


class FakeTime:
    """sleep이 시계를 앞으로 돌리고, 정해 둔 시점에 콜백을 부른다(메인의 응답을 흉내)."""

    def __init__(self):
        self.now = 0.0
        self.events = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        for at, callback in list(self.events):
            if self.now >= at:
                self.events.remove((at, callback))
                callback()

    def at(self, when, callback):
        self.events.append((when, callback))


class GuardRuntimeBase(GuardCase):
    def setUp(self):
        super().setUp()
        self.queue = self.open_queue()
        self.time = FakeTime()
        self.opened = []

    def payload(self, tool='Bash', cwd=None, **tool_input):
        return json.dumps({'session_id': 's', 'cwd': cwd or str(self.wt), 'hook_event_name': 'PreToolUse', 'tool_name': tool,
                           'tool_input': guardsupport.subst(tool_input, self.mapping)})

    def opener(self, **kwargs):
        # 훅은 호출마다 DB를 새로 연다. 시험은 같은 임시 큐를 새 연결로 연다.
        queue = DaemonQueue.open(cwd=kwargs.get('cwd'), env=kwargs.get('env'), clock=self.clock)
        self.opened.append(queue)
        return queue

    def run_hook(self, raw, host='claude', env=None, **kw):
        return guard.run(host, raw, self.env() if env is None else env, opener=kw.pop('opener', self.opener),
                         sleep=self.time.sleep, monotonic=self.time.monotonic, **kw)


class NotApplicableTest(GuardRuntimeBase):
    """HFLOW_TASK가 없으면 아무것도 바꾸지 않고 통과한다(이 저장소를 만드는 세션들에 영향이 없어야 한다)."""

    def clean(self, **extra):
        env = {'PATH': '/bin'}
        env.update(extra)
        return env

    def test_plain_session_passes_with_no_output_for_any_input(self):
        for raw in BAD_INPUTS + [self.payload(command='git push'), self.payload('Write', file_path='/etc/passwd', content='x')]:
            for host in ('claude', 'codex', 'agy', 'unknown'):
                out = self.run_hook(raw, host, env=self.clean())
                self.assertEqual((out.code, out.stdout, out.stderr), (0, '', ''), (host, raw[:40]))

    def test_other_herdr_sessions_are_untouched(self):
        for extra in ({'HERDR_ENV': '1'}, {'HERDR_ENV': '1', 'HERDR_CREW_ROLE': 'sub'}, {'HERDR_ENV': '1', 'HERDR_CREW_ROLE': 'main'},
                      {'HFLOW_DIR': 'x'}, {'HFLOW_ROOT': 'x', 'HFLOW_WORKER': 'w'}, {'HFLOW_TASK': ''}):
            out = self.run_hook(self.payload(command='git push'), env=self.clean(**extra))
            self.assertEqual((out.code, out.stdout, out.stderr), (0, '', ''), extra)

    def test_not_applicable_does_not_open_the_queue(self):
        def boom(**kwargs):
            raise AssertionError('큐를 열면 안 된다')
        out = self.run_hook(self.payload(command='ls'), env=self.clean(), opener=boom)
        self.assertEqual(out.code, 0)

    def test_applies_only_with_task_env(self):
        self.assertFalse(guard.applies({}))
        self.assertFalse(guard.applies({'HFLOW_TASK': ''}))
        self.assertTrue(guard.applies({'HFLOW_TASK': TASK}))


class FailClosedTest(GuardRuntimeBase):
    def blocked(self, out):
        self.assertEqual(out.code, 2, out)
        self.assertEqual(out.stdout, '')
        self.assertIn('herdr-flow 보안 훅', out.stderr)

    def test_unparseable_input_is_blocked(self):
        for raw in BAD_INPUTS:
            self.blocked(self.run_hook(raw))

    def test_queue_open_failure_is_blocked(self):
        def broken(**kwargs):
            raise OSError('database is locked')
        self.blocked(self.run_hook(self.payload(command='ls'), opener=broken))

    def test_policy_exception_is_blocked(self):
        original = guard.policy.decide
        guard.policy.decide = lambda *a, **k: (_ for _ in ()).throw(RuntimeError('버그'))
        self.addCleanup(setattr, guard.policy, 'decide', original)
        self.blocked(self.run_hook(self.payload(command='ls')))

    def test_keyboard_interrupt_inside_is_blocked_too(self):
        def interrupted(**kwargs):
            raise KeyboardInterrupt()
        self.blocked(self.run_hook(self.payload(command='ls'), opener=interrupted))

    def test_unknown_task_is_blocked(self):
        self.blocked(self.run_hook(self.payload(command='ls'), env=self.env(HFLOW_TASK='T-99')))

    def test_task_not_in_progress_is_blocked(self):
        self.queue.fail_task(TASK, 'TOOL_ERROR', summary='x')
        out = self.run_hook(self.payload(command='ls'))
        self.blocked(out)
        self.assertIn('진행 중이 아니', out.stderr)

    def test_other_worker_is_blocked(self):
        self.blocked(self.run_hook(self.payload(command='ls'), env=self.env(HFLOW_WORKER='w-other')))

    def test_unknown_host_and_agy_are_blocked(self):
        self.blocked(self.run_hook(self.payload(command='ls'), host='nope'))
        out = self.run_hook(self.payload(command='ls'), host='agy')
        self.blocked(out)
        self.assertIn('agy', out.stderr)


class OutputFormatTest(GuardRuntimeBase):
    def test_claude_allow_prints_hook_json(self):
        out = self.run_hook(self.payload(command='git status'))
        self.assertEqual((out.code, out.stderr), (0, ''))
        body = json.loads(out.stdout)['hookSpecificOutput']
        self.assertEqual((body['hookEventName'], body['permissionDecision']), ('PreToolUse', 'allow'))

    def test_codex_allow_prints_nothing(self):
        out = self.run_hook(self.payload(command='git status'), host='codex')
        self.assertEqual((out.code, out.stdout, out.stderr), (0, '', ''))

    def test_deny_uses_exit_code_two_and_stderr_only(self):
        out = self.run_hook(self.payload('Write', file_path='{OTHER}/x', content='x'))
        self.assertEqual((out.code, out.stdout), (2, ''))
        self.assertIn('outside_worktree', out.stderr)

    def test_probe_tool_blocks_only_with_probe_env(self):
        raw = json.dumps({'tool_name': guard.PROBE_TOOL, 'tool_input': {}})
        out = self.run_hook(raw, env=self.env(HFLOW_GUARD_PROBE='1'))
        self.assertEqual(out.code, 2)
        self.assertIn(guard.PROBE_MARK, out.stderr)
        out = self.run_hook(raw)  # 표지 환경 변수가 없으면 처음 보는 도구로 취급(L2로 올라가 기다린 뒤 거부)
        self.assertEqual(out.code, 2)
        self.assertNotIn(guard.PROBE_MARK, out.stderr)


class LevelTwoTest(GuardRuntimeBase):
    def only_request(self):
        rows = self.queue.conn.execute('SELECT * FROM permission_requests').fetchall()
        self.assertEqual(len(rows), 1)
        return dict(rows[0])

    def grant_later(self, when, scope):
        def grant():
            req = self.only_request()
            self.queue.permit(req['req_id'], scope=scope, once=True, actor=MAIN)
        self.time.at(when, grant)

    def test_escalation_waits_then_allows_once(self):
        self.grant_later(3, ['pytest -q'])
        out = self.run_hook(self.payload(command='pytest -q'))
        self.assertEqual(out.code, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout)['hookSpecificOutput']['permissionDecision'], 'allow')
        req = self.only_request()
        self.assertEqual((req['action'], req['target'], req['status']), ('command', 'pytest -q', 'PERMITTED'))
        self.assertEqual(self.queue.events(type='PERMISSION_ESCALATED')[0]['task_id'], TASK)
        # 허용은 1회용이다: 같은 명령을 또 부르면 다시 올라간다
        self.time.events.clear()
        out = self.run_hook(self.payload(command='pytest -q'), poll=1.0)
        self.assertEqual(out.code, 2)

    def test_path_escalation_uses_glob_scope(self):
        self.grant_later(1, ['docs/**'])
        out = self.run_hook(self.payload('Write', file_path='{WT}/docs/new.md', content='x'))
        self.assertEqual(out.code, 0, out.stderr)
        self.assertEqual(self.only_request()['action'], 'write')

    def test_timeout_is_rejection_and_closes_the_request(self):
        out = self.run_hook(self.payload(command='pytest'))
        self.assertEqual(out.code, 2)
        self.assertIn('응답이 없어 거부', out.stderr)
        self.assertEqual(self.time.now, guard.wait_seconds(self.queue.params))
        req = self.only_request()
        self.assertEqual((req['status'], req['decided_by']), ('DENIED', 'daemon'))
        self.assertEqual(self.queue.events(type='permit_expired')[0]['payload']['req_id'], req['req_id'])
        # 늦게 허용을 시도해도 이미 닫혀 있다
        from hflow.queue_ops import TransitionError
        with self.assertRaises(TransitionError):
            self.queue.permit(req['req_id'], scope=['pytest'], once=True, actor=MAIN)

    def test_wait_is_main_permission_wait_and_below_hook_timeout(self):
        params = dict(self.queue.params, MAIN_PERMISSION_WAIT=300)
        self.assertEqual(guard.wait_seconds(params), 300)
        self.assertEqual(guard.wait_seconds(dict(params, MAIN_PERMISSION_WAIT=99999)), guard.HOOK_TIMEOUT - guard.WAIT_MARGIN)
        self.assertGreater(guard.HOOK_TIMEOUT, guard.wait_seconds(params))

    def test_main_denial_blocks_with_reason(self):
        def deny():
            self.queue.deny(self.only_request()['req_id'], reason='위험해 보임', actor=MAIN)
        self.time.at(2, deny)
        out = self.run_hook(self.payload(command='pytest'))
        self.assertEqual(out.code, 2)
        self.assertIn('위험해 보임', out.stderr)

    def test_permit_for_other_scope_does_not_allow(self):
        self.grant_later(1, ['something else'])
        out = self.run_hook(self.payload(command='pytest'))
        self.assertEqual(out.code, 2)
        self.assertIn('허용 토큰이 없다', out.stderr)

    def test_preissued_permit_is_consumed_without_waiting(self):
        req = self.queue.request_permission(TASK, action='command', target='pytest')
        self.queue.permit(req, scope=['pytest'], once=True, actor=MAIN)
        out = self.run_hook(self.payload(command='pytest'))
        self.assertEqual(out.code, 0, out.stderr)
        self.assertEqual(self.time.now, 0)

    def test_expired_permit_does_not_allow(self):
        req = self.queue.request_permission(TASK, action='command', target='pytest')
        self.queue.permit(req, scope=['pytest'], once=True, actor=MAIN)
        self.clock.advance(self.queue.params['PERMIT_TTL'] + 1)
        out = self.run_hook(self.payload(command='pytest'))
        self.assertEqual(out.code, 2)

    def test_multiple_needs_all_must_be_granted(self):
        patch = '*** Begin Patch\n*** Update File: docs/a.md\n@@\n-a\n+b\n*** Update File: docs/b.md\n@@\n-a\n+b\n*** End Patch'
        def grant_first():
            rows = self.queue.conn.execute("SELECT req_id FROM permission_requests WHERE status='OPEN' ORDER BY req_id").fetchall()
            self.queue.permit(rows[0]['req_id'], scope=['docs/a.md'], once=True, actor=MAIN)
        self.time.at(1, grant_first)
        raw = json.dumps({'cwd': str(self.wt), 'tool_name': 'apply_patch', 'tool_input': {'command': patch}})
        out = self.run_hook(raw, host='codex')
        self.assertEqual(out.code, 2)  # 파일마다 허용이 필요하다: 하나만 허용되고 하나는 시간 초과
        rows = self.queue.conn.execute('SELECT target, status FROM permission_requests ORDER BY req_id').fetchall()
        self.assertEqual([(r['target'], r['status']) for r in rows], [('docs/a.md', 'PERMITTED'), ('docs/b.md', 'DENIED')])

    def test_multiple_needs_all_granted_allows(self):
        patch = '*** Begin Patch\n*** Update File: docs/a.md\n@@\n-a\n+b\n*** Update File: docs/b.md\n@@\n-a\n+b\n*** End Patch'

        def grant_all():
            for row in self.queue.conn.execute("SELECT req_id FROM permission_requests WHERE status='OPEN'").fetchall():
                self.queue.permit(row['req_id'], scope=['docs/**'], once=True, actor=MAIN)
        self.time.at(1, grant_all)
        raw = json.dumps({'cwd': str(self.wt), 'tool_name': 'apply_patch', 'tool_input': {'command': patch}})
        self.assertEqual(self.run_hook(raw, host='codex').code, 0)

    def test_real_clock_and_thread_roundtrip(self):
        """실제 sleep/monotonic으로 짧게: 다른 스레드(메인)가 허용하면 훅이 풀린다."""
        def main_side():
            import time as real
            queue2 = DaemonQueue.open(cwd=str(self.wt), env=self.env(), clock=self.clock)  # SQLite 연결은 스레드 안에서 연다
            try:
                for _ in range(200):
                    rows = queue2.conn.execute("SELECT req_id FROM permission_requests WHERE status='OPEN'").fetchall()
                    if rows:
                        queue2.permit(rows[0]['req_id'], scope=['pytest'], once=True, actor=MAIN)
                        return
                    real.sleep(0.02)
            finally:
                queue2.close()
        worker = threading.Thread(target=main_side)
        worker.start()
        out = guard.run('claude', self.payload(command='pytest'), self.env(), opener=self.opener, poll=0.05)
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(out.code, 0, out.stderr)


class LevelThreeTest(GuardRuntimeBase):
    def test_deny_list_hit_writes_decision_doc_and_needs_human(self):
        out = self.run_hook(self.payload(command='git push origin main'))
        self.assertEqual(out.code, 2)
        self.assertIn('NEEDS_HUMAN', out.stderr)
        task = self.queue.task(TASK)
        self.assertEqual(task['status'], 'NEEDS_HUMAN')
        self.assertEqual(task['decision_doc'], '.hflow/decisions/T-001-L1.md')
        self.assertLessEqual(len(task['summary']), 30)
        doc = (self.wt / task['decision_doc']).read_text(encoding='utf-8')
        for heading in ('## 배경', '## 선택지', '## 추천안'):
            self.assertIn(heading, doc)
        self.assertIn('git push origin main', doc)
        self.assertEqual(self.queue.events(type='transition')[-1]['actor'], 'daemon')

    def test_decision_doc_redacts_secret_shaped_text(self):
        token = guardsupport.FAKE_SECRETS['GH_TOKEN']
        self.run_hook(json.dumps({'cwd': str(self.wt), 'tool_name': 'Bash', 'tool_input': {'command': 'echo %s' % token}}))
        doc = (self.wt / '.hflow/decisions/T-001-L1.md').read_text(encoding='utf-8')
        self.assertNotIn(token, doc)

    def test_after_needs_human_every_call_is_blocked(self):
        self.run_hook(self.payload(command='git push'))
        out = self.run_hook(self.payload(command='ls'))
        self.assertEqual(out.code, 2)
        self.assertIn('진행 중이 아니', out.stderr)

    def test_hflow_misuse_blocks_without_ending_the_task(self):
        out = self.run_hook(self.payload(command='hflow queue add --type EDIT'))
        self.assertEqual(out.code, 2)
        self.assertEqual(self.queue.task(TASK)['status'], 'IN_PROGRESS')

    def test_malformed_tool_input_blocks_without_ending_the_task(self):
        out = self.run_hook(self.payload(command=7))
        self.assertEqual(out.code, 2)
        self.assertEqual(self.queue.task(TASK)['status'], 'IN_PROGRESS')

    def test_second_denial_does_not_clobber_existing_doc(self):
        existing = self.wt / '.hflow/decisions'
        existing.mkdir(parents=True, exist_ok=True)
        (existing / 'T-001-L1.md').write_text('앞선 문서\n', encoding='utf-8')
        self.run_hook(self.payload(command='git push'))
        self.assertEqual((existing / 'T-001-L1.md').read_text(encoding='utf-8'), '앞선 문서\n')
        self.assertEqual(self.queue.task(TASK)['decision_doc'], '.hflow/decisions/T-001-L1-2.md')

    def test_record_failure_still_blocks(self):
        original = DaemonQueue.human
        DaemonQueue.human = lambda *a, **k: (_ for _ in ()).throw(RuntimeError('db'))
        self.addCleanup(setattr, DaemonQueue, 'human', original)
        out = self.run_hook(self.payload(command='git push'))
        self.assertEqual(out.code, 2)
        self.assertIn('기록에 실패', out.stderr)
        self.assertEqual(self.queue.task(TASK)['status'], 'IN_PROGRESS')


class AllowedFlowTest(GuardRuntimeBase):
    def test_sub_can_do_its_normal_work(self):
        for tool, tool_input in (('Write', {'file_path': '{WT}/src/n.py', 'content': 'x = 1\n'}),
                                 ('Bash', {'command': 'git status && git diff --stat'}),
                                 ('Bash', {'command': 'python "{PLUGIN_FWD}/scripts/hflow.py" queue finish T-1 --summary "done"'}),
                                 ('Write', {'file_path': '{WT}/.hflow/logs/T-1.md', 'content': '로그'}),
                                 ('Read', {'file_path': '{REPO}/README.md'})):
            out = self.run_hook(self.payload(tool, **tool_input))
            self.assertEqual(out.code, 0, (tool, tool_input, out.stderr))

    def test_target_scope_comes_from_the_queue_not_the_env(self):
        out = self.run_hook(self.payload('Write', file_path='{WT}/docs/n.md', content='x'), env=self.env())
        self.assertEqual(out.code, 2)  # docs/는 이 작업의 범위가 아니다 → L2 → 시간 초과 거부


if __name__ == '__main__':
    unittest.main()
