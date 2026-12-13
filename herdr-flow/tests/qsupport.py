"""큐 테스트 공용: 가짜 시계, 임시 큐, 환경 변수 격리."""
import datetime as dt
import os
from pathlib import Path
import shutil
import tempfile
import unittest

import support  # noqa: F401
from hflow import db, params as params_mod
from hflow.queue_daemon import DaemonQueue
from hflow.queue_ops import DAEMON, MAIN, Queue, sub_actor  # noqa: F401


class FakeClock:
    def __init__(self):
        self.value = dt.datetime(2026, 12, 12, 3, 0, 0, tzinfo=dt.timezone.utc)

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += dt.timedelta(seconds=seconds)


def clean_env(**extra):
    """실제 환경(서브 세션이면 HERDR_CREW_ROLE=sub 등)이 테스트에 새지 않게 한 최소 환경."""
    env = {key: os.environ[key] for key in ('PATH', 'SYSTEMROOT', 'SYSTEMDRIVE', 'TEMP', 'TMP', 'HOME', 'USERPROFILE') if key in os.environ}
    env.update(extra)
    return env


class QueueCase(unittest.TestCase):
    queue_class = DaemonQueue
    params_override = None

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='hflow-q-'))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.root = self.tmp / 'work'
        self.root.mkdir()
        self.flow = self.tmp / 'flow'
        self.clock = FakeClock()
        params = params_mod.load(None, {})
        params.update(self.params_override or {})
        self.q = self.queue_class(db.connect(self.flow, 5), self.root, params, self.flow, self.clock)
        self.addCleanup(self.q.close)

    def write(self, rel, text='내용\n'):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return rel

    def add(self, scope='src/**', **kwargs):
        spec = kwargs.pop('spec', 'specs/T.md')
        self.write(spec)
        defaults = dict(type='EDIT', spec=spec, scope=[scope] if isinstance(scope, str) else scope, size='M')
        defaults.update(kwargs)
        return self.q.add_task(**defaults)

    def running(self, scope='src/**', worker='w1', **kwargs):
        task = self.add(scope, **kwargs)
        self.q.acquire_lease(task['task_id'], worker)
        return self.q.task(task['task_id'])

    def set_status(self, task_id, status, **cols):
        cols['status'] = status
        assignments = ', '.join('%s = ?' % k for k in cols)
        self.q.conn.execute('UPDATE tasks SET %s WHERE task_id = ?' % assignments, list(cols.values()) + [task_id])

    def types(self, task_id=None):
        return [e['type'] for e in self.q.events(task_id)]
