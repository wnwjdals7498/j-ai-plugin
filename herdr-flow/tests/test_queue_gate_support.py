"""병합 관문이 큐에 기대는 작은 동작: FINISH 보고 뒤 리스 회수 제외, 저장 형식 로그, 보정·보류 이벤트, 보존본 표시."""
import unittest

import qsupport
import support  # noqa: F401
from hflow.queue_ops import FLOW_PREFIX, sub_actor


class GateSupportTest(qsupport.QueueCase):
    def test_reclaim_skips_tasks_waiting_for_the_gate(self):
        tid = self.running()['task_id']
        self.q.finish(tid, summary='끝', outputs=['src/a.py'], actor=sub_actor(tid))
        self.clock.advance(5000)
        self.assertEqual(self.q.reclaim_expired(), [])
        self.assertEqual(self.q.task(tid)['status'], 'IN_PROGRESS')

    def test_reclaim_still_takes_expired_tasks_without_a_report(self):
        tid = self.running()['task_id']
        self.clock.advance(5000)
        self.assertEqual(self.q.reclaim_expired(), [tid])

    def test_fail_task_stores_flow_relative_log_as_given(self):
        tid = self.running()['task_id']
        stored = FLOW_PREFIX + 'artifacts/%s/gate-1.log' % tid
        task = self.q.fail_task(tid, 'ACCEPTANCE_FAILED', summary='검증 실패', log_stored=stored)
        self.assertEqual((task['status'], task['detail_log']), ('FAILED_RETRYABLE', stored))

    def test_fail_task_log_still_must_be_inside_the_work_folder(self):
        tid = self.running()['task_id']
        with self.assertRaises(Exception) as ctx:
            self.q.fail_task(tid, 'ACCEPTANCE_FAILED', summary='x', log='../outside.log')
        self.assertEqual(ctx.exception.code, 'PATH_OUTSIDE')

    def test_note_event_records_without_changing_state(self):
        tid = self.running()['task_id']
        self.q.note_event(tid, 'gate_deferred', {'reason': 'INTEGRATION_DIRTY'})
        last = self.q.events(tid)[-1]
        self.assertEqual((last['type'], last['actor'], last['payload']), ('gate_deferred', 'daemon', {'reason': 'INTEGRATION_DIRTY'}))
        self.assertEqual(self.q.task(tid)['status'], 'IN_PROGRESS')

    def test_show_names_the_preserved_artifacts_folder_only_when_it_exists(self):
        tid = self.running()['task_id']
        self.assertNotIn('artifacts_dir', self.q.show(tid))
        folder = self.flow / 'artifacts' / tid
        folder.mkdir(parents=True)
        self.assertEqual(self.q.show(tid)['artifacts_dir'], str(folder))


if __name__ == '__main__':
    unittest.main()
