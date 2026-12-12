"""L1 훅 시험 공용: 임시 저장소·worktree·큐, 고정 자료 치환."""
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

import support  # noqa: F401
from hflow import db, params as params_mod
from hflow.guard_types import Context
from hflow.queue_daemon import DaemonQueue
from qsupport import FakeClock

FIXTURES = Path(__file__).resolve().parent / 'fixtures'
SCOPE = ['src/**', 'tests/**']
ACCEPTANCE = 'python -m unittest discover -s tests'
TASK = 'T-001'


# 비밀 값처럼 보이는 시험 자료는 저장소에 통째로 두지 않고 실행할 때 조립한다(노출 검사에 걸리지 않게).
FAKE_SECRETS = {
    'GH_TOKEN': 'gh' + 'p_' + 'a1b2c3d4e5' * 4,
    'PRIVATE_KEY': '-----BEGIN ' + 'RSA PRIVATE KEY-----',
    'JWT': '.'.join(['ey' + 'JhbGciOiJIUzI1NiJ9', 'ey' + 'JzdWIiOiIxMjM0NTYifQ', 'abcdefghijk']),
    'PW_ASSIGN': 'pass' + 'word = "hunter2' + 'hunter2"',
    'PW_PLAIN': 'pass' + 'word=hunter2' + 'hunter2',
}


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding='utf-8'))


def subst(value, mapping):
    """고정 자료 안의 {WT} 같은 자리표시를 실제 경로로 바꾼다."""
    if isinstance(value, str):
        for key, real in mapping.items():
            value = value.replace('{%s}' % key, real)
        return value
    if isinstance(value, list):
        return [subst(item, mapping) for item in value]
    if isinstance(value, dict):
        return {key: subst(item, mapping) for key, item in value.items()}
    return value


def make_dir_link(link, target):
    """디렉터리 링크를 만든다. 심볼릭 링크 권한이 없는 Windows에서는 junction으로 대신한다. 못 만들면 False."""
    try:
        os.symlink(str(target), str(link), target_is_directory=True)
        return True
    except (OSError, NotImplementedError, AttributeError):
        pass
    if os.name == 'nt':
        import subprocess
        done = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(target)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return done.returncode == 0 and os.path.isdir(str(link))
    return False


class GuardCase(unittest.TestCase):
    """tmp/repo(큐 폴더 `.herdr-flow` 포함), tmp/repo.hflow-wt/T-1(작업 폴더), tmp/other(밖)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='hflow-g-')).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.repo = self.tmp / 'repo'
        self.wt = self.tmp / 'repo.hflow-wt' / 'T-1'
        self.other = self.tmp / 'other'
        for path in (self.repo, self.wt / 'src', self.wt / 'docs', self.wt / 'tests', self.wt / '.hflow', self.other):
            path.mkdir(parents=True, exist_ok=True)
        (self.repo / 'README.md').write_text('readme\n', encoding='utf-8')
        (self.wt / 'src' / 'a.py').write_text('print(1)\n', encoding='utf-8')
        (self.wt / 'docs' / 'x.md').write_text('x\n', encoding='utf-8')
        (self.wt / '.git').write_text('gitdir: elsewhere\n', encoding='utf-8')
        (self.wt / '.env').write_text('A=1\n', encoding='utf-8')
        bulk = self.wt / 'src' / 'bulk'
        bulk.mkdir()
        for i in range(25):
            (bulk / ('f%02d.txt' % i)).write_text('x', encoding='utf-8')
        (self.other / 'x.txt').write_text('x', encoding='utf-8')
        self.mapping = {'WT': str(self.wt), 'REPO': str(self.repo), 'OTHER': str(self.other),
                        'PLUGIN': str(support.PLUGIN), 'TMP': str(self.tmp)}
        self.mapping.update({key + '_FWD': value.replace('\\', '/') for key, value in list(self.mapping.items())})
        self.mapping.update(FAKE_SECRETS)

    def context(self, **kwargs):
        values = dict(task_id=TASK, worktree=str(self.wt), scope=tuple(SCOPE), task_type='EDIT', acceptance=ACCEPTANCE,
                      repo_roots=(str(self.repo),), flow_dir=str(self.repo / '.herdr-flow'), bulk_threshold=20, cwd=str(self.wt))
        values.update(kwargs)
        return Context(**values)

    # ---- 큐가 필요한 시험 ----
    def open_queue(self):
        """작업 T-1을 IN_PROGRESS로 만든 DaemonQueue(큐 폴더는 tmp/repo/.herdr-flow, 작업 폴더는 worktree)."""
        flow = self.repo / '.herdr-flow'
        self.clock = FakeClock()
        params = params_mod.load(None, {})
        queue = DaemonQueue(db.connect(flow, 5), self.wt, params, flow, self.clock)
        self.addCleanup(queue.close)
        spec = self.wt / 'specs' / 'T.md'
        spec.parent.mkdir(exist_ok=True)
        spec.write_text('명세\n', encoding='utf-8')
        queue.add_task(type='EDIT', spec='specs/T.md', scope=list(SCOPE), size='M', acceptance=ACCEPTANCE)
        queue.acquire_lease(TASK, 'w-1')
        return queue

    def env(self, **extra):
        env = {key: os.environ[key] for key in ('PATH', 'SYSTEMROOT', 'TEMP', 'TMP', 'HOME', 'USERPROFILE') if key in os.environ}
        env.update(HFLOW_TASK=TASK, HFLOW_WORKER='w-1', HERDR_CREW_ROLE='sub', HFLOW_ROOT=str(self.wt),
                   HFLOW_DIR=str(self.repo / '.herdr-flow'))
        env.update(extra)
        return env
