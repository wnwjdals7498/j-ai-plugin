"""hflow queue CLI: 명령, 역할 강제, HFLOW_TASK, 종료 코드, JSON 출력."""
import contextlib
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest

import qsupport
import support  # noqa: F401
from hflow import queue_cli
from hflow.queue_daemon import DaemonQueue


class CliCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='hflow-c-'))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.root = self.tmp / 'work'
        self.root.mkdir()
        self.flow = self.tmp / 'flow'
        self.base = {'HFLOW_DIR': str(self.flow), 'HFLOW_ROOT': str(self.root)}

    def env(self, role='main', task=None, worker=None, **extra):
        env = qsupport.clean_env(**self.base)
        if role == 'sub':
            env['HERDR_CREW_ROLE'] = 'sub'
        if task:
            env['HFLOW_TASK'] = task
        if worker:
            env['HFLOW_WORKER'] = worker
        env.update(extra)
        return env

    def run_cli(self, *argv, **env_kwargs):
        out, err = io.StringIO(), io.StringIO()
        code = queue_cli.main(list(argv), env=self.env(**env_kwargs), cwd=self.root, out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def write(self, rel, text='내용\n'):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def daemon(self):
        queue = DaemonQueue.open(cwd=self.root, env=self.env())
        self.addCleanup(queue.close)
        return queue

    def add_task(self, scope='src/**', *extra):
        self.write('specs/T.md')
        code, out, err = self.run_cli('add', '--type', 'EDIT', '--spec', 'specs/T.md', '--scope', scope, '--size', 'M', *extra)
        self.assertEqual(code, 0, err)
        return out.split()[0]


class MainCommandTest(CliCase):
    def test_init_path_and_gitignore(self):
        code, out, _ = self.run_cli('init')
        self.assertEqual((code, out.strip()), (0, str(self.flow)))
        self.assertEqual((self.flow / '.gitignore').read_text(encoding='utf-8'), '*\n')
        self.assertTrue((self.flow / 'queue.db').is_file())
        self.assertEqual(self.run_cli('path')[1].strip(), str(self.flow))

    def test_add_show_snapshot(self):
        tid = self.add_task('src/api/**', '--deps', '', '--acceptance', 'pytest tests/api -q', '--priority', '50')
        self.assertEqual(tid, 'T-001')
        code, out, _ = self.run_cli('show', tid)
        self.assertEqual(code, 0)
        self.assertIn('T-001 PENDING (READY)', out)
        self.assertIn('pytest tests/api -q', out)
        code, out, _ = self.run_cli('snapshot')
        self.assertIn('PENDING 1', out)
        self.assertIn('READY: T-001', out)

    def test_scope_flag_repeats_or_json_array(self):
        self.write('specs/T.md')
        self.run_cli('add', '--type', 'EDIT', '--spec', 'specs/T.md', '--scope', 'a/**', '--scope', 'b/**', '--size', 'S')
        self.run_cli('add', '--type', 'EDIT', '--spec', 'specs/T.md', '--scope', '["c/**","d/**"]', '--size', 'S')
        code, out, _ = self.run_cli('show', 'T-001', '--json')
        self.assertEqual(json.loads(out)['target_scope'], ['a/**', 'b/**'])
        self.assertEqual(json.loads(self.run_cli('show', 'T-002', '--json')[1])['target_scope'], ['c/**', 'd/**'])

    def test_validation_errors_have_exit_code_2(self):
        code, out, err = self.run_cli('add', '--type', 'EDIT', '--spec', '../x.md', '--scope', 'a', '--size', 'S')
        self.assertEqual(code, 2)
        self.assertIn('PATH_OUTSIDE', err)
        self.assertEqual(self.run_cli('show', 'T-099')[0], 2)
        self.assertEqual(self.run_cli('add', '--type', 'EDIT', '--spec', 's.md', '--scope', '/abs', '--size', 'S')[0], 2)

    def test_requeue_cancel_and_log(self):
        tid = self.add_task()
        queue = self.daemon()
        queue.acquire_lease(tid, 'w')
        queue.fail_task(tid, 'SPEC_AMBIGUOUS', summary='명세 모호')
        self.write('specs/v2.md')
        code, out, err = self.run_cli('requeue', tid, '--spec', 'specs/v2.md', '--scope', 'src/new/**')
        self.assertEqual((code, out.strip()), (0, 'T-001 PENDING'), err)
        code, out, _ = self.run_cli('cancel', tid, '--reason', '불필요')
        self.assertEqual((code, out.strip()), (0, 'T-001 CANCELLED'))
        code, out, _ = self.run_cli('requeue', tid)
        self.assertEqual(code, 3)
        self.assertEqual(self.run_cli('log', 'T-001 취소: 불필요', '--task', tid)[0], 0)
        self.assertIn('T-001 취소: 불필요', self.run_cli('snapshot', '--decisions', '5')[1])

    def test_cancel_without_cascade_tells_how_to_cascade(self):
        a = self.add_task('a/**')
        self.add_task('b/**', '--deps', a)
        code, out, _ = self.run_cli('cancel', a)
        self.assertIn('--cascade', out)

    def test_permit_and_deny(self):
        tid = self.add_task()
        queue = self.daemon()
        queue.acquire_lease(tid, 'w')
        r1 = queue.request_permission(tid, action='write', target='docs/a.md')
        r2 = queue.request_permission(tid, action='install', target='pkg')
        self.assertEqual(self.run_cli('permit', r1, '--scope', 'docs/**')[0], 2)          # --once 없이는 거부
        code, out, err = self.run_cli('permit', r1, '--once', '--scope', 'docs/**')
        self.assertEqual(code, 0, err)
        self.assertIn('허용(1회', out)
        self.assertEqual(self.run_cli('deny', r2, '--reason', '허용 목록 밖')[0], 0)
        self.assertEqual(self.run_cli('deny', r2, '--reason', 'x')[0], 3)

    def test_accept_and_reject_proposals(self):
        tid = self.add_task()
        queue = self.daemon()
        queue.acquire_lease(tid, 'w')
        self.write('specs/P.md')
        code, out, err = self.run_cli('propose', '--from', tid, '--spec', 'specs/P.md', '--scope', 'src/s.py', '--reason', '세션 처리 누락',
                                      role='sub', task=tid)
        self.assertEqual((code, out.split()[:2]), (0, ['P-001', 'OPEN']), err)
        self.run_cli('propose', '--from', tid, '--spec', 'specs/P.md', '--scope', 'src/t.py', '--reason', '다른 누락', role='sub', task=tid)
        code, out, err = self.run_cli('accept', 'P-001')
        self.assertEqual((code, out.strip()), (0, 'P-001 -> T-002 PENDING'), err)
        code, out, _ = self.run_cli('reject', 'P-002', '--reason', '범위 밖')
        self.assertEqual((code, out.strip()), (0, 'P-002 REJECTED'))
        self.assertEqual(self.run_cli('accept', 'P-002')[0], 3)


class SubCommandTest(CliCase):
    def start(self):
        tid = self.add_task()
        queue = self.daemon()
        queue.acquire_lease(tid, 'w1')
        return tid

    def test_finish_records_report_not_done(self):
        tid = self.start()
        self.write('src/a.py')
        code, out, err = self.run_cli('finish', tid, '--summary', '인증 예외 처리 수정', '--outputs', 'src/a.py', '--log', 'logs/T-001.md',
                                      role='sub', task=tid, worker='w1')
        self.assertEqual(code, 0, err)
        self.assertIn('IN_PROGRESS', out)
        self.assertIn('DONE 판정은 데몬', out)
        task = self.daemon().task(tid)
        self.assertEqual((task['status'], task['report_kind'], task['outputs']), ('IN_PROGRESS', 'FINISH', ['src/a.py']))

    def test_summary_over_30_chars_is_rejected(self):
        tid = self.start()
        code, _, err = self.run_cli('finish', tid, '--summary', 'x' * 31, role='sub', task=tid)
        self.assertEqual(code, 2)
        self.assertIn('SUMMARY_TOO_LONG', err)

    def test_fail_handoff_human(self):
        tid = self.start()
        code, out, err = self.run_cli('fail', tid, '--code', 'TOOL_ERROR', '--retryable', '--summary', '의존 패키지 설치 실패',
                                      role='sub', task=tid)
        self.assertEqual((code, out.split()), (0, ['T-001', 'FAILED_RETRYABLE', 'TOOL_ERROR']), err)
        queue = self.daemon()
        queue.conn.execute("UPDATE tasks SET status = 'IN_PROGRESS', worker_id = 'w1', report_kind = NULL WHERE task_id = ?", (tid,))
        self.assertEqual(self.run_cli('handoff', tid, '--note', 'handoff/none.md', role='sub', task=tid)[0], 2)  # 노트 파일 없음
        self.write('handoff/T-001.md')
        code, out, err = self.run_cli('handoff', tid, '--note', 'handoff/T-001.md', role='sub', task=tid)
        self.assertEqual((code, out.split()[1]), (0, 'FAILED_RETRYABLE'), err)
        queue.conn.execute("UPDATE tasks SET status = 'IN_PROGRESS', worker_id = 'w1', report_kind = NULL WHERE task_id = ?", (tid,))
        self.assertEqual(self.run_cli('human', tid, '--doc', 'decisions/T-001.md', '--summary', 'DB 방식 결정', role='sub', task=tid)[0], 2)
        self.write('decisions/T-001.md', '# 결정\n')
        code, out, err = self.run_cli('human', tid, '--doc', 'decisions/T-001.md', '--summary', 'DB 방식 결정', role='sub', task=tid)
        self.assertEqual((code, out.split()[:2]), (0, ['T-001', 'NEEDS_HUMAN']), err)

    def test_sub_cannot_report_a_daemon_only_code(self):
        tid = self.start()
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
            self.run_cli('fail', tid, '--code', 'TIMEOUT', '--summary', 'x', role='sub', task=tid)
        self.assertEqual(ctx.exception.code, 2)

    def test_stale_worker_gets_exit_4(self):
        tid = self.start()
        code, _, err = self.run_cli('finish', tid, '--summary', '끝', role='sub', task=tid, worker='old-worker')
        self.assertEqual(code, 4)
        self.assertIn('WORKER_MISMATCH', err)

    def test_finish_on_pending_task_is_exit_3(self):
        tid = self.add_task()
        code, _, err = self.run_cli('finish', tid, '--summary', '끝', role='sub', task=tid)
        self.assertEqual(code, 3)
        self.assertIn('NOT_IN_PROGRESS', err)


class RoleEnforcementTest(CliCase):
    MAIN_COMMANDS = [
        ['add', '--type', 'EDIT', '--spec', 's.md', '--scope', 'a', '--size', 'S'],
        ['accept', 'P-001'], ['reject', 'P-001', '--reason', 'x'], ['requeue', 'T-001'], ['cancel', 'T-001'],
        ['permit', 'REQ-001', '--once', '--scope', 'a'], ['deny', 'REQ-001', '--reason', 'x'], ['snapshot'], ['log', '판단'],
    ]

    def test_sub_role_is_refused_every_main_command(self):
        tid = self.add_task()
        for argv in self.MAIN_COMMANDS:
            code, out, err = self.run_cli(*argv, role='sub', task=tid)
            self.assertEqual(code, 4, argv)
            self.assertIn('ROLE_FORBIDDEN', err)
            self.assertEqual(out, '')
        self.assertEqual(self.daemon().task(tid)['status'], 'PENDING')

    def test_sub_role_without_task_env_is_also_refused(self):
        self.add_task()
        self.assertEqual(self.run_cli('snapshot', role='sub')[0], 4)

    def test_main_may_not_use_sub_only_transitions(self):
        tid = self.add_task()
        queue = self.daemon()
        queue.acquire_lease(tid, 'w')
        for argv in (['finish', tid, '--summary', '끝'], ['fail', tid, '--code', 'TOOL_ERROR', '--summary', 'x'],
                     ['handoff', tid, '--note', 'n.md']):
            self.assertEqual(self.run_cli(*argv)[0], 4, argv)

    def test_hflow_task_rejects_other_task_ids(self):
        t1 = self.add_task('a/**')
        t2 = self.add_task('b/**')
        queue = self.daemon()
        queue.acquire_lease(t1, 'w1')
        queue.acquire_lease(t2, 'w2')
        for argv in (['finish', t2, '--summary', '끝'], ['fail', t2, '--code', 'TOOL_ERROR', '--summary', 'x'],
                     ['human', t2, '--doc', 'd.md', '--summary', 'x'], ['show', t2],
                     ['propose', '--from', t2, '--spec', 's.md', '--scope', 'a', '--reason', 'r']):
            code, _, err = self.run_cli(*argv, role='sub', task=t1)
            self.assertEqual(code, 4, argv)
            self.assertIn('TASK_MISMATCH', err)
        self.assertEqual(self.run_cli('show', t1, role='sub', task=t1)[0], 0)
        self.assertEqual(self.run_cli('finish', t1, '--summary', '끝', role='sub', task=t1)[0], 0)
        self.assertIsNone(self.daemon().task(t2)['report_kind'])

    def test_a_session_with_hflow_task_is_a_sub_even_without_the_role_variable(self):
        t1 = self.add_task('a/**')
        t2 = self.add_task('b/**')
        self.assertEqual(self.run_cli('cancel', t2, task=t1)[0], 4)
        self.assertEqual(self.run_cli('cancel', t1, task=t1)[0], 4)

    def test_sub_may_read_init_and_path(self):
        self.assertEqual(self.run_cli('init', role='sub', task='T-001')[0], 0)
        self.assertEqual(self.run_cli('path', role='sub', task='T-001')[0], 0)


class OutputTest(CliCase):
    def test_json_output(self):
        self.write('specs/T.md')
        code, out, _ = self.run_cli('add', '--type', 'PLAN', '--spec', 'specs/T.md', '--scope', 'a/**', '--size', 'L', '--json')
        data = json.loads(out)
        self.assertEqual((code, data['task_id'], data['type'], data['size_budget'], data['status']), (0, 'T-001', 'PLAN', 'L', 'PENDING'))
        snap = json.loads(self.run_cli('snapshot', '--json')[1])
        self.assertEqual(snap['ready'], ['T-001'])

    def test_no_command_prints_help(self):
        code, out, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assertIn('finish', out)

    def test_bad_params_file_is_reported(self):
        self.flow.mkdir()
        (self.flow / 'config.json').write_text('{"NOPE": 1}', encoding='utf-8')
        code, _, err = self.run_cli('snapshot')
        self.assertEqual(code, 2)
        self.assertIn('BAD_PARAMS', err)

    def test_config_json_overrides_params(self):
        self.flow.mkdir()
        (self.flow / 'config.json').write_text('{"SUMMARY_MAX": 5}', encoding='utf-8')
        tid = self.add_task()
        self.daemon().acquire_lease(tid, 'w')
        code, _, err = self.run_cli('finish', tid, '--summary', '여섯글자입니', role='sub', task=tid)
        self.assertEqual(code, 2)
        self.assertEqual(self.run_cli('finish', tid, '--summary', '다섯글자요', role='sub', task=tid)[0], 0)


if __name__ == '__main__':
    unittest.main()
