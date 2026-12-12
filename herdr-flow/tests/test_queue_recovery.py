"""큐 보강(검토 hf-r1의 M3·M4·M6·경미 3·5): 절대 경로 허용, 옛 사람 결정, 죽은 서브 회수, 서브 환경 변수, 결정 문서 항목."""
import io
import json
import os
import unittest

import qsupport
import support  # noqa: F401
import test_guard_runtime as runtime
from gsupport import RepoCase
from hflow import queue_cli
from hflow.queue_ops import MAIN, TransitionError, ValidationError, sub_actor
from hflow.worktree import Worktrees


class AbsolutePermitTest(qsupport.QueueCase):
    def consume(self, action, target, scope, ask):
        tid = self.running()['task_id']
        req = self.q.request_permission(tid, action=action, target=target)
        self.q.permit(req, scope=[scope], once=True, actor=MAIN)
        return self.q.consume_permit(tid, action=action, target=ask)

    def test_an_absolute_read_permit_matches_the_same_path(self):
        self.assertIsNotNone(self.consume('read', '/outside/other.txt', '/outside/other.txt', '/outside/other.txt'))

    def test_backslashes_in_the_permitted_path_are_the_same_path(self):
        self.assertIsNotNone(self.consume('read', 'D:/outside/other.txt', 'D:\\outside\\other.txt', 'D:/outside/other.txt'))

    def test_an_absolute_path_permit_does_not_widen(self):
        self.assertIsNone(self.consume('read', '/outside/other.txt', '/outside/**', '/outside/other.txt'))

    def test_command_permits_stay_exact(self):
        self.assertIsNone(self.consume('command', 'run a\\b', 'run a/b', 'run a\\b'))


class StaleDecisionTest(qsupport.QueueCase):
    def test_a_new_question_needs_a_new_decision(self):
        tid = self.running()['task_id']
        self.write('d.md', 'q1\n')
        self.q.human(tid, doc='d.md', summary='q1', actor=sub_actor(tid), worker='w1')
        self.q.requeue(tid, decision='yes to q1', actor=MAIN)
        self.q.acquire_lease(tid, 'w1')
        self.q.human(tid, doc='d.md', summary='q2', actor=sub_actor(tid), worker='w1')
        self.assertIsNone(self.q.task(tid)['human_decision'])
        with self.assertRaises(ValidationError) as ctx:
            self.q.requeue(tid, actor=MAIN)
        self.assertEqual(ctx.exception.code, 'HUMAN_DECISION_REQUIRED')
        self.assertIn('yes to q1', json.dumps([e['payload'] for e in self.q.events(tid)], ensure_ascii=False))


class ReclaimTest(qsupport.QueueCase):
    def cli(self, *args, **env):
        out, err = io.StringIO(), io.StringIO()
        code = queue_cli.main(list(args), env=qsupport.clean_env(HFLOW_DIR=str(self.q.flow), **env), cwd=str(self.root),
                              out=out, err=err, clock=self.clock)
        return code, out.getvalue() + err.getvalue()

    def test_a_live_lease_is_not_reclaimed_without_force(self):
        tid = self.running()['task_id']
        code, text = self.cli('reclaim', tid)
        self.assertEqual(code, 3, text)
        self.assertIn('LEASE_ACTIVE', text)
        self.assertEqual(self.q.task(tid)['status'], 'IN_PROGRESS')

    def test_an_expired_lease_is_reclaimed_and_can_be_leased_again_after_the_backoff(self):
        tid = self.running()['task_id']
        self.clock.advance(self.q.params['LEASE_TTL'] + 1)
        code, text = self.cli('reclaim', tid)
        self.assertEqual(code, 0, text)
        self.assertEqual((self.q.task(tid)['status'], self.q.task(tid)['error_code']), ('FAILED_RETRYABLE', 'TIMEOUT'))
        self.clock.advance(3600)
        code, text = self.cli('reclaim', tid)
        self.assertEqual((code, self.q.task(tid)['status']), (0, 'PENDING'), text)
        self.assertEqual(self.cli('lease', tid)[0], 0)

    def test_force_reclaims_a_dead_session_before_the_lease_runs_out(self):
        tid = self.running()['task_id']
        code, text = self.cli('reclaim', tid, '--force')
        self.assertEqual((code, self.q.task(tid)['status']), (0, 'FAILED_RETRYABLE'), text)

    def test_a_reported_task_waits_for_the_gate(self):
        tid = self.running()['task_id']
        self.q.finish(tid, summary='done', actor=sub_actor(tid), worker='w1')
        code, text = self.cli('reclaim', tid, '--force')
        self.assertEqual(code, 3, text)
        self.assertEqual(self.q.task(tid)['status'], 'IN_PROGRESS')

    def test_only_the_main_session_may_reclaim(self):
        tid = self.running()['task_id']
        for env in ({'HERDR_CREW_ROLE': 'sub'}, {'HFLOW_TASK': tid}):
            code, text = self.cli('reclaim', tid, '--force', **env)
            self.assertEqual(code, 4, (env, text))


class SubEnvironmentTest(RepoCase):
    def test_worktree_env_carries_the_role_and_the_queue(self):
        tid = self.new_task()
        self.lease(tid)
        env = Worktrees(self.q).add(tid)['env']
        self.assertEqual((env['HERDR_CREW_ROLE'], env['HFLOW_TASK'], env['HFLOW_DIR']), ('sub', tid, str(self.q.flow)))

    def test_lease_output_lists_the_whole_environment(self):
        tid = self.new_task()
        out = io.StringIO()
        self.assertEqual(queue_cli.main(['lease', tid], env=self.env, cwd=str(self.repo), out=out, err=out), 0, out.getvalue())
        for name in ('HERDR_CREW_ROLE=sub', 'HFLOW_TASK=%s' % tid, 'HFLOW_WORKER=', 'HFLOW_ROOT='):
            self.assertIn(name, out.getvalue())

    def test_a_task_session_is_a_sub_even_without_the_role_variable(self):
        self.assertEqual(queue_cli.current_role({'HFLOW_TASK': 'T-001'}), 'sub')
        self.assertEqual(queue_cli.current_role({}), 'main')


class DecisionDocumentTest(runtime.GuardRuntimeBase):
    def test_the_document_has_the_question_the_effects_and_the_blocked_tasks(self):
        other = self.queue.add_task(type='EDIT', spec='specs/T.md', scope=['zzz/**'], size='S', deps=[runtime.TASK])
        self.run_hook(self.payload(command='git push origin main'))
        task = self.queue.task(runtime.TASK)
        doc = (self.wt / task['decision_doc']).read_text(encoding='utf-8')
        self.assertIn('## 결정할 질문', doc)
        self.assertEqual(doc.split('## 결정할 질문')[1].split('##')[0].count('?'), 1)
        self.assertEqual(doc.split('## 선택지')[1].split('## 추천안')[0].count('영향:'), 3)
        self.assertIn(other['task_id'], doc.split('## 막히는 작업')[1])


if __name__ == '__main__':
    unittest.main()
