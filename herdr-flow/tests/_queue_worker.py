"""동시성 시험용 작업자 프로세스(시험 모듈이 subprocess로 띄운다).

사용: python _queue_worker.py <flow> <root> <start_epoch> <mode> <worker_id> [task_id]
  mode=acquire : task_id 하나의 리스를 시도한다. 성공하면 GOT, 아니면 LOST를 출력한다.
  mode=claim   : 잡을 수 있는 작업이 없을 때까지 claim_next를 반복한다. 잡은 task_id를 한 줄씩 출력한다.
  mode=cli     : `hflow queue add`를 CLI 함수로 50회 호출한다(동시 쓰기 점검). 성공 횟수를 출력한다.
"""
import io
import sys
import time

import support  # noqa: F401
from hflow import db, params as params_mod, queue_cli
from hflow.queue_daemon import DaemonQueue, LeaseError


def open_queue(flow, root):
    params = params_mod.load(None, {})
    return DaemonQueue(db.connect(flow, 60), root, params, flow)


def main():
    flow, root, start, mode, worker = sys.argv[1:6]
    while time.time() < float(start):
        time.sleep(0.001)
    if mode == 'acquire':
        queue = open_queue(flow, root)
        try:
            queue.acquire_lease(sys.argv[6], worker)
            print('GOT')
        except LeaseError:
            print('LOST')
    elif mode == 'claim':
        queue = open_queue(flow, root)
        while True:
            task = queue.claim_next(worker)
            if task is None:
                break
            print(task['task_id'])
    elif mode == 'cli':
        ok = 0
        env = {'HFLOW_DIR': flow, 'HFLOW_ROOT': root}
        for index in range(50):
            code = queue_cli.main(['add', '--type', 'EDIT', '--spec', 'specs/T.md', '--scope', 'w%s/%d/**' % (worker, index), '--size', 'S'],
                                  env=env, cwd=root, out=io.StringIO(), err=io.StringIO())
            ok += code == 0
        print(ok)


main()
