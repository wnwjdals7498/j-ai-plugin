"""hf-f5 D4 재현: 사람 결정으로 되살린 작업이 시도 횟수를 이어받아 `hard`(성능 L 필요)로 올라가 배정이 막힌다.

- NEEDS_HUMAN은 모델의 실패가 아니라 사람에게 묻는 일이다. 사람 결정으로 되살리면(`requeue`) 시도 횟수를 0으로 돌린다
  (FAILED_FATAL 재등록과 같다). 결정 없이는 되살릴 수 없으므로 끝없이 도는 일은 없다.
- 그래도 `hard` 때문에 후보가 없으면 `hflow status`의 배정 대기 줄에 이유가 보인다.
"""
import unittest

import dsupport
import qsupport
from qsupport import MAIN, QueueCase, sub_actor
from hflow import daemon_cli, dispatch
import support  # noqa: F401


class RequeueAfterHumanDecisionTest(QueueCase):
    def human_cycle(self, tid, n):
        self.q.acquire_lease(tid, 'w%d' % n)
        doc = self.write('docs/d%d.md' % n, '질문\n')
        self.q.human(tid, doc=doc, summary='결정 필요', actor=sub_actor(tid), worker='w%d' % n)
        self.q.receive_human_decision(tid, '결정 %d' % n)
        self.q.requeue(tid, actor=MAIN)

    def test_attempt_counter_restarts_after_a_human_decision(self):
        tid = self.add()['task_id']
        self.human_cycle(tid, 1)
        task = self.q.task(tid)
        self.assertEqual((task['status'], task['attempt']), ('PENDING', 0))
        self.assertEqual(dispatch.crew_task(task), 'impl', '사람이 답한 작업은 hard로 올리지 않는다')

    def test_repeated_human_questions_never_push_the_task_to_hard(self):
        tid = self.add()['task_id']
        for n in range(1, 5):
            self.human_cycle(tid, n)
            self.assertEqual(dispatch.crew_task(self.q.task(tid)), 'impl', n)

    def test_handoff_count_restarts_too(self):
        tid = self.add()['task_id']
        self.q.conn.execute('UPDATE tasks SET handoff_count = 2 WHERE task_id = ?', (tid,))
        self.human_cycle(tid, 1)
        self.assertEqual(self.q.task(tid)['handoff_count'], 0)

    def test_without_a_decision_the_task_is_not_revived(self):
        tid = self.add()['task_id']
        self.q.acquire_lease(tid, 'w1')
        doc = self.write('docs/d.md', '질문\n')
        self.q.human(tid, doc=doc, summary='결정 필요', actor=sub_actor(tid), worker='w1')
        with self.assertRaises(Exception) as caught:
            self.q.requeue(tid, actor=MAIN)
        self.assertIn('HUMAN_DECISION_REQUIRED', str(caught.exception) + getattr(caught.exception, 'code', ''))

    def test_failed_fatal_requeue_still_resets_as_before(self):
        tid = self.add()['task_id']
        self.q.acquire_lease(tid, 'w1')
        self.q.fail(tid, code='SPEC_AMBIGUOUS', retryable=False, summary='x', actor=sub_actor(tid), worker='w1')
        self.q.requeue(tid, actor=MAIN)
        self.assertEqual(self.q.task(tid)['attempt'], 0)


class HardWaitIsExplainedTest(dsupport.DaemonCase):
    def test_status_says_why_a_retried_task_waits_for_a_stronger_model(self):
        tid = self.commit_spec_task()
        self.q.conn.execute('UPDATE tasks SET attempt = 2, error_code = ? WHERE task_id = ?', ('TOOL_ERROR', tid))
        self.picker.script = lambda crew, avoid: dispatch.Wait('NO_CANDIDATE', '%s 작업을 맡을 수 있는 모델이 없다' % crew)
        self.tick(count=2)
        info = daemon_cli.collect_status(self.d.q, self.d.flow)
        text = daemon_cli.render_status(info)
        line = [l for l in text.splitlines() if l.startswith('배정 대기')]
        self.assertTrue(line, text)
        self.assertIn(tid, line[0])
        self.assertIn('NO_CANDIDATE', line[0])
        self.assertIn('hard', line[0])
        self.assertIn('2번', line[0], '몇 번 시도했는지 보인다')
        waiting = [e for e in self.q.events(tid) if e['type'] == 'assign_waiting']
        self.assertIn('hard', waiting[-1]['payload']['detail'])

    def test_plain_wait_for_a_first_attempt_has_no_hard_note(self):
        tid = self.commit_spec_task()
        self.picker.script = lambda crew, avoid: dispatch.Wait('NO_CANDIDATE', '%s 작업을 맡을 수 있는 모델이 없다' % crew)
        self.tick(count=2)
        text = daemon_cli.render_status(daemon_cli.collect_status(self.d.q, self.d.flow))
        line = [l for l in text.splitlines() if l.startswith('배정 대기')][0]
        self.assertIn('NO_CANDIDATE', line)
        self.assertNotIn('번 시도', line)


if __name__ == '__main__':
    unittest.main()
