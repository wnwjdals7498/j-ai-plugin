"""병합 관문 보강(검토 hf-r1의 C5·C7·경미 6): 검사한 커밋만 병합, 사용자의 무시 파일 보존, 작업별 관문 잠금, 보고 뒤 훅 차단."""
import os
from pathlib import Path
import unittest

import support  # noqa: F401
import test_guard_runtime as runtime
from test_merge_gate import PASS, FakeRunner, GateCase
from hflow import filelock
from hflow.queue_ops import MAIN, sub_actor

WORKER = 'w-1'


class RepositoryCheckTest(GateCase):
    """M8: 관문은 서브의 커밋과 자기 수집 커밋을 `--no-verify`로 만들 수 있으므로, 병합 전에 저장소의 pre-commit 검사를 돌린다."""
    HOOK = '#!/bin/sh\nif git diff --cached | grep -q "^+.*FORBIDDEN-MARK"; then echo "blocked by repo check"; exit 1; fi\n'

    def install(self, folder, hooks_path=None):
        target = self.repo / folder
        target.mkdir(parents=True, exist_ok=True)
        hook = target / 'pre-commit'
        hook.write_text(self.HOOK, encoding='utf-8', newline='\n')
        hook.chmod(0o755)
        if hooks_path:
            self.git('config', 'core.hooksPath', hooks_path)

    def worktrees(self):
        return self.git('worktree', 'list', '--porcelain').count('hflow-check-')

    def test_a_change_the_repository_check_rejects_is_not_merged(self):
        tid, path = self.started()
        self.work(tid, path, {'src/feature.py': 'key = "FORBIDDEN-MARK"\n'})
        self.install('.git/hooks')  # 서브의 커밋이 훅을 거치지 않은 상황
        old = self.tip()
        result = self.gate().run(tid)
        self.assertEqual((result.outcome, result.error_code), ('FAILED', 'ACCEPTANCE_FAILED'), result.details)
        self.assertIn('blocked by repo check', '\n'.join(result.details))
        self.assertEqual(self.tip(), old)
        self.assertEqual(self.worktrees(), 0)

    def test_a_clean_change_passes_the_check_from_a_relative_hooks_path(self):
        tid, path = self.started()
        self.work(tid, path, {'src/feature.py': 'f = 1\n'})
        self.install('.myhooks', hooks_path='.myhooks')
        self.assertEqual(self.gate().run(tid).outcome, 'DONE')
        self.assertEqual(self.worktrees(), 0)

    def test_the_check_runs_after_a_rebase_on_only_the_tasks_change(self):
        tid, path = self.started()
        self.work(tid, path, {'src/feature.py': 'f = 1\n'})
        self.commit('src/other.py', 'FORBIDDEN-MARK\n', 'already on the branch')
        self.install('.git/hooks')
        self.assertEqual(self.gate().run(tid).outcome, 'DONE')


class PinnedCommitTest(GateCase):
    def assertNotMerged(self, result, code, old):
        self.assertEqual((result.outcome, result.error_code), ('FAILED', code), result.details)
        self.assertEqual(self.tip(), old)
        self.assertEqual(self.git('show', 'main:docs/readme.md'), '문서')

    def test_an_out_of_scope_commit_made_by_the_acceptance_run_is_not_merged(self):
        tid, path = self.started(acceptance='check')
        self.work(tid, path, {'src/feature.py': 'f = 1\n'})
        old = self.tip()
        runner = FakeRunner(PASS, hook=lambda n: self.commit('docs/readme.md', '시험이 고침\n', 'sneak', cwd=path))
        self.assertNotMerged(self.gate(runner).run(tid), 'SCOPE_VIOLATION', old)

    def test_an_in_scope_commit_made_during_verification_is_not_merged_unverified(self):
        tid, path = self.started(acceptance='check')
        self.work(tid, path, {'src/feature.py': 'f = 1\n'})
        old = self.tip()
        runner = FakeRunner(PASS, hook=lambda n: self.commit('src/late.py', 'late\n', 'late', cwd=path))
        self.assertNotMerged(self.gate(runner).run(tid), 'TOOL_ERROR', old)

    def test_a_commit_made_during_the_reverification_after_rebase_is_not_merged(self):
        tid, path = self.started(acceptance='check')
        self.work(tid, path, {'src/feature.py': 'f = 1\n'})
        self.commit('src/other.py', 'o\n', 'someone else')
        old = self.tip()

        def hook(count):
            if count == 2:
                self.commit('docs/readme.md', '재검증 중 커밋\n', 'sneak', cwd=path)
        self.assertNotMerged(self.gate(FakeRunner(PASS, hook=hook)).run(tid), 'SCOPE_VIOLATION', old)

    def test_switching_the_worktree_branch_during_verification_is_not_merged(self):
        tid, path = self.started(acceptance='check')
        self.work(tid, path, {'src/feature.py': 'f = 1\n'})
        old = self.tip()
        runner = FakeRunner(PASS, hook=lambda n: self.git('checkout', '-q', '-b', 'other', cwd=path))
        self.assertNotMerged(self.gate(runner).run(tid), 'TOOL_ERROR', old)

    def test_two_gates_on_the_same_task_do_not_run_together(self):
        tid, path = self.started()
        self.work(tid, path, {'src/x.py': 'x\n'})
        with filelock.locked(self.repo / '.herdr-flow' / ('gate-%s.lock' % tid), timeout=1):
            result = self.gate().run(tid)
        self.assertEqual((result.outcome, result.reason, result.status), ('DEFERRED', 'GATE_BUSY', 'IN_PROGRESS'))
        self.assertEqual(self.gate().run(tid).outcome, 'DONE')


class IgnoredUserFilesTest(GateCase):
    """git에 없는 사용자 파일은 병합이 지우면 되살릴 수 없다."""

    def prepare(self, ignore, user_files, task_files, scope):
        self.commit('.gitignore', ignore, 'ignore')
        for rel, text in user_files.items():
            self.write(rel, text)
        tid, path = self.started(scope=scope)
        for rel, text in task_files.items():
            self.write(rel, text, cwd=path)
        self.git('add', '-f', '--', *task_files, cwd=path)
        self.git('commit', '-q', '-m', '작업', cwd=path)
        self.finish(tid, outputs=list(task_files))
        old = self.tip()
        return self.gate().run(tid), old

    def assertKept(self, result, old, rel, text):
        self.assertTrue((self.repo / rel).is_file(), rel)
        self.assertEqual((self.repo / rel).read_text(encoding='utf-8'), text)
        self.assertEqual((result.outcome, result.reason), ('DEFERRED', 'INTEGRATION_DIRTY'), result.details)
        self.assertEqual(self.tip(), old)

    def test_an_ignored_file_where_the_task_needs_a_folder_is_kept(self):
        result, old = self.prepare('notes\n', {'notes': '내 자료\n'}, {'notes/x.txt': 'n\n'}, ['src/**', 'notes/**'])
        self.assertKept(result, old, 'notes', '내 자료\n')

    def test_an_ignored_file_deeper_in_the_path_is_kept(self):
        result, old = self.prepare('cache\n', {'src/cache': '내 자료\n'}, {'src/cache/a/b.txt': 'n\n'}, 'src/**')
        self.assertKept(result, old, 'src/cache', '내 자료\n')

    def test_an_ignored_folder_where_the_task_adds_a_file_is_kept(self):
        result, old = self.prepare('src/data/\n', {'src/data/keep.db': '내 자료\n'}, {'src/data': 'n\n'}, 'src/**')
        self.assertKept(result, old, 'src/data/keep.db', '내 자료\n')

    def test_an_ignored_file_that_differs_only_in_case_is_never_overwritten(self):
        result, old = self.prepare('src/local.cfg\n', {'src/local.cfg': '내 설정\n'}, {'src/Local.cfg': 'from sub\n'}, 'src/**')
        self.assertEqual((self.repo / 'src' / 'local.cfg').read_text(encoding='utf-8'), '내 설정\n')
        if os.path.exists(str(self.repo / 'src' / 'LOCAL.CFG')):  # 대소문자를 구분하지 않는 파일시스템
            self.assertEqual((result.outcome, result.reason), ('DEFERRED', 'INTEGRATION_DIRTY'))

    def test_a_tracked_file_renamed_only_in_case_still_merges(self):
        self.commit('src/Name.py', 'n\n', 'name')
        tid, path = self.started()
        self.git('mv', '-f', 'src/Name.py', 'src/name.py', cwd=path)
        self.git('commit', '-q', '-m', 'case', cwd=path)
        self.finish(tid)
        self.assertEqual(self.gate().run(tid).outcome, 'DONE')

    def test_a_tracked_file_may_become_a_folder(self):
        self.commit('src/mod', 'm\n', 'mod')
        tid, path = self.started()
        self.git('rm', '-q', 'src/mod', cwd=path)
        self.write('src/mod/__init__.py', 'm\n', cwd=path)
        self.git('add', '-A', cwd=path)
        self.git('commit', '-q', '-m', 'package', cwd=path)
        self.finish(tid)
        result = self.gate().run(tid)
        self.assertEqual(result.outcome, 'DONE', result.details)


class ReportedSessionTest(runtime.GuardRuntimeBase):
    """종료 보고(finish 등) 뒤에는 관문이 검증하는 동안 서브가 아무것도 바꾸지 못한다."""

    def test_every_tool_call_is_blocked_after_finish(self):
        self.queue.finish(runtime.TASK, summary='done', actor=sub_actor(runtime.TASK), worker=WORKER)
        for tool, tool_input in (('Read', {'file_path': '{WT}/src/a.py'}), ('Write', {'file_path': '{WT}/src/n.py', 'content': 'x'}),
                                 ('Bash', {'command': 'git status'}), ('Bash', {'command': 'git push'})):
            out = self.run_hook(self.payload(tool, **tool_input))
            self.assertEqual(out.code, 2, (tool, tool_input))
            self.assertIn('종료 보고', out.stderr)
        self.assertEqual(self.queue.task(runtime.TASK)['status'], 'IN_PROGRESS')  # 거부 목록에 걸려도 보고를 뒤집지 않는다

    def test_a_permit_wait_that_ends_after_finish_does_not_allow(self):
        def grant_then_finish():
            row = self.queue.conn.execute("SELECT req_id FROM permission_requests WHERE status='OPEN'").fetchone()
            self.queue.permit(row['req_id'], scope=['pytest'], once=True, actor=MAIN)
            self.queue.finish(runtime.TASK, summary='done', actor=sub_actor(runtime.TASK), worker=WORKER)
        self.time.at(1, grant_then_finish)
        out = self.run_hook(self.payload(command='pytest'))
        self.assertEqual(out.code, 2, out.stdout)


if __name__ == '__main__':
    unittest.main()
