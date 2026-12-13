"""worktree·병합 관문 시험 공용: 임시 git 저장소와 큐. 실제 홈 폴더·herdr는 건드리지 않는다."""
import os
from pathlib import Path
import shutil
import tempfile
import unittest

import qsupport
import support  # noqa: F401
from support import spawn
from hflow.queue_daemon import DaemonQueue
from hflow.queue_ops import sub_actor

GIT = shutil.which('git')


def git(cwd, *args, check=True):
    result = spawn.run([GIT, '-C', str(cwd)] + list(args), capture_output=True, text=True, encoding='utf-8',
                            env=dict(os.environ, LC_ALL='C', GIT_TERMINAL_PROMPT='0'))
    if check and result.returncode != 0:
        raise AssertionError('git %s 실패: %s%s' % (' '.join(args), result.stdout, result.stderr))
    return result.stdout.strip()


@unittest.skipUnless(GIT, 'git이 필요하다')
class RepoCase(unittest.TestCase):
    """저장소(`repo`, main 브랜치 체크아웃)와 worktree 폴더(`wt_root`)와 데몬 큐(`q`)를 만든다."""
    branch = 'main'

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='hflow-g-')).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.repo = self.tmp / 'repo'
        self.repo.mkdir()
        self.wt_root = self.tmp / 'wt'
        git(self.repo, 'init', '-q', '-b', self.branch)
        for key, value in (('user.name', 'tester'), ('user.email', 'nobody'), ('core.autocrlf', 'false'),
                           ('commit.gpgsign', 'false')):
            git(self.repo, 'config', key, value)
        self.commit('src/app.py', 'print("v1")\n', 'init')
        self.commit('docs/readme.md', '문서\n', 'docs')
        self.env = qsupport.clean_env(HFLOW_WORKTREE_ROOT=str(self.wt_root), HFLOW_INTEGRATION_BRANCH=self.branch)
        self.q = self.open_queue()
        self.n = 0

    def open_queue(self, **env):
        queue = DaemonQueue.open(cwd=self.repo, env=dict(self.env, **env))
        self.addCleanup(queue.close)
        return queue

    # ---- git 조작 -----------------------------------------------------------

    def git(self, *args, cwd=None, check=True):
        return git(cwd or self.repo, *args, check=check)

    def write(self, rel, text, cwd=None):
        path = Path(cwd or self.repo) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8', newline='')
        return path

    def commit(self, rel, text, message, cwd=None):
        self.write(rel, text, cwd)
        self.git('add', '-A', '--', rel, cwd=cwd)
        self.git('commit', '-q', '-m', message, cwd=cwd)
        return self.git('rev-parse', 'HEAD', cwd=cwd)

    def head(self, cwd=None):
        return self.git('rev-parse', 'HEAD', cwd=cwd)

    def tip(self, branch=None):
        return self.git('rev-parse', 'refs/heads/' + (branch or self.branch))

    # ---- 작업 흐름 ----------------------------------------------------------

    def new_task(self, scope='src/**', type='EDIT', acceptance=None, commit_spec=False, **kwargs):
        """작업을 등록한다. 명세 파일은 원본 폴더에 쓰고(`commit_spec`이면 커밋도 한다)."""
        self.n += 1
        spec = 'specs/T%d.md' % self.n
        self.write(spec, '명세 %d\n' % self.n)
        if commit_spec:
            self.git('add', '--', spec)
            self.git('commit', '-q', '-m', 'spec %d' % self.n)
        task = self.q.add_task(type=type, spec=spec, scope=[scope] if isinstance(scope, str) else scope, size='M',
                               acceptance=acceptance, **kwargs)
        return task['task_id']

    def lease(self, tid, worker='w1'):
        self.q.acquire_lease(tid, worker)
        return self.q.task(tid)

    def started(self, **kwargs):
        """등록 → 리스 → worktree. (작업 id, worktree 경로)."""
        from hflow.worktree import Worktrees
        tid = self.new_task(**kwargs)
        self.lease(tid)
        info = Worktrees(self.q).add(tid)
        return tid, Path(info['path'])

    def finish(self, tid, outputs=(), summary='끝', **kwargs):
        return self.q.finish(tid, summary=summary, outputs=list(outputs), actor=sub_actor(tid), **kwargs)
