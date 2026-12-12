"""hflow gate · hflow worktree · hflow queue lease: 손으로 돌리는 흐름(add → lease → worktree → 서브 → finish → gate)."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

import gsupport
import qsupport
import support  # noqa: F401
from gsupport import RepoCase
from hflow import gate_cli, queue_cli
from hflow.merge_gate import AcceptanceResult


class CliFlowCase(RepoCase):
    def cli_env(self, role='main', **extra):
        env = qsupport.clean_env(HFLOW_WORKTREE_ROOT=str(self.wt_root), HFLOW_INTEGRATION_BRANCH='main')
        if role == 'sub':
            env['HERDR_CREW_ROLE'] = 'sub'
        env.update(extra)
        return env

    def call(self, fn, *argv, cwd=None, **kwargs):
        out, err = io.StringIO(), io.StringIO()
        code = fn(list(argv), cwd=cwd or self.repo, out=out, err=err, **kwargs)
        return code, out.getvalue(), err.getvalue()

    def queue(self, *argv, role='main', cwd=None, **env):
        return self.call_q(argv, role, cwd, env)

    def call_q(self, argv, role, cwd, env):
        out, err = io.StringIO(), io.StringIO()
        code = queue_cli.main(list(argv), env=self.cli_env(role, **env), cwd=cwd or self.repo, out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def gate(self, *argv, role='main', runner=None, **env):
        return self.call(gate_cli.main_gate, *argv, env=self.cli_env(role, **env), runner=runner)

    def worktree(self, *argv, role='main', **env):
        return self.call(gate_cli.main_worktree, *argv, env=self.cli_env(role, **env))

    def add_and_lease(self, scope='src/**', *extra):
        self.write('specs/H.md', '손으로 쓰는 흐름\n')
        code, out, err = self.queue('add', '--type', 'EDIT', '--spec', 'specs/H.md', '--scope', scope, '--size', 'M', *extra)
        self.assertEqual(code, 0, err)
        tid = out.split()[0]
        code, out, err = self.queue('lease', tid, '--worker', 'w1')
        self.assertEqual(code, 0, err)
        return tid

    def sub_finish(self, tid, path, files):
        for rel, text in files.items():
            self.write(rel, text, cwd=path)
        self.git('add', '-A', cwd=path)
        self.git('commit', '-q', '-m', '서브 작업', cwd=path)
        code, out, err = self.queue('finish', tid, '--summary', '끝', '--outputs', *files, role='sub', cwd=path,
                                    HFLOW_TASK=tid, HFLOW_WORKER='w1', HFLOW_ROOT=str(path))
        self.assertEqual(code, 0, err)


class LeaseCommandTest(CliFlowCase):
    def test_lease_is_main_only_and_prints_the_sub_environment(self):
        self.write('specs/H.md', '명세\n')
        self.queue('add', '--type', 'EDIT', '--spec', 'specs/H.md', '--scope', 'src/**', '--size', 'S')
        code, out, err = self.queue('lease', 'T-001', role='sub', HFLOW_TASK='T-001')
        self.assertEqual((code, 'ROLE_FORBIDDEN' in err), (4, True))
        code, out, err = self.queue('lease', 'T-001')
        self.assertEqual(code, 0, err)
        self.assertIn('T-001 IN_PROGRESS', out)
        self.assertIn('HFLOW_WORKER=hand-T-001', out)
        self.assertEqual(self.queue('lease', 'T-001')[0], 3)                   # 이미 진행 중
        self.assertEqual(self.queue('lease', 'T-099')[0], 2)

    def test_lease_respects_readiness(self):
        self.write('specs/H.md', '명세\n')
        self.queue('add', '--type', 'EDIT', '--spec', 'specs/H.md', '--scope', 'src/**', '--size', 'S')
        self.queue('add', '--type', 'EDIT', '--spec', 'specs/H.md', '--scope', 'src/api/**', '--size', 'S')
        self.assertEqual(self.queue('lease', 'T-001')[0], 0)
        code, _, err = self.queue('lease', 'T-002')
        self.assertEqual((code, 'SCOPE_CONFLICT' in err), (3, True))


class ManualFlowTest(CliFlowCase):
    def test_add_lease_worktree_sub_finish_gate(self):
        tid = self.add_and_lease()
        code, out, err = self.worktree('add', tid)
        self.assertEqual(code, 0, err)
        path = self.wt_root / tid
        self.assertEqual(out.splitlines()[0], str(path))
        self.assertIn('HFLOW_ROOT=%s' % path, out)
        self.assertIn('HFLOW_WORKER=w1', out)
        self.assertIn('HERDR_CREW_ROLE=sub', out)
        self.assertIn(str(path / '.hflow' / 'spec' / 'specs' / 'H.md'), out)
        self.sub_finish(tid, path, {'src/feature.py': 'f = 1\n'})
        code, out, err = self.gate(tid)
        self.assertEqual((code, err), (0, ''))
        self.assertIn('%s DONE 병합 완료' % tid, out)
        self.assertEqual(self.git('show', 'main:src/feature.py'), 'f = 1')
        self.assertIn('DONE', self.queue('show', tid)[1])
        self.assertFalse(path.exists())

    def test_gate_json_output(self):
        tid = self.add_and_lease()
        self.worktree('add', tid)
        self.sub_finish(tid, self.wt_root / tid, {'src/feature.py': 'f = 1\n'})
        code, out, _ = self.gate(tid, '--json')
        data = json.loads(out)
        self.assertEqual((code, data['outcome'], data['status'], data['outputs']), (0, 'DONE', 'DONE', ['src/feature.py']))

    def test_gate_runs_the_acceptance_command_in_the_worktree(self):
        tid = self.add_and_lease('src/**', '--acceptance', '"%s" -c "import os, sys; sys.exit(0 if os.path.exists(\'src/feature.py\') else 1)"' % sys.executable)
        self.worktree('add', tid)
        self.sub_finish(tid, self.wt_root / tid, {'src/feature.py': 'f = 1\n'})
        code, out, err = self.gate(tid)
        self.assertEqual(code, 0, out + err)
        self.assertIn('acceptance=passed', out)

    def test_gate_exit_6_on_failure_and_7_on_deferral(self):
        tid = self.add_and_lease()
        self.worktree('add', tid)
        self.sub_finish(tid, self.wt_root / tid, {'docs/readme.md': '범위 밖\n'})
        code, out, _ = self.gate(tid)
        self.assertEqual(code, 6)
        self.assertIn('SCOPE_VIOLATION(재시도)', out)
        self.assertIn('FAILED_RETRYABLE', out)
        # 보류
        self.write('src/app.py', '내가 고치는 중\n')
        tid2 = self.add_and_lease('src/**')
        self.worktree('add', tid2)
        self.sub_finish(tid2, self.wt_root / tid2, {'src/app.py': 'print("task")\n'})
        code, out, _ = self.gate(tid2)
        self.assertEqual(code, 7)
        self.assertIn('INTEGRATION_DIRTY', out)
        self.assertIn('IN_PROGRESS 그대로', out)

    def test_gate_refuses_unfinished_and_unknown_tasks(self):
        tid = self.add_and_lease()
        code, _, err = self.gate(tid)
        self.assertEqual((code, 'NOT_FINISHED' in err), (3, True))
        self.assertEqual(self.gate('T-099')[0], 2)

    def test_sub_role_and_other_task_are_refused(self):
        tid = self.add_and_lease()
        for fn, args in ((self.gate, (tid,)), (self.worktree, ('add', tid)), (self.worktree, ('list',))):
            code, _, err = fn(*args, role='sub')
            self.assertEqual((code, 'ROLE_FORBIDDEN' in err), (4, True), args)
        for task in ('T-777', tid):  # 역할 변수가 없어도 작업 세션은 메인 명령(관문)을 쓰지 못한다
            code, _, err = self.gate(tid, HFLOW_TASK=task)
            self.assertEqual((code, 'ROLE_FORBIDDEN' in err), (4, True))


class WorktreeCommandTest(CliFlowCase):
    def test_list_remove_keep(self):
        tid = self.add_and_lease()
        self.assertEqual(self.worktree('list')[1].strip(), 'worktree 없음')
        self.worktree('add', tid)
        code, out, _ = self.worktree('list')
        self.assertIn('%s active hflow/%s' % (tid, tid), out)
        self.assertEqual(json.loads(self.worktree('list', '--json')[1])[0]['task_id'], tid)
        self.write('src/wip.py', 'wip\n', cwd=self.wt_root / tid)
        code, _, err = self.worktree('remove', tid)
        self.assertEqual((code, 'DIRTY' in err), (3, True))
        code, out, _ = self.worktree('keep', tid, '--reason', '조사')
        self.assertEqual(code, 0)
        self.assertTrue((self.wt_root / ('%s.kept-1' % tid) / 'src' / 'wip.py').exists())
        self.assertEqual(self.worktree('remove', tid)[0], 3)                     # 활성 worktree가 없다
        self.assertIn('kept', self.worktree('list')[1])

    def test_remove_reports_preserved_documents(self):
        tid = self.add_and_lease()
        self.worktree('add', tid)
        path = self.wt_root / tid
        self.write('.hflow/handoff/%s.md' % tid, '인계\n', cwd=path)
        queue_env = dict(HFLOW_TASK=tid, HFLOW_WORKER='w1', HFLOW_ROOT=str(path))
        code, _, err = self.queue('handoff', tid, '--note', '.hflow/handoff/%s.md' % tid, role='sub', cwd=path, **queue_env)
        self.assertEqual(code, 0, err)
        code, out, err = self.worktree('remove', tid, '--force')
        self.assertEqual(code, 0, err)
        self.assertIn('보존한 문서', out)
        self.assertTrue((self.repo / '.herdr-flow' / 'artifacts' / tid / 'files' / '.hflow' / 'handoff' / ('%s.md' % tid)).is_file())

    def test_not_a_git_repository(self):
        plain = self.tmp / 'plain'
        plain.mkdir()
        code, _, err = self.call(gate_cli.main_worktree, 'list', cwd=plain, env=self.cli_env(HFLOW_DIR=str(self.tmp / 'flow')))
        self.assertEqual((code, 'NOT_GIT' in err), (3, True))


class EntryPointTest(CliFlowCase):
    def test_hflow_script_dispatches_gate_and_worktree(self):
        script = str(support.PLUGIN / 'scripts' / 'hflow.py')
        env = self.cli_env()
        result = subprocess.run([sys.executable, script, 'worktree', 'list'], cwd=str(self.repo), env=env, capture_output=True,
                                text=True, encoding='utf-8')
        self.assertEqual((result.returncode, result.stdout.strip()), (0, 'worktree 없음'), result.stderr)
        result = subprocess.run([sys.executable, script, 'gate', 'T-001'], cwd=str(self.repo), env=env, capture_output=True,
                                text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('NOT_FOUND', result.stderr)
        sub = subprocess.run([sys.executable, script, 'gate', 'T-001'], cwd=str(self.repo), env=self.cli_env('sub'), capture_output=True,
                             text=True, encoding='utf-8')
        self.assertEqual(sub.returncode, 4)


if __name__ == '__main__':
    unittest.main()
