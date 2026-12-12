"""큐 저장 위치: 원본 저장소의 .herdr-flow, worktree에서도 같은 DB, HFLOW_DIR."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import qsupport
import support
from hflow import db

HFLOW = support.PLUGIN / 'scripts' / 'hflow.py'
GIT = shutil.which('git')


def git(cwd, *args):
    return subprocess.run([GIT, '-c', 'user.name=tester', '-c', 'user.email=nobody', '-C', str(cwd)] + list(args),
                          capture_output=True, text=True, encoding='utf-8', check=True).stdout


@unittest.skipUnless(GIT, 'git이 필요하다')
class StorageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='hflow-s-')).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.repo = self.tmp / 'repo'
        self.repo.mkdir()
        git(self.repo, 'init', '-q')
        git(self.repo, 'commit', '-q', '--allow-empty', '-m', 'init')
        self.worktree = self.tmp / 'repo-wt'
        git(self.repo, 'worktree', 'add', '-q', '-b', 'feature', str(self.worktree))
        self.env = qsupport.clean_env()

    def hflow(self, cwd, *args, **env):
        merged = dict(self.env, **env)
        result = subprocess.run([sys.executable, str(HFLOW), 'queue'] + list(args), cwd=str(cwd), env=merged,
                                capture_output=True, text=True, encoding='utf-8')
        return result.returncode, result.stdout, result.stderr

    def test_flow_dir_is_the_original_folder_from_every_checkout(self):
        expected = self.repo / '.herdr-flow'
        sub = self.repo / 'a' / 'b'
        sub.mkdir(parents=True)
        for cwd in (self.repo, sub, self.worktree):
            self.assertEqual(db.flow_dir(cwd, {}).resolve(), expected.resolve(), str(cwd))

    def test_work_root_is_the_checkout_itself(self):
        sub = self.worktree / 'x'
        sub.mkdir()
        self.assertEqual(db.work_root(sub, {}).resolve(), self.worktree.resolve())
        self.assertEqual(db.work_root(self.repo, {}).resolve(), self.repo.resolve())

    def test_cli_in_worktree_sees_same_db(self):
        (self.repo / 'specs').mkdir()
        (self.repo / 'specs' / 'T.md').write_text('명세\n', encoding='utf-8')
        code, out, err = self.hflow(self.repo, 'add', '--type', 'EDIT', '--spec', 'specs/T.md', '--scope', 'src/**', '--size', 'M')
        self.assertEqual((code, out.split()[:2]), (0, ['T-001', 'PENDING']), err)
        code, out, err = self.hflow(self.worktree, 'show', 'T-001', '--json')
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)['spec_path'], 'specs/T.md')
        # worktree에서 쓴 것도 원본에서 보인다. 같은 파일이다.
        (self.worktree / 'specs').mkdir()
        (self.worktree / 'specs' / 'U.md').write_text('명세\n', encoding='utf-8')
        code, out, err = self.hflow(self.worktree, 'add', '--type', 'EDIT', '--spec', 'specs/U.md', '--scope', 'docs/**', '--size', 'S')
        self.assertEqual((code, out.split()[0]), (0, 'T-002'), err)
        snap = json.loads(self.hflow(self.repo, 'snapshot', '--json')[1])
        self.assertEqual(snap['ready'], ['T-001', 'T-002'])
        self.assertTrue((self.repo / '.herdr-flow' / 'queue.db').is_file())
        self.assertFalse((self.worktree / '.herdr-flow').exists())

    def test_paths_are_checked_against_the_worktree(self):
        (self.repo / 'specs').mkdir()
        (self.repo / 'specs' / 'T.md').write_text('x', encoding='utf-8')
        code, _, err = self.hflow(self.worktree, 'add', '--type', 'EDIT', '--spec', str(self.repo / 'specs' / 'T.md'),
                                  '--scope', 'a', '--size', 'S')
        self.assertEqual(code, 2)
        self.assertIn('PATH_OUTSIDE', err)

    def test_target_repo_stays_clean(self):
        self.hflow(self.repo, 'init')
        self.assertEqual(git(self.repo, 'status', '--porcelain').strip(), '')
        self.assertEqual(git(self.worktree, 'status', '--porcelain').strip(), '')
        self.assertEqual((self.repo / '.herdr-flow' / '.gitignore').read_text(encoding='utf-8'), '*\n')

    def test_hflow_dir_overrides_location(self):
        other = self.tmp / 'elsewhere'
        code, out, _ = self.hflow(self.repo, 'path', HFLOW_DIR=str(other))
        self.assertEqual((code, Path(out.strip())), (0, other))
        self.hflow(self.repo, 'init', HFLOW_DIR=str(other))
        self.assertTrue((other / 'queue.db').is_file())
        self.assertFalse((self.repo / '.herdr-flow').exists())

    def test_non_git_folder_falls_back_to_local_dir(self):
        plain = self.tmp / 'plain'
        plain.mkdir()
        self.assertEqual(db.flow_dir(plain, {}), plain / '.herdr-flow')
        self.assertEqual(db.work_root(plain, {}), plain)

    def test_separate_git_dir_keeps_queue_inside_git_dir(self):
        other = self.tmp / 'sep'
        gitdir = self.tmp / 'sep.git'
        other.mkdir()
        subprocess.run([GIT, 'init', '-q', '--separate-git-dir', str(gitdir), str(other)], check=True, capture_output=True)
        self.assertEqual(db.flow_dir(other, {}).resolve(), (gitdir / 'herdr-flow').resolve())

    def test_db_is_wal(self):
        self.hflow(self.repo, 'init')
        conn = db.connect(self.repo / '.herdr-flow')
        try:
            self.assertEqual(conn.execute('PRAGMA journal_mode').fetchone()[0], 'wal')
            self.assertEqual(conn.execute('PRAGMA foreign_keys').fetchone()[0], 1)
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            self.assertTrue({'tasks', 'task_deps', 'proposals', 'events', 'sessions'} <= tables)
        finally:
            conn.close()

    def test_launcher_script_and_main_entry_agree(self):
        result = subprocess.run([sys.executable, '-m', 'hflow', 'queue', 'path'], cwd=str(self.repo), env=dict(self.env, PYTHONPATH=str(support.PLUGIN)),
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(result.stdout.strip()).resolve(), (self.repo / '.herdr-flow').resolve())


if __name__ == '__main__':
    unittest.main()
