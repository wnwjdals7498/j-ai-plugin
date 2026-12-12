"""메인용 `cancel --cascade`(설계서 4.5): 후속 PENDING을 함께 취소한다. 서브는 계속 못 쓴다."""
import contextlib
import io
import unittest

import qsupport
import support  # noqa: F401
from hflow import queue_cli
from hflow.queue_ops import MAIN, RoleError, sub_actor
from test_queue_cli import CliCase


class CascadeLibraryTest(qsupport.QueueCase):
    def chain(self):
        a = self.add('a/**')['task_id']
        b = self.add('b/**', deps=[a])['task_id']
        c = self.add('c/**', deps=[b])['task_id']
        d = self.add('d/**')['task_id']  # 무관
        return a, b, c, d

    def test_cascade_cancels_every_pending_dependent_and_records_events(self):
        a, b, c, d = self.chain()
        result = self.q.cancel(a, reason='불필요', cascade=True, actor=MAIN)
        self.assertEqual(result['status'], 'CANCELLED')
        self.assertEqual(result['cascaded'], [b, c])
        self.assertEqual([t['status'] for t in (self.q.task(b), self.q.task(c), self.q.task(d))], ['CANCELLED', 'CANCELLED', 'PENDING'])
        for tid in (b, c):
            move = [e for e in self.q.events(tid) if e['type'] == 'transition'][-1]
            self.assertEqual((move['actor'], move['payload']['to'], move['payload']['cascade_from']), ('main', 'CANCELLED', a))

    def test_without_cascade_dependents_stay_pending(self):
        a, b, c, _ = self.chain()
        result = self.q.cancel(a, actor=MAIN)
        self.assertEqual(result['cascaded'], [])
        self.assertEqual([d['task_id'] for d in result['dependents']], [b, c])
        self.assertEqual(self.q.task(b)['status'], 'PENDING')

    def test_cascade_skips_dependents_it_may_not_cancel_and_reports_them(self):
        a = self.add('a/**')['task_id']
        b = self.add('b/**', deps=[a], spec='specs/B.md')['task_id']
        c = self.add('c/**', deps=[b], spec='specs/C.md')['task_id']
        self.set_status(b, 'IN_PROGRESS', worker_id='w9', lease_expires_at='2099-01-01T00:00:00.000Z')
        result = self.q.cancel(a, cascade=True, actor=MAIN)
        self.assertEqual(result['cascaded'], [c])
        self.assertEqual([(s['task_id'], s['status']) for s in result['skipped']], [(b, 'IN_PROGRESS')])
        self.assertEqual(self.q.task(b)['status'], 'IN_PROGRESS')

    def test_cascade_is_all_or_nothing_when_the_root_cancel_is_refused(self):
        a, b, _, _ = self.chain()
        self.set_status(a, 'DONE')
        with self.assertRaises(Exception):
            self.q.cancel(a, cascade=True, actor=MAIN)
        self.assertEqual(self.q.task(b)['status'], 'PENDING')

    def test_sub_cannot_cancel_or_cascade(self):
        a, b, _, _ = self.chain()
        with self.assertRaises(RoleError):
            self.q.cancel(a, cascade=True, actor=sub_actor(a))
        self.assertEqual((self.q.task(a)['status'], self.q.task(b)['status']), ('PENDING', 'PENDING'))


class CascadeCliTest(CliCase):
    def test_main_cli_cascade(self):
        a = self.add_task('a/**')
        b = self.add_task('b/**', '--deps', a)
        code, out, err = self.run_cli('cancel', a, '--cascade', '--reason', '불필요')
        self.assertEqual(code, 0, err)
        self.assertIn('연쇄 취소 1건', out)
        self.assertIn(b, out)
        self.assertIn('CANCELLED', self.run_cli('show', b)[1])

    def test_sub_role_is_still_refused(self):
        a = self.add_task('a/**')
        code, _, err = self.run_cli('cancel', a, '--cascade', role='sub', task=a)
        self.assertEqual(code, 4)
        self.assertIn('ROLE_FORBIDDEN', err)

    def test_cascade_without_flag_keeps_the_old_note(self):
        a = self.add_task('a/**')
        self.add_task('b/**', '--deps', a)
        self.assertIn('--cascade', self.run_cli('cancel', a)[1])


if __name__ == '__main__':
    unittest.main()
