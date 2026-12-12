"""병합 관문(설계서 7장): 정상 병합, 범위 위반(미커밋·미추적 포함), acceptance, rebase, 충돌, 원본 폴더 보호, RESEARCH 예외."""
import os
from pathlib import Path
import sys
import threading
import unittest

import gsupport
import support  # noqa: F401
from gsupport import RepoCase
from hflow import filelock
from hflow.merge_gate import AcceptanceResult, MergeGate, default_runner
from hflow.queue_daemon import DaemonQueue
from hflow.queue_ops import TransitionError
from hflow.worktree import Worktrees


class FakeRunner:
    """acceptance 실행기 대역. 호출을 기록하고 정해 둔 결과를 돌려준다."""

    def __init__(self, *results, hook=None):
        self.results = list(results)
        self.hook = hook
        self.calls = []

    def __call__(self, command, cwd, timeout):
        self.calls.append({'command': command, 'cwd': str(cwd), 'timeout': timeout,
                           'files': sorted(p.relative_to(cwd).as_posix() for p in Path(cwd).rglob('*') if p.is_file() and '.git' not in p.parts)})
        if self.hook:
            self.hook(len(self.calls))
        if self.results:
            item = self.results.pop(0) if len(self.results) > 1 else self.results[0]
            return item
        return AcceptanceResult(0, 'ok', False)


PASS = AcceptanceResult(0, '통과', False)
FAIL = AcceptanceResult(1, 'AssertionError: 기대와 다름', False)


class GateCase(RepoCase):
    def gate(self, runner=None, queue=None):
        return MergeGate(queue or self.q, runner=runner or FakeRunner(PASS))

    def work(self, tid, path, files, message='작업', commit=True, outputs=None):
        for rel, text in files.items():
            self.write(rel, text, cwd=path)
        if commit:
            self.git('add', '-A', cwd=path)
            self.git('commit', '-q', '-m', message, cwd=path)
        self.finish(tid, outputs=list(files) if outputs is None else outputs)

    def run_task(self, files=None, runner=None, commit=True, started=None, **task_kwargs):
        tid, path = started or self.started(**task_kwargs)
        self.work(tid, path, files or {'src/feature.py': 'f = 1\n'}, commit=commit)
        return tid, path, self.gate(runner).run(tid)

    def retry(self, tid):
        """실패 뒤 백오프를 건너뛰고 새 worktree에서 다시 시작한다."""
        self.q.conn.execute('UPDATE tasks SET next_attempt_at = NULL WHERE task_id = ?', (tid,))
        self.q.settle_retryable()
        self.lease(tid, 'w2')
        return Path(Worktrees(self.q).add(tid)['path'])

    def types(self, tid):
        return [e['type'] for e in self.q.events(tid)]


class NormalMergeTest(GateCase):
    def test_clean_work_is_merged_fast_forward_and_marked_done(self):
        old = self.tip()
        runner = FakeRunner(PASS)
        tid, path, result = self.run_task(runner=runner, acceptance='make test')
        self.assertEqual((result.outcome, result.status, result.acceptance), ('DONE', 'DONE', 'passed'))
        self.assertEqual(self.q.task(tid)['status'], 'DONE')
        self.assertNotEqual(self.tip(), old)
        self.assertEqual(self.git('rev-parse', 'main^'), old)                        # fast-forward: 병합 커밋 없음
        self.assertEqual(self.git('log', '--merges', '--format=%H', old + '..main'), '')
        self.assertEqual(result.commit, self.tip())
        self.assertEqual(result.outputs, ['src/feature.py'])
        self.assertEqual(self.q.task(tid)['outputs'], ['src/feature.py'])
        self.assertEqual([c['command'] for c in runner.calls], ['make test'])
        self.assertEqual(Path(runner.calls[0]['cwd']), path)                         # acceptance는 worktree에서 돈다
        self.assertFalse(path.exists())                                              # 5단계: worktree 정리
        self.assertEqual(self.git('branch', '--list', 'hflow/*'), '')
        self.assertEqual(result.cleanup, 'removed')

    def test_original_folder_working_tree_is_updated_when_it_holds_the_integration_branch(self):
        self.run_task(files={'src/feature.py': 'f = 1\n'})
        self.assertEqual((self.repo / 'src' / 'feature.py').read_text(encoding='utf-8'), 'f = 1\n')
        self.assertEqual(self.git('status', '--porcelain', '--', 'src'), '')

    def test_no_acceptance_command_means_nothing_to_run(self):
        runner = FakeRunner(PASS)
        _, _, result = self.run_task(runner=runner)
        self.assertEqual((result.outcome, result.acceptance, runner.calls), ('DONE', 'none', []))

    def test_wrong_reported_outputs_are_corrected_to_the_real_diff_and_recorded(self):
        tid, path = self.started()
        self.write('src/a.py', 'a\n', cwd=path)
        self.write('src/b.py', 'b\n', cwd=path)
        self.git('add', '-A', cwd=path)
        self.git('commit', '-q', '-m', 'ab', cwd=path)
        self.finish(tid, outputs=['src/a.py', 'src/ghost.py'])
        result = self.gate().run(tid)
        self.assertEqual((result.outcome, result.outputs, result.outputs_corrected), ('DONE', ['src/a.py', 'src/b.py'], True))
        self.assertEqual(self.q.task(tid)['outputs'], ['src/a.py', 'src/b.py'])
        event = [e for e in self.q.events(tid) if e['type'] == 'outputs_corrected'][0]
        self.assertEqual(event['payload'], {'reported': ['src/a.py', 'src/ghost.py'], 'actual': ['src/a.py', 'src/b.py']})

    def test_matching_outputs_are_not_reported_as_corrected(self):
        tid, path, result = self.run_task()
        self.assertFalse(result.outputs_corrected)
        self.assertNotIn('outputs_corrected', self.types(tid))

    def test_unblocked_dependents_are_reported(self):
        a, path = self.started(scope='src/**')
        b = self.new_task(scope='docs/**', deps=[a])
        self.work(a, path, {'src/x.py': 'x\n'})
        result = self.gate().run(a)
        self.assertEqual(result.unblocked, [b])

    def test_empty_diff_is_merged_as_a_noop(self):
        tid, path = self.started(type='VERIFY')
        self.finish(tid, outputs=[])
        old = self.tip()
        result = self.gate().run(tid)
        self.assertEqual((result.outcome, result.outputs, self.tip()), ('DONE', [], old))

    def test_gate_log_lives_in_the_queue_folder(self):
        tid, _, result = self.run_task()
        self.assertEqual(result.log, '@flow/artifacts/%s/gate-1.log' % tid)
        self.assertTrue((self.repo / '.herdr-flow' / 'artifacts' / tid / 'gate-1.log').is_file())

    def test_only_finished_tasks_are_accepted(self):
        tid, path = self.started()
        with self.assertRaises(TransitionError) as ctx:
            self.gate().run(tid)
        self.assertEqual(ctx.exception.code, 'NOT_FINISHED')
        other = self.new_task(scope='docs/**')
        with self.assertRaises(TransitionError) as ctx:
            self.gate().run(other)
        self.assertEqual(ctx.exception.code, 'NOT_IN_PROGRESS')

    def test_missing_worktree_or_wrong_branch_is_a_retryable_tool_error(self):
        tid, path = self.started()
        self.work(tid, path, {'src/x.py': 'x\n'})
        self.git('checkout', '-q', '--detach', cwd=path)
        result = self.gate().run(tid)
        self.assertEqual((result.outcome, result.error_code, result.status), ('FAILED', 'TOOL_ERROR', 'FAILED_RETRYABLE'))
        tid2, path2 = self.started(scope='docs/**')
        self.finish(tid2)
        Worktrees(self.q).remove(tid2, force=True)
        self.assertEqual(self.gate().run(tid2).error_code, 'TOOL_ERROR')


class ScopeTest(GateCase):
    def violation(self, setup, **task_kwargs):
        tid, path = self.started(**task_kwargs)
        setup(path)
        self.finish(tid, outputs=['src/ok.py'])
        return tid, path, self.gate().run(tid)

    def assertViolation(self, result, tid, *paths):
        self.assertEqual((result.outcome, result.error_code, result.status), ('FAILED', 'SCOPE_VIOLATION', 'FAILED_RETRYABLE'))
        text = (self.repo / '.herdr-flow' / 'artifacts' / tid / 'gate-1.log').read_text(encoding='utf-8')
        for path in paths:
            self.assertIn(path, text)
        self.assertEqual(self.tip(), self._old)                       # 통합 브랜치는 그대로
        self.assertEqual(self.q.task(tid)['detail_log'], '@flow/artifacts/%s/gate-1.log' % tid)

    def setUp(self):
        super().setUp()
        self._old = self.tip()

    def test_committed_out_of_scope_change_is_a_violation(self):
        def setup(path):
            self.commit('src/ok.py', 'ok\n', 'ok', cwd=path)
            self.commit('docs/readme.md', '고침\n', 'oops', cwd=path)
        tid, _, result = self.violation(setup)
        self.assertViolation(result, tid, 'docs/readme.md')
        self.assertNotIn('src/ok.py', (self.repo / '.herdr-flow' / 'artifacts' / tid / 'gate-1.log').read_text(encoding='utf-8').split('범위 밖')[1])

    def test_untracked_out_of_scope_file_is_a_violation(self):
        tid, _, result = self.violation(lambda p: (self.write('src/ok.py', 'ok\n', cwd=p), self.write('secrets/key.txt', 'k\n', cwd=p)))
        self.assertViolation(result, tid, 'secrets/key.txt')

    def test_uncommitted_modification_of_a_tracked_out_of_scope_file_is_a_violation(self):
        tid, _, result = self.violation(lambda p: self.write('docs/readme.md', '몰래 고침\n', cwd=p))
        self.assertViolation(result, tid, 'docs/readme.md')

    def test_uncommitted_deletion_of_a_tracked_out_of_scope_file_is_a_violation(self):
        tid, _, result = self.violation(lambda p: os.remove(str(p / 'docs' / 'readme.md')))
        self.assertViolation(result, tid, 'docs/readme.md')

    def test_staged_out_of_scope_file_is_a_violation(self):
        def setup(path):
            self.write('docs/new.md', 'n\n', cwd=path)
            self.git('add', 'docs/new.md', cwd=path)
        tid, _, result = self.violation(setup)
        self.assertViolation(result, tid, 'docs/new.md')

    def test_rename_checks_both_the_old_and_the_new_path(self):
        def setup(path):
            self.git('mv', 'docs/readme.md', 'src/readme.md', cwd=path)           # 새 경로는 범위 안, 옛 경로는 범위 밖
            self.git('commit', '-q', '-m', 'mv', cwd=path)
        tid, _, result = self.violation(setup)
        self.assertViolation(result, tid, 'docs/readme.md')

    def test_rename_into_the_scope_from_outside_uncommitted_is_caught_too(self):
        def setup(path):
            self.git('mv', 'docs/readme.md', 'src/readme.md', cwd=path)
        tid, _, result = self.violation(setup)
        self.assertViolation(result, tid, 'docs/readme.md')

    def test_committed_delete_outside_the_scope_is_a_violation(self):
        def setup(path):
            self.git('rm', '-q', 'docs/readme.md', cwd=path)
            self.git('commit', '-q', '-m', 'rm', cwd=path)
        tid, _, result = self.violation(setup)
        self.assertViolation(result, tid, 'docs/readme.md')

    def test_a_change_made_and_reverted_in_history_still_counts(self):
        def setup(path):
            self.commit('docs/tmp.md', 'temp\n', 'add', cwd=path)
            self.git('rm', '-q', 'docs/tmp.md', cwd=path)
            self.git('commit', '-q', '-m', 'revert', cwd=path)
        tid, _, result = self.violation(setup)
        self.assertViolation(result, tid, 'docs/tmp.md')

    def test_changes_hidden_with_assume_unchanged_are_still_found(self):
        def setup(path):
            self.git('update-index', '--assume-unchanged', 'docs/readme.md', cwd=path)
            self.write('docs/readme.md', '숨긴 변경\n', cwd=path)
            self.git('update-index', '--skip-worktree', 'src/app.py', cwd=path)
            self.write('src/app.py', 'print("hidden")\n', cwd=path)
        tid, _, result = self.violation(setup)
        self.assertViolation(result, tid, 'docs/readme.md')

    def test_first_violation_retries_and_the_second_is_fatal(self):
        tid, path, first = self.run_task(files={'docs/other.md': 'x\n'})
        self.assertEqual((first.error_code, first.status, first.retryable), ('SCOPE_VIOLATION', 'FAILED_RETRYABLE', True))
        path = self.retry(tid)
        self.assertEqual(self.q.task(tid)['status'], 'IN_PROGRESS')
        self.work(tid, path, {'docs/other.md': 'again\n'})
        second = self.gate().run(tid)
        self.assertEqual((second.error_code, second.status, second.retryable), ('SCOPE_VIOLATION', 'FAILED_FATAL', False))
        self.assertEqual(self.tip(), self._old)

    def test_in_scope_uncommitted_and_untracked_work_is_collected_and_merged(self):
        tid, path = self.started()
        self.write('src/app.py', 'print("v2")\n', cwd=path)       # 추적 파일 수정(미커밋)
        self.write('src/new_dir/mod.py', 'm = 1\n', cwd=path)    # 미추적
        self.finish(tid, outputs=['src/app.py', 'src/new_dir/mod.py'])
        result = self.gate().run(tid)
        self.assertEqual((result.outcome, result.outputs), ('DONE', ['src/app.py', 'src/new_dir/mod.py']))
        self.assertEqual((self.repo / 'src' / 'new_dir' / 'mod.py').read_text(encoding='utf-8'), 'm = 1\n')
        self.assertEqual(self.git('show', 'main:src/app.py'), 'print("v2")')

    def test_collecting_uncommitted_work_ignores_hooks_installed_in_the_repo(self):
        # prepare-commit-msg는 --no-verify로도 돈다: 수집 커밋이 훅 폴더 자체를 끄는지 본다(pre-commit은 병합 전 검사에서 돌린다)
        hook = self.repo / '.git' / 'hooks' / 'prepare-commit-msg'
        hook.write_text('#!/bin/sh\nexit 1\n', encoding='utf-8', newline='\n')
        os.chmod(str(hook), 0o755)
        tid, path = self.started()
        self.write('src/x.py', 'x\n', cwd=path)
        self.finish(tid, outputs=['src/x.py'])
        self.assertEqual(self.gate().run(tid).outcome, 'DONE')

    def test_reported_documents_outside_the_scope_are_preserved_not_counted_and_not_merged(self):
        tid, path = self.started()
        self.write('src/x.py', 'x\n', cwd=path)
        self.write('logs/%s.md' % tid, '작업 로그\n', cwd=path)
        self.write('decisions/%s.md' % tid, '결정 문서\n', cwd=path)
        self.q.conn.execute('UPDATE tasks SET detail_log = ?, decision_doc = ? WHERE task_id = ?',
                            ('logs/%s.md' % tid, 'decisions/%s.md' % tid, tid))
        self.finish(tid, outputs=['src/x.py'])
        runner = FakeRunner(PASS)
        self.q.conn.execute("UPDATE tasks SET acceptance = 'check' WHERE task_id = ?", (tid,))
        result = self.gate(runner).run(tid)
        self.assertEqual((result.outcome, result.outputs), ('DONE', ['src/x.py']))
        saved = self.repo / '.herdr-flow' / 'artifacts' / tid / 'files'
        self.assertEqual((saved / 'logs' / ('%s.md' % tid)).read_text(encoding='utf-8'), '작업 로그\n')
        self.assertEqual((saved / 'decisions' / ('%s.md' % tid)).read_text(encoding='utf-8'), '결정 문서\n')
        self.assertFalse((self.repo / 'logs').exists())
        self.assertNotIn('logs/%s.md' % tid, runner.calls[0]['files'])      # acceptance가 보기 전에 치웠다
        self.assertEqual(self.git('ls-files', 'logs', 'decisions'), '')

    def test_the_copied_spec_is_not_a_violation(self):
        tid, path = self.started()                       # 명세는 원본에만 있어 .hflow/spec으로 복사됐다
        self.assertTrue((path / '.hflow' / 'spec' / self.q.task(tid)['spec_path']).exists())
        self.work(tid, path, {'src/x.py': 'x\n'})          # work()가 git add -A를 한다
        self.assertEqual(self.gate().run(tid).outcome, 'DONE')
        self.assertEqual(self.git('ls-files', 'specs'), '')
        self.assertEqual(self.git('ls-files', '.hflow'), '')

    def test_a_document_that_is_tracked_and_modified_out_of_scope_is_still_a_violation(self):
        tid, path = self.started(commit_spec=True)
        spec = self.q.task(tid)['spec_path']
        self.write(spec, '명세를 몰래 고침\n', cwd=path)
        self.finish(tid)
        result = self.gate().run(tid)
        self.assertEqual(result.error_code, 'SCOPE_VIOLATION')


class AcceptanceTest(GateCase):
    def test_failure_is_acceptance_failed_with_output_in_the_log(self):
        old = self.tip()
        tid, _, result = self.run_task(runner=FakeRunner(FAIL), acceptance='pytest -q')
        self.assertEqual((result.outcome, result.error_code, result.status, result.acceptance),
                         ('FAILED', 'ACCEPTANCE_FAILED', 'FAILED_RETRYABLE', 'failed'))
        self.assertEqual(self.tip(), old)
        log = (self.repo / '.herdr-flow' / 'artifacts' / tid / 'gate-1.log').read_text(encoding='utf-8')
        self.assertIn('AssertionError: 기대와 다름', log)
        self.assertIn('종료 코드 1', log)

    def test_second_consecutive_failure_is_fatal(self):
        tid, path, first = self.run_task(runner=FakeRunner(FAIL), acceptance='pytest -q')
        self.assertEqual(first.status, 'FAILED_RETRYABLE')
        path = self.retry(tid)
        self.work(tid, path, {'src/feature.py': 'f = 2\n'})
        second = self.gate(FakeRunner(FAIL)).run(tid)
        self.assertEqual((second.error_code, second.status), ('ACCEPTANCE_FAILED', 'FAILED_FATAL'))

    def test_timeout_is_an_acceptance_failure(self):
        tid, _, result = self.run_task(runner=FakeRunner(AcceptanceResult(None, '느림', True)), acceptance='sleep')
        self.assertEqual((result.error_code, result.summary), ('ACCEPTANCE_FAILED', '검증 시간 초과(900초)'))

    def test_runner_receives_the_configured_timeout(self):
        queue = self.open_queue(HFLOW_ACCEPTANCE_TIMEOUT='7')
        runner = FakeRunner(PASS)
        tid, path = self.started(acceptance='x')
        self.work(tid, path, {'src/a.py': 'a\n'})
        self.gate(runner, queue=queue).run(tid)
        self.assertEqual(runner.calls[0]['timeout'], 7)

    def test_runner_errors_are_tool_errors(self):
        def broken(command, cwd, timeout):
            raise OSError('컨테이너를 띄울 수 없다')
        tid, _, result = self.run_task(runner=broken, acceptance='x')
        self.assertEqual((result.error_code, result.status), ('TOOL_ERROR', 'FAILED_RETRYABLE'))

    def test_the_default_runner_runs_a_real_command_and_kills_it_on_timeout(self):
        python = '"%s"' % sys.executable
        ok = default_runner('%s -c "import sys; sys.exit(0)"' % python, self.tmp, 30)
        bad = default_runner('%s -c "import sys; print(\'boom\'); sys.exit(3)"' % python, self.tmp, 30)
        self.assertEqual((ok.returncode, ok.timed_out), (0, False))
        self.assertEqual((bad.returncode, bad.timed_out), (3, False))
        self.assertIn('boom', bad.output)
        slow = default_runner('%s -c "import time; time.sleep(60)"' % python, self.tmp, 1)
        self.assertTrue(slow.timed_out)

    def test_the_default_runner_hides_session_variables_from_the_command(self):
        os.environ['HFLOW_TASK'] = 'T-777'
        self.addCleanup(os.environ.pop, 'HFLOW_TASK', None)
        result = default_runner('"%s" -c "import os; print(os.environ.get(\'HFLOW_TASK\', \'absent\'))"' % sys.executable, self.tmp, 30)
        self.assertIn('absent', result.output)


class IntegrationTest(GateCase):
    def test_commits_on_the_integration_branch_since_the_start_are_rebased_onto_and_reverified(self):
        tid, path = self.started(acceptance='check')
        self.work(tid, path, {'src/feature.py': 'f = 1\n'})
        self.commit('docs/more.md', '다른 사람의 작업\n', 'someone else')
        runner = FakeRunner(PASS)
        result = self.gate(runner).run(tid)
        self.assertEqual((result.outcome, result.status), ('DONE', 'DONE'))
        self.assertEqual(len(runner.calls), 2)                              # 처음 한 번, rebase 뒤 재검증 한 번
        self.assertIn('docs/more.md', runner.calls[1]['files'])             # 재검증은 통합 브랜치 최신 위에서 돈다
        self.assertEqual(self.git('show', 'main:docs/more.md'), '다른 사람의 작업')
        self.assertEqual(self.git('show', 'main:src/feature.py'), 'f = 1')
        self.assertEqual(self.git('log', '--merges', '--format=%H'), '')
        self.assertEqual(self.git('log', '--format=%s', '-2').split('\n'), ['작업', 'someone else'])

    def test_no_rebase_and_no_second_run_when_the_branch_did_not_move(self):
        runner = FakeRunner(PASS)
        self.run_task(runner=runner, acceptance='check')
        self.assertEqual(len(runner.calls), 1)

    def test_conflicting_integration_change_is_merge_conflict_and_leaves_no_rebase_behind(self):
        tid, path = self.started()
        self.work(tid, path, {'src/app.py': 'print("task")\n'})
        self.commit('src/app.py', 'print("someone")\n', 'conflicting change')
        tip = self.tip()
        result = self.gate().run(tid)
        self.assertEqual((result.outcome, result.error_code, result.status), ('FAILED', 'MERGE_CONFLICT', 'FAILED_RETRYABLE'))
        self.assertEqual(self.tip(), tip)
        self.assertEqual(self.git('status', '--porcelain', cwd=path), '')
        self.assertFalse((Path(self.git('rev-parse', '--absolute-git-dir', cwd=path)) / 'rebase-merge').exists())
        self.assertIn('src/app.py', (self.repo / '.herdr-flow' / 'artifacts' / tid / 'gate-1.log').read_text(encoding='utf-8'))
        self.assertEqual(self.git('show', 'main:src/app.py'), 'print("someone")')

    def test_integration_branch_moving_during_verification_is_followed(self):
        moved = []

        def hook(count):
            if count == 1:
                moved.append(self.commit('docs/late.md', '늦게 들어온 커밋\n', 'late'))
        runner = FakeRunner(PASS, hook=hook)
        tid, _, result = self.run_task(runner=runner, acceptance='check')
        self.assertEqual((result.outcome, len(runner.calls)), ('DONE', 2))
        self.assertEqual(self.git('show', 'main:docs/late.md'), '늦게 들어온 커밋')
        self.git('merge-base', '--is-ancestor', moved[0], 'main')

    def test_a_branch_that_never_stops_moving_gives_up_as_merge_conflict(self):
        queue = self.open_queue(HFLOW_MERGE_ROUNDS='2')
        runner = FakeRunner(PASS, hook=lambda count: self.commit('docs/n%d.md' % count, 'n\n', 'n%d' % count))
        tid, path = self.started(acceptance='check')
        self.work(tid, path, {'src/x.py': 'x\n'})
        result = self.gate(runner, queue=queue).run(tid)
        self.assertEqual((result.outcome, result.error_code), ('FAILED', 'MERGE_CONFLICT'))

    def test_a_crash_after_the_merge_is_resumed_without_losing_outputs(self):
        tid, path = self.started()
        self.work(tid, path, {'src/x.py': 'x\n', 'src/y.py': 'y\n'})
        real = self.q.mark_done

        def crash(*args, **kwargs):
            raise RuntimeError('죽음')
        self.q.mark_done = crash
        with self.assertRaises(RuntimeError):
            self.gate().run(tid)
        self.q.mark_done = real
        self.assertEqual(self.q.task(tid)['status'], 'IN_PROGRESS')
        merged = self.tip()
        result = self.gate().run(tid)
        self.assertEqual((result.outcome, result.outputs, result.commit), ('DONE', ['src/x.py', 'src/y.py'], merged))
        self.assertEqual(self.tip(), merged)

    def test_second_gate_waits_for_the_merge_lock_and_defers_when_it_times_out(self):
        queue = self.open_queue(HFLOW_MERGE_LOCK_TIMEOUT='1')
        tid, path = self.started()
        self.work(tid, path, {'src/x.py': 'x\n'})
        old = self.tip()
        with filelock.locked(self.repo / '.herdr-flow' / 'merge.lock', timeout=5):
            result = self.gate(queue=queue).run(tid)
        self.assertEqual((result.outcome, result.reason, result.status), ('DEFERRED', 'LOCK_BUSY', 'IN_PROGRESS'))
        self.assertEqual((self.tip(), self.q.task(tid)['status']), (old, 'IN_PROGRESS'))
        self.assertIn('gate_deferred', self.types(tid))
        self.assertEqual(self.gate().run(tid).outcome, 'DONE')            # 잠금이 풀린 뒤 같은 호출로 이어진다

    def test_two_gates_in_parallel_merge_one_at_a_time_and_both_land(self):
        a, pa = self.started(scope='src/**')
        b, pb = self.started(scope='docs/**')
        self.work(a, pa, {'src/a.py': 'a\n'})
        self.work(b, pb, {'docs/b.md': 'b\n'})
        results, errors = {}, []

        def go(tid):
            queue = DaemonQueue.open(cwd=self.repo, env=self.env)       # 스레드마다 자기 연결을 연다
            try:
                results[tid] = MergeGate(queue, runner=FakeRunner(PASS)).run(tid)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                queue.close()
        threads = [threading.Thread(target=go, args=(t,)) for t in (a, b)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(120)
        self.assertEqual(errors, [])
        self.assertEqual({k: v.outcome for k, v in results.items()}, {a: 'DONE', b: 'DONE'})
        self.assertEqual(self.git('show', 'main:src/a.py'), 'a')
        self.assertEqual(self.git('show', 'main:docs/b.md'), 'b')
        self.assertEqual(self.git('log', '--merges', '--format=%H'), '')


class OriginalFolderTest(GateCase):
    def test_unrelated_uncommitted_and_untracked_files_of_the_user_survive(self):
        self.write('notes.txt', '내 메모\n')
        self.git('add', 'notes.txt')
        self.git('commit', '-q', '-m', 'notes')
        self.write('notes.txt', '내 메모를 고치는 중\n')               # 추적 파일의 미커밋 수정
        self.write('scratch/draft.md', '초안\n')                      # 미추적
        self.write('docs/readme.md', '문서를 고치는 중\n')             # 범위 밖이지만 이번 병합과 안 겹침
        tid, path, result = self.run_task(files={'src/feature.py': 'f = 1\n'})
        self.assertEqual(result.outcome, 'DONE')
        self.assertEqual((self.repo / 'notes.txt').read_text(encoding='utf-8'), '내 메모를 고치는 중\n')
        self.assertEqual((self.repo / 'scratch' / 'draft.md').read_text(encoding='utf-8'), '초안\n')
        self.assertEqual((self.repo / 'docs' / 'readme.md').read_text(encoding='utf-8'), '문서를 고치는 중\n')
        self.assertEqual((self.repo / 'src' / 'feature.py').read_text(encoding='utf-8'), 'f = 1\n')
        status = self.git('status', '--porcelain')
        self.assertIn('notes.txt', status)
        self.assertIn('scratch/', status)

    def test_staged_changes_of_the_user_survive_too(self):
        self.write('mine.txt', '스테이징한 내 파일\n')
        self.git('add', 'mine.txt')
        self.run_task()
        self.assertEqual(self.git('diff', '--cached', '--name-only'), 'mine.txt')

    def test_overlapping_uncommitted_change_defers_and_nothing_is_touched(self):
        self.write('src/app.py', 'print("내가 고치는 중")\n')
        old = self.tip()
        tid, path, result = self.run_task(files={'src/app.py': 'print("task")\n'})
        self.assertEqual((result.outcome, result.reason, result.status), ('DEFERRED', 'INTEGRATION_DIRTY', 'IN_PROGRESS'))
        self.assertIn('src/app.py', result.summary)
        self.assertEqual(self.tip(), old)
        self.assertEqual((self.repo / 'src' / 'app.py').read_text(encoding='utf-8'), 'print("내가 고치는 중")\n')
        self.assertEqual((self.q.task(tid)['status'], self.q.task(tid)['report_kind']), ('IN_PROGRESS', 'FINISH'))
        self.assertTrue(path.is_dir())
        self.assertIn('gate_deferred', self.types(tid))
        # 사용자가 정리하면 같은 호출로 이어진다
        self.git('checkout', '--', 'src/app.py')
        again = self.gate().run(tid)
        self.assertEqual(again.outcome, 'DONE')
        self.assertEqual((self.repo / 'src' / 'app.py').read_text(encoding='utf-8'), 'print("task")\n')

    def test_untracked_user_file_where_the_task_adds_a_file_defers(self):
        self.write('src/feature.py', '내 파일\n')
        tid, path, result = self.run_task(files={'src/feature.py': 'f = 1\n'})
        self.assertEqual((result.outcome, result.reason), ('DEFERRED', 'INTEGRATION_DIRTY'))
        self.assertEqual((self.repo / 'src' / 'feature.py').read_text(encoding='utf-8'), '내 파일\n')

    def test_untracked_user_directory_blocking_a_new_file_defers(self):
        self.write('src/feature.py/inner.txt', '디렉터리\n')
        tid, path, result = self.run_task(files={'src/feature.py': 'f = 1\n'})
        self.assertEqual((result.outcome, result.reason), ('DEFERRED', 'INTEGRATION_DIRTY'))

    def test_ignored_user_file_that_the_task_would_overwrite_defers(self):
        self.write('.gitignore', 'src/local.cfg\n')
        self.git('add', '.gitignore')
        self.git('commit', '-q', '-m', 'ignore')
        self.write('src/local.cfg', '내 설정\n')
        tid, path = self.started()
        self.write('src/local.cfg', '작업이 넣은 파일\n', cwd=path)
        self.git('add', '-f', 'src/local.cfg', cwd=path)
        self.git('commit', '-q', '-m', 'force add', cwd=path)
        self.finish(tid, outputs=['src/local.cfg'])
        result = self.gate().run(tid)
        self.assertEqual((result.outcome, result.reason), ('DEFERRED', 'INTEGRATION_DIRTY'))
        self.assertEqual((self.repo / 'src' / 'local.cfg').read_text(encoding='utf-8'), '내 설정\n')

    def test_a_stopped_merge_in_the_original_folder_defers(self):
        (self.repo / '.git' / 'MERGE_HEAD').write_text(self.tip() + '\n', encoding='utf-8')
        tid, path, result = self.run_task()
        self.assertEqual((result.outcome, result.reason), ('DEFERRED', 'INTEGRATION_BUSY'))

    def test_when_the_integration_branch_is_not_checked_out_only_the_ref_moves(self):
        self.git('checkout', '-q', '-b', 'topic')
        self.write('scratch.txt', '다른 브랜치의 미추적 파일\n')
        main_before = self.tip('main')
        topic_before = self.tip('topic')
        tid, path, result = self.run_task()
        self.assertEqual(result.outcome, 'DONE')
        self.assertNotEqual(self.tip('main'), main_before)
        self.assertEqual(self.tip('topic'), topic_before)
        self.assertEqual(self.git('symbolic-ref', '--short', 'HEAD'), 'topic')
        self.assertFalse((self.repo / 'src' / 'feature.py').exists())          # 사용자의 작업 폴더는 그대로다
        self.assertEqual(self.git('show', 'main:src/feature.py'), 'f = 1')

    def test_the_gate_never_uses_destructive_git_commands(self):
        from hflow import gitutil
        seen = []
        real = gitutil.run

        def spy(cwd, *args, **kwargs):
            seen.append(list(map(str, args)))
            return real(cwd, *args, **kwargs)
        gitutil.run = spy
        self.addCleanup(setattr, gitutil, 'run', real)
        self.run_task()
        flat = [' '.join(a) for a in seen]
        self.assertFalse([c for c in flat if c.startswith(('reset', 'clean', 'checkout', 'stash')) or '--force' in c and 'worktree remove' not in c])


class ResearchTest(GateCase):
    def test_research_inside_the_outputs_folder_is_merged_without_acceptance(self):
        runner = FakeRunner(FAIL)
        tid, path, result = self.run_task(files={'outputs/report.md': '조사 결과\n'}, runner=runner, type='RESEARCH',
                                          scope='outputs/**', acceptance='would-fail')
        self.assertEqual((result.outcome, result.acceptance, runner.calls), ('DONE', 'skipped', []))
        self.assertEqual(self.git('show', 'main:outputs/report.md'), '조사 결과')

    def test_plan_may_not_touch_anything_outside_outputs_even_when_the_scope_allows_it(self):
        tid, path, result = self.run_task(files={'outputs/plan.md': '계획\n', 'src/sneaky.py': 'x\n'}, type='PLAN', scope=['outputs/**', 'src/**'])
        self.assertEqual((result.outcome, result.error_code), ('FAILED', 'SCOPE_VIOLATION'))
        self.assertIn('src/sneaky.py', (self.repo / '.herdr-flow' / 'artifacts' / tid / 'gate-1.log').read_text(encoding='utf-8'))

    def test_research_outside_the_scope_is_a_violation_too(self):
        tid, path, result = self.run_task(files={'outputs/x.md': 'x\n'}, type='RESEARCH', scope='docs/**')
        self.assertEqual(result.error_code, 'SCOPE_VIOLATION')

    def test_outputs_folder_is_a_setting(self):
        queue = self.open_queue(HFLOW_OUTPUTS_DIR='results')
        tid, path = self.started(type='RESEARCH', scope='results/**')
        self.work(tid, path, {'results/a.md': 'a\n'})
        self.assertEqual(self.gate(queue=queue).run(tid).outcome, 'DONE')

    def test_edit_tasks_still_run_acceptance(self):
        runner = FakeRunner(PASS)
        self.run_task(files={'src/z.py': 'z\n'}, runner=runner, type='EDIT', acceptance='check')
        self.assertEqual(len(runner.calls), 1)


if __name__ == '__main__':
    unittest.main()
