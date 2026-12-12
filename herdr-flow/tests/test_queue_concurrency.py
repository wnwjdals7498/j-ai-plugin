"""여러 프로세스가 동시에 큐를 써도 리스가 중복 획득되지 않는다."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

import qsupport
import support  # noqa: F401
from support import spawn
from hflow import db, params as params_mod
from hflow.queue_daemon import DaemonQueue

WORKER = Path(__file__).resolve().parent / '_queue_worker.py'


class ConcurrencyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='hflow-x-'))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.root = self.tmp / 'work'
        (self.root / 'specs').mkdir(parents=True)
        (self.root / 'specs' / 'T.md').write_text('x', encoding='utf-8')
        self.flow = self.tmp / 'flow'
        self.q = DaemonQueue(db.connect(self.flow, 60), self.root, params_mod.load(None, {}), self.flow)
        self.addCleanup(self.q.close)

    def add(self, scope, **kwargs):
        return self.q.add_task(type='EDIT', spec='specs/T.md', scope=[scope], size='S', **kwargs)['task_id']

    def spawn(self, count, mode, extra=(), delay=2.5):
        start = time.time() + delay
        procs = [spawn.popen([sys.executable, str(WORKER), str(self.flow), str(self.root), repr(start), mode, 'w%d' % i] + list(extra),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', env=qsupport.clean_env())
                 for i in range(count)]
        results = []
        for proc in procs:
            out, err = proc.communicate(timeout=120)
            self.assertEqual(proc.returncode, 0, err)
            results.append(out.split())
        return results

    def test_one_task_is_leased_by_exactly_one_process(self):
        tid = self.add('src/**')
        results = self.spawn(8, 'acquire', [tid])
        flat = [r[0] for r in results]
        self.assertEqual((flat.count('GOT'), flat.count('LOST')), (1, 7))
        task = self.q.task(tid)
        self.assertEqual((task['status'], task['attempt']), ('IN_PROGRESS', 1))
        grants = [e for e in self.q.events(tid) if e['type'] == 'transition' and e['payload']['to'] == 'IN_PROGRESS']
        self.assertEqual(len(grants), 1)

    def test_many_tasks_no_double_lease_and_scope_conflicts_respected(self):
        first = [self.add('d%d/**' % i, priority=10) for i in range(6)]         # 서로 겹치지 않음
        clash = [self.add('d%d/x/**' % i, priority=100) for i in range(6)]      # 위 작업과 각각 겹침
        free = [self.add('free%d/**' % i, priority=200) for i in range(4)]
        results = self.spawn(6, 'claim')
        claimed = [tid for r in results for tid in r]
        self.assertEqual(len(claimed), len(set(claimed)), '같은 작업이 두 번 잡혔다')
        self.assertEqual(sorted(claimed), sorted(first + free))
        for tid in clash:
            self.assertEqual(self.q.task(tid)['status'], 'PENDING')
        for tid in first + free:
            task = self.q.task(tid)
            self.assertEqual((task['status'], task['attempt']), ('IN_PROGRESS', 1))
        moves = [e['task_id'] for e in self.q.events() if e['type'] == 'transition' and e['payload']['to'] == 'IN_PROGRESS']
        self.assertEqual(sorted(moves), sorted(first + free))

    def test_concurrent_cli_writes_all_land(self):
        results = self.spawn(4, 'cli')
        self.assertEqual([r[0] for r in results], ['50'] * 4)
        self.assertEqual(len(self.q.tasks()), 200)
        ids = [t['task_id'] for t in self.q.tasks()]
        self.assertEqual(len(set(ids)), 200)
        self.assertEqual(len([e for e in self.q.events() if e['type'] == 'task_added']), 200)

    def test_concurrent_readers_during_writes(self):
        for i in range(20):
            self.add('r%d/**' % i)
        reader = DaemonQueue(db.connect(self.flow, 60), self.root, params_mod.load(None, {}), self.flow)
        self.addCleanup(reader.close)
        procs_start = time.time() + 2.0
        proc = spawn.popen([sys.executable, str(WORKER), str(self.flow), str(self.root), repr(procs_start), 'claim', 'w0'],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', env=qsupport.clean_env())
        while time.time() < procs_start:
            time.sleep(0.05)
        reads = 0
        while proc.poll() is None:
            reader.derived()                   # 쓰기 중에도 읽기가 오류 없이 돌아간다(WAL)
            reads += 1
        out, err = proc.communicate()
        self.assertEqual(proc.returncode, 0, err)
        self.assertEqual(len(out.split()), 20)
        self.assertGreater(reads, 0)


if __name__ == '__main__':
    unittest.main()
