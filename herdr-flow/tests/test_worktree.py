"""hflow.worktree: 저장소 밖 위치, 통합 브랜치 기준, 재사용·재시도·보존, 정리 전 문서 보존."""
import os
from pathlib import Path
import unittest

import gsupport
import support  # noqa: F401
from gsupport import RepoCase
from hflow.queue_daemon import DaemonQueue
from hflow.queue_ops import sub_actor
from hflow.worktree import WorktreeError, Worktrees


class AddTest(RepoCase):
    def test_creates_worktree_outside_the_repo_from_the_integration_tip(self):
        self.commit('src/new.py', 'x = 1\n', 'later commit')
        tid = self.new_task()
        self.lease(tid)
        info = Worktrees(self.q).add(tid)
        path = Path(info['path'])
        self.assertEqual(path, self.wt_root / tid)
        self.assertFalse(str(path.resolve()).startswith(str(self.repo.resolve()) + os.sep))
        self.assertEqual((info['branch'], info['integration'], info['reused']), ('hflow/%s' % tid, 'main', False))
        self.assertEqual(self.head(path), self.tip())
        self.assertEqual(info['base'], self.tip())
        self.assertTrue((path / 'src' / 'new.py').is_file())
        self.assertEqual(self.git('symbolic-ref', '--short', 'HEAD', cwd=path), 'hflow/%s' % tid)
        self.assertEqual(info['env']['HFLOW_TASK'], tid)
        self.assertEqual(info['env']['HFLOW_ROOT'], str(path))

    def test_original_folder_is_untouched(self):
        tid = self.new_task()
        self.lease(tid)
        before = self.git('status', '--porcelain')
        Worktrees(self.q).add(tid)
        self.assertEqual(self.git('status', '--porcelain'), before)
        self.assertEqual(self.git('symbolic-ref', '--short', 'HEAD'), 'main')

    def test_default_location_is_next_to_the_repo(self):
        queue = self.open_queue(HFLOW_WORKTREE_ROOT='')
        self.assertEqual(Worktrees(queue).root, self.repo.parent / 'repo.hflow-wt')

    def test_worktree_root_inside_the_repo_is_refused(self):
        queue = self.open_queue(HFLOW_WORKTREE_ROOT=str(self.repo / 'inner'))
        with self.assertRaises(WorktreeError) as ctx:
            Worktrees(queue).root
        self.assertEqual(ctx.exception.code, 'WORKTREE_INSIDE_REPO')

    def test_relative_root_is_resolved_next_to_the_repo(self):
        queue = self.open_queue(HFLOW_WORKTREE_ROOT='elsewhere')
        self.assertEqual(Worktrees(queue).root, self.repo.parent / 'elsewhere')

    def test_only_in_progress_tasks_get_a_worktree(self):
        tid = self.new_task()
        with self.assertRaises(WorktreeError) as ctx:
            Worktrees(self.q).add(tid)
        self.assertEqual(ctx.exception.code, 'NOT_IN_PROGRESS')
        with self.assertRaises(WorktreeError) as ctx:
            Worktrees(self.q).add('../evil')
        self.assertEqual(ctx.exception.code, 'BAD_TASK_ID')

    def test_integration_branch_is_a_setting(self):
        self.git('branch', 'develop')
        self.commit('src/dev.py', 'd\n', 'dev only')  # main이 develop보다 앞선다
        queue = self.open_queue(HFLOW_INTEGRATION_BRANCH='develop')
        tid = self.new_task()
        queue.acquire_lease(tid, 'w1')
        info = Worktrees(queue).add(tid)
        self.assertEqual((info['integration'], info['base']), ('develop', self.tip('develop')))
        self.assertFalse((Path(info['path']) / 'src' / 'dev.py').exists())

    def test_missing_integration_branch_is_an_error_and_master_is_the_fallback(self):
        queue = self.open_queue(HFLOW_INTEGRATION_BRANCH='nope')
        with self.assertRaises(WorktreeError) as ctx:
            Worktrees(queue).integration()
        self.assertEqual(ctx.exception.code, 'NO_INTEGRATION_BRANCH')
        self.git('branch', '-m', 'main', 'master')
        self.assertEqual(Worktrees(self.open_queue(HFLOW_INTEGRATION_BRANCH='')).integration(), 'master')

    def test_uncommitted_spec_is_copied_into_the_ignored_notes_folder(self):
        a = self.new_task()                                                  # 명세가 원본 폴더에만 있다
        b = self.new_task(scope='docs/**', commit_spec=True)                 # 명세가 커밋돼 있다
        for tid in (a, b):
            self.lease(tid)
        info_a = Worktrees(self.q).add(a)
        info_b = Worktrees(self.q).add(b)
        spec_a, spec_b = self.q.task(a)['spec_path'], self.q.task(b)['spec_path']
        self.assertTrue(info_a['spec_copied'])
        self.assertEqual(Path(info_a['spec_file']), Path(info_a['path']) / '.hflow' / 'spec' / spec_a)
        self.assertEqual(Path(info_a['spec_file']).read_text(encoding='utf-8'), '명세 1\n')
        self.assertFalse((Path(info_a['path']) / spec_a).exists())            # 원래 경로에는 두지 않는다
        self.assertFalse(info_b['spec_copied'])
        self.assertEqual(Path(info_b['spec_file']), Path(info_b['path']) / spec_b)

    def test_notes_folder_is_invisible_to_git_add_all(self):
        tid, path = self.started()
        self.write('.hflow/decisions/%s.md' % tid, '결정\n', cwd=path)
        self.assertEqual(self.git('status', '--porcelain', cwd=path), '')
        self.git('add', '-A', cwd=path)
        self.assertEqual(self.git('diff', '--cached', '--name-only', cwd=path), '')
        self.assertEqual((path / '.hflow' / '.gitignore').read_text(encoding='utf-8'), '*\n')

    def test_add_records_an_event(self):
        tid, path = self.started()
        event = [e for e in self.q.events(tid) if e['type'] == 'worktree_added'][0]
        self.assertEqual(event['payload']['path'], str(path))


class RetryTest(RepoCase):
    def retry(self, tid, code, **cols):
        """실패시킨 뒤 PENDING으로 되돌려 다시 리스를 잡는다(시계를 기다리지 않게 백오프를 지운다)."""
        self.q.fail_task(tid, code, summary='실패')
        self.q.conn.execute("UPDATE tasks SET next_attempt_at = NULL WHERE task_id = ?", (tid,))
        self.q.settle_retryable()
        for key, value in cols.items():
            self.q.conn.execute('UPDATE tasks SET %s = ? WHERE task_id = ?' % key, (value, tid))
        self.lease(tid, 'w2')

    def test_retry_starts_from_a_fresh_worktree_on_the_latest_tip(self):
        tid, path = self.started()
        self.write('src/leftover.py', '지저분\n', cwd=path)
        self.commit('src/old_work.py', 'old\n', 'old attempt', cwd=path)
        self.retry(tid, 'TOOL_ERROR')
        self.commit('src/later.py', 'later\n', 'integration moved on')
        info = Worktrees(self.q).add(tid)
        new = Path(info['path'])
        self.assertEqual((info['reused'], info['replaced']), (False, 'removed'))
        self.assertEqual(new, path)
        self.assertEqual(self.head(new), self.tip())
        self.assertFalse((new / 'src' / 'leftover.py').exists())
        self.assertFalse((new / 'src' / 'old_work.py').exists())
        self.assertTrue((new / 'src' / 'later.py').exists())

    def test_context_handoff_reuses_the_same_worktree_and_note(self):
        tid, path = self.started()
        self.write('src/wip.py', '진행 중\n', cwd=path)
        self.write('handoff/%s.md' % tid, '다음에 이어서\n', cwd=path)
        sub_queue = DaemonQueue.open(cwd=self.repo, env=dict(self.env, HFLOW_ROOT=str(path)))
        self.addCleanup(sub_queue.close)
        sub_queue.handoff(tid, note='handoff/%s.md' % tid, actor=sub_actor(tid))
        self.q.settle_retryable()
        self.lease(tid, 'w2')
        info = Worktrees(self.q).add(tid)
        self.assertEqual((info['reused'], Path(info['path'])), (True, path))
        self.assertEqual((path / 'src' / 'wip.py').read_text(encoding='utf-8'), '진행 중\n')
        self.assertEqual(self.q.task(tid)['attempt'], 1)

    def test_handoff_with_missing_worktree_restores_the_preserved_note(self):
        tid, path = self.started()
        self.write('handoff/%s.md' % tid, '이어서 할 일\n', cwd=path)
        sub_queue = DaemonQueue.open(cwd=self.repo, env=dict(self.env, HFLOW_ROOT=str(path)))
        self.addCleanup(sub_queue.close)
        sub_queue.handoff(tid, note='handoff/%s.md' % tid, actor=sub_actor(tid))
        wts = Worktrees(self.q)
        wts.remove(tid, force=True)                  # 보존본이 큐 폴더에 남는다
        self.assertFalse(path.exists())
        self.q.settle_retryable()
        self.lease(tid, 'w2')
        info = wts.add(tid)
        self.assertEqual((info['reused'], info['note_restored']), (False, True))
        self.assertEqual((Path(info['path']) / 'handoff' / ('%s.md' % tid)).read_text(encoding='utf-8'), '이어서 할 일\n')

    def test_context_killed_worktree_is_kept_for_investigation(self):
        tid, path = self.started()
        self.write('src/crashed.py', '죽기 직전\n', cwd=path)
        self.retry(tid, 'CONTEXT_KILLED')
        info = Worktrees(self.q).add(tid)
        kept = self.wt_root / ('%s.kept-1' % tid)
        self.assertEqual(info['replaced'], 'kept')
        self.assertEqual((kept / 'src' / 'crashed.py').read_text(encoding='utf-8'), '죽기 직전\n')
        self.assertFalse((Path(info['path']) / 'src' / 'crashed.py').exists())
        self.assertEqual(self.git('symbolic-ref', '--short', 'HEAD', cwd=kept), 'hflow/%s-kept-1' % tid)
        self.assertEqual(self.git('symbolic-ref', '--short', 'HEAD', cwd=info['path']), 'hflow/%s' % tid)
        self.assertEqual([(i['kind'], i['kept']) for i in Worktrees(self.q).list()], [('active', None), ('kept', 1)])

    def test_stale_branch_with_unmerged_commits_is_renamed_not_deleted(self):
        tid, path = self.started()
        self.commit('src/unmerged.py', 'u\n', 'unmerged work', cwd=path)
        wts = Worktrees(self.q)
        wts.remove(tid)                                # 병합 안 된 커밋이 있어 브랜치는 남는다
        self.assertTrue(gsupport.git(self.repo, 'rev-parse', '--verify', 'refs/heads/hflow/%s' % tid))
        self.retry(tid, 'TOOL_ERROR')
        wts.add(tid)
        self.assertTrue(gsupport.git(self.repo, 'rev-parse', '--verify', 'refs/heads/hflow/%s-kept-1' % tid))


class RemoveAndKeepTest(RepoCase):
    def test_remove_clean_merged_worktree_deletes_branch(self):
        tid, path = self.started()
        result = Worktrees(self.q).remove(tid)
        self.assertFalse(path.exists())
        self.assertTrue(result['branch_deleted'])
        self.assertEqual(self.git('branch', '--list', 'hflow/*'), '')
        self.assertEqual(Worktrees(self.q).list(), [])

    def test_remove_refuses_dirty_worktree_without_force(self):
        tid, path = self.started()
        self.write('src/wip.py', '작업 중\n', cwd=path)
        with self.assertRaises(WorktreeError) as ctx:
            Worktrees(self.q).remove(tid)
        self.assertEqual(ctx.exception.code, 'DIRTY')
        self.assertTrue((path / 'src' / 'wip.py').exists())
        Worktrees(self.q).remove(tid, force=True)
        self.assertFalse(path.exists())

    def test_remove_keeps_a_branch_with_unmerged_commits_unless_forced(self):
        tid, path = self.started()
        self.commit('src/more.py', 'm\n', 'work', cwd=path)
        result = Worktrees(self.q).remove(tid)
        self.assertFalse(result['branch_deleted'])
        self.assertTrue(gsupport.git(self.repo, 'rev-parse', '--verify', 'refs/heads/hflow/%s' % tid))

    def test_remove_unknown_task_is_not_found(self):
        with self.assertRaises(WorktreeError) as ctx:
            Worktrees(self.q).remove('T-099')
        self.assertEqual(ctx.exception.code, 'NOT_FOUND')

    def test_remove_never_touches_worktrees_outside_the_root(self):
        outside = self.tmp / 'mine'
        self.git('worktree', 'add', '-q', '-b', 'topic', str(outside))
        tid = self.new_task()
        self.lease(tid)
        wts = Worktrees(self.q)
        self.assertEqual(wts.entries(), [])
        with self.assertRaises(WorktreeError):
            wts.remove(tid)
        self.assertTrue(outside.is_dir())

    def test_keep_moves_worktree_and_branch(self):
        tid, path = self.started()
        self.write('src/evidence.py', '증거\n', cwd=path)
        result = Worktrees(self.q).keep(tid, reason='조사')
        self.assertFalse(path.exists())
        self.assertEqual(Path(result['path']), self.wt_root / ('%s.kept-1' % tid))
        self.assertTrue((Path(result['path']) / 'src' / 'evidence.py').exists())
        again = self.new_task(scope='docs/**')
        self.lease(again)
        Worktrees(self.q).add(again)
        self.assertEqual(Worktrees(self.q).keep(again)['path'], str(self.wt_root / ('%s.kept-1' % again)))

    def test_list_reports_dirty_and_ahead(self):
        tid, path = self.started()
        self.commit('src/a.py', 'a\n', 'one', cwd=path)
        self.write('src/b.py', 'b\n', cwd=path)
        [item] = Worktrees(self.q).list()
        self.assertEqual((item['task_id'], item['kind'], item['dirty'], item['ahead']), (tid, 'active', True, 1))


class PreserveTest(RepoCase):
    def test_documents_are_copied_to_the_queue_folder_before_removal(self):
        tid, path = self.started()
        self.write('decisions/%s.md' % tid, '결정 필요\n', cwd=path)
        self.write('handoff/%s.md' % tid, '인계\n', cwd=path)
        self.write('logs/%s.md' % tid, '로그\n', cwd=path)
        self.q.conn.execute('UPDATE tasks SET decision_doc = ?, handoff_note = ?, detail_log = ? WHERE task_id = ?',
                            ('decisions/%s.md' % tid, 'handoff/%s.md' % tid, 'logs/%s.md' % tid, tid))
        result = Worktrees(self.q).remove(tid, force=True)
        saved = self.repo / '.herdr-flow' / 'artifacts' / tid / 'files'
        self.assertFalse(path.exists())
        self.assertEqual(sorted(result['artifacts']['files']),
                         sorted(['decisions/%s.md' % tid, 'handoff/%s.md' % tid, 'logs/%s.md' % tid, self.q.task(tid)['spec_path']]))
        self.assertEqual((saved / 'decisions' / ('%s.md' % tid)).read_text(encoding='utf-8'), '결정 필요\n')
        self.assertEqual((saved / 'handoff' / ('%s.md' % tid)).read_text(encoding='utf-8'), '인계\n')
        self.assertEqual((saved / 'logs' / ('%s.md' % tid)).read_text(encoding='utf-8'), '로그\n')
        self.assertEqual(self.q.show(tid)['artifacts_dir'], str(saved.parent))
        self.assertIn('artifacts_preserved', [e['type'] for e in self.q.events(tid)])

    def test_missing_files_and_flow_relative_logs_are_skipped(self):
        tid, path = self.started()
        self.q.conn.execute('UPDATE tasks SET decision_doc = ?, detail_log = ? WHERE task_id = ?',
                            ('decisions/none.md', '@flow/artifacts/%s/gate-1.log' % tid, tid))
        result = Worktrees(self.q).preserve_artifacts(tid)
        self.assertEqual([s['path'] for s in result['skipped']], ['decisions/none.md'])
        self.assertNotIn('@flow/artifacts/%s/gate-1.log' % tid, result['files'])

    def test_symlink_pointing_outside_the_worktree_is_not_copied(self):
        tid, path = self.started()
        secret = self.tmp / 'secret.txt'
        secret.write_text('비밀\n', encoding='utf-8')
        try:
            (path / 'logs').mkdir()
            os.symlink(str(secret), str(path / 'logs' / 'x.md'))
        except (OSError, NotImplementedError):
            self.skipTest('심볼릭 링크를 만들 수 없다')
        self.q.conn.execute('UPDATE tasks SET detail_log = ? WHERE task_id = ?', ('logs/x.md', tid))
        result = Worktrees(self.q).preserve_artifacts(tid)
        self.assertNotIn('logs/x.md', result['files'])
        self.assertFalse((self.repo / '.herdr-flow' / 'artifacts' / tid / 'files' / 'logs' / 'x.md').exists())


if __name__ == '__main__':
    unittest.main()
