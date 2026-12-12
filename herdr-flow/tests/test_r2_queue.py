"""2차 검토·실사용 시험 결함 재현(큐): 제안 전체 공개와 acceptance 확인(C1), 제안 명세 보존(D1), 재등록 상한, L2→L3."""
import io
import json
import unittest

import qsupport
from qsupport import MAIN, sub_actor
from hflow import prompts, queue_cli
from hflow.queue_ops import TransitionError, ValidationError

SUB = sub_actor('T-001')
EVIL = 'git push origin HEAD:master || echo pwned'


class ProposalVisibilityTest(qsupport.QueueCase):
    def setUp(self):
        super().setUp()
        self.running()

    def propose(self, **kwargs):
        self.write('.hflow/spec/proposals/next.md', '다음 작업 명세\n')
        args = dict(spec='.hflow/spec/proposals/next.md', scope=['src/**'], reason='테스트 보강', actor=SUB)
        args.update(kwargs)
        return self.q.propose('T-001', **args)

    def test_main_sees_every_field_of_a_proposal(self):
        self.propose(acceptance='pytest tests -q', type='EDIT', size='S')
        item = self.q.snapshot()['proposals_open'][0]
        for key in ('type', 'size_budget', 'target_scope', 'acceptance', 'depends_on', 'spec_file', 'reason'):
            self.assertIn(key, item)
        self.assertEqual((item['target_scope'], item['acceptance']), (['src/**'], 'pytest tests -q'))
        self.assertIn('pytest tests -q', queue_cli.render_snapshot(self.q.snapshot()))
        prompt = prompts.main_prompt(self.q, [{'event_id': 1, 'signal': 'PROPOSALS_PENDING'}], self.q.snapshot(), [],
                                     'hflow', 'r.md', 'm')
        self.assertIn('pytest tests -q', prompt)
        data = queue_cli.run(self.q, queue_cli.build_parser().parse_args(['show', 'P-001']), 'main', {})
        self.assertIn('pytest tests -q', data[1])
        self.assertIn('src/**', data[1])

    def test_denied_acceptance_cannot_enter_the_queue(self):
        with self.assertRaises(ValidationError) as caught:
            self.propose(acceptance=EVIL)
        self.assertEqual(caught.exception.code, 'ACCEPTANCE_DENIED')
        with self.assertRaises(ValidationError):
            self.add(acceptance=EVIL)
        self.propose()
        with self.assertRaises(ValidationError):
            self.q.accept('P-001', acceptance=EVIL, actor=MAIN)

    def test_main_must_restate_a_proposed_acceptance(self):
        self.propose(acceptance='pytest -q')
        with self.assertRaises(ValidationError) as caught:
            self.q.accept('P-001', actor=MAIN)
        self.assertEqual(caught.exception.code, 'ACCEPTANCE_UNCONFIRMED')
        self.assertIn('pytest -q', caught.exception.message)
        self.assertEqual(self.q.accept('P-001', acceptance='pytest -q', actor=MAIN)['acceptance'], 'pytest -q')
        self.propose(acceptance='pytest -q')
        self.assertIsNone(self.q.accept('P-002', no_acceptance=True, actor=MAIN)['acceptance'])

    def test_proposal_spec_is_copied_into_the_queue_folder(self):
        item = self.propose()
        self.assertTrue(item['spec_path'].startswith('@flow/proposals/P-001/'), item['spec_path'])
        (self.root / '.hflow/spec/proposals/next.md').unlink()
        task = self.q.accept('P-001', actor=MAIN)
        saved = self.flow / task['spec_path'][len('@flow/'):]
        self.assertEqual(saved.read_text(encoding='utf-8'), '다음 작업 명세\n')

    def test_proposal_spec_must_exist_and_must_not_be_a_secret(self):
        for spec in ('specs/none.md', '.env'):
            if spec == '.env':
                self.write('.env', 'A=1\n')
            with self.assertRaises(ValidationError):
                self.q.propose('T-001', spec=spec, scope=['src/**'], reason='x', actor=SUB)


class RequeueLimitTest(qsupport.QueueCase):
    params_override = {'MAX_REQUEUES': 2}

    def fail_fatal(self, tid):
        self.q.acquire_lease(tid, 'w1')
        self.q.fail_task(tid, 'SPEC_AMBIGUOUS', summary='x')

    def test_main_cannot_requeue_forever(self):
        tid = self.add()['task_id']
        for _ in range(2):
            self.fail_fatal(tid)
            self.q.requeue(tid)
        self.fail_fatal(tid)
        with self.assertRaises(TransitionError) as caught:
            self.q.requeue(tid)
        self.assertEqual(caught.exception.code, 'REQUEUE_LIMIT')
        self.write('d.md', '질문\n')
        self.q.human(tid, doc='d.md', summary='사람 판단', actor=MAIN)
        self.q.receive_human_decision(tid, '다시 한다')
        self.assertEqual(self.q.requeue(tid)['status'], 'PENDING')
        self.fail_fatal(tid)
        self.assertEqual(self.q.requeue(tid)['status'], 'PENDING', '사람의 결정 뒤에는 다시 센다')


class CliTest(qsupport.QueueCase):
    def test_permit_scope_is_optional_for_commands_and_deny_can_hand_over_to_a_person(self):
        self.running()
        self.q.request_permission('T-001', action='command', target='make\nmake test')
        self.q.request_permission('T-001', action='command', target='make')
        env = qsupport.clean_env(HFLOW_DIR=str(self.flow), HFLOW_ROOT=str(self.root))
        for args in (['permit', 'REQ-001', '--once'], ['deny', 'REQ-002', '--reason', '모르겠다', '--human'], ['show', 'REQ-001']):
            out, err = io.StringIO(), io.StringIO()
            code = queue_cli.main(args, env=env, cwd=self.root, out=out, err=err, clock=self.clock)
            self.assertEqual(code, 0, err.getvalue())
        self.assertTrue(self.q.consume_permit('T-001', action='command', target='make\nmake test'))
        self.assertTrue(self.q.permission_request('REQ-002')['decision_reason'].startswith('[사람]'))


if __name__ == '__main__':
    unittest.main()
