from __future__ import annotations

import multiprocessing
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ledger import filelock, hubsync
from ledger.worklog import LocalLog, new_entry
from tests.platform_support import windows_only

CTX = multiprocessing.get_context("spawn")
WAIT = 60.0
NOW = datetime(2026, 11, 26, 12, tzinfo=timezone.utc)


def try_nonblocking(path: str, results: Any) -> None:
    with filelock.locked(Path(path), blocking=False) as ok:
        results.put(ok)


def wait_blocking(path: str, started: Any, results: Any) -> None:
    started.set()
    with filelock.locked(Path(path), blocking=True) as ok:
        results.put((ok, time.time()))


def hold_until_killed(path: str, holding: Any) -> None:
    with filelock.locked(Path(path), blocking=True):
        holding.set()
        time.sleep(WAIT)


def append_entries(state_dir: str, worker: int, count: int) -> None:
    log = LocalLog(Path(state_dir))
    env = {"FORGE_LEDGER_WORKLOG_HOST": "machine"}
    for index in range(count):
        log.append(new_entry(f"작업 {worker}-{index}", source="test", env=env, now=NOW))


def sync_once(state_dir: str, barrier: Any, release: Any, results: Any) -> None:
    barrier.wait(WAIT)
    with hubsync.sync_lock(Path(state_dir)) as acquired:
        results.put(acquired)
        if acquired:
            release.wait(WAIT)


class FileLockTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "test.lock"

    def queue(self) -> Any:
        queue = CTX.Queue()

        def close() -> None:
            queue.close()
            queue.join_thread()

        self.addCleanup(close)
        return queue

    def start(self, target: Any, *args: Any) -> Any:
        process = CTX.Process(target=target, args=args)
        process.start()

        def stop() -> None:
            if process.is_alive():
                process.kill()
            process.join()

        self.addCleanup(stop)
        return process

    def test_nonblocking_reports_busy_while_other_process_holds(self) -> None:
        results = self.queue()
        with filelock.locked(self.path, blocking=True) as held:
            self.assertTrue(held)
            child = self.start(try_nonblocking, str(self.path), results)
            acquired_in_child = results.get(timeout=WAIT)
            child.join(WAIT)
        self.assertFalse(acquired_in_child)
        self.assertEqual(child.exitcode, 0)

    def test_blocking_waits_until_release(self) -> None:
        started, results = CTX.Event(), self.queue()
        with filelock.locked(self.path, blocking=True):
            child = self.start(wait_blocking, str(self.path), started, results)
            self.assertTrue(started.wait(WAIT))
            time.sleep(0.3)
            parent_released_at = time.time()
        entered, child_entered_at = results.get(timeout=WAIT)
        child.join(WAIT)
        self.assertTrue(entered)
        self.assertGreaterEqual(child_entered_at, parent_released_at)

    def test_lock_released_when_holder_killed(self) -> None:
        holding = CTX.Event()
        holder = self.start(hold_until_killed, str(self.path), holding)
        self.assertTrue(holding.wait(WAIT))
        with filelock.locked(self.path, blocking=False) as ok:
            self.assertFalse(ok)
        holder.kill()
        holder.join()
        with filelock.locked(self.path, blocking=False) as ok:
            self.assertTrue(ok)

    def test_concurrent_appends_keep_every_line(self) -> None:
        workers = [self.start(append_entries, str(self.root), worker, 50) for worker in range(4)]
        for worker in workers:
            worker.join(WAIT)
            self.assertEqual(worker.exitcode, 0)
        files = list((self.root / "worklog").glob("????-??.jsonl"))
        self.assertEqual(len(files), 1)
        lines = files[0].read_bytes().splitlines()
        self.assertEqual(len(lines), 200)
        self.assertEqual(len(LocalLog(self.root).pending("")), 200)

    def test_concurrent_sync_only_one_runs(self) -> None:
        barrier, release, results = CTX.Barrier(2), CTX.Event(), self.queue()
        children = [self.start(sync_once, str(self.root), barrier, release, results) for _ in range(2)]
        try:
            outcome = [results.get(timeout=WAIT) for _ in children]
        finally:
            release.set()
        for child in children:
            child.join(WAIT)
            self.assertEqual(child.exitcode, 0)
        self.assertEqual(sorted(outcome), [False, True])

    def test_poll_interval(self) -> None:
        self.assertEqual(filelock.POLL_SECONDS, 0.05)

    @windows_only
    def test_msvcrt_lock_blocks_byte_zero_beyond_eof(self) -> None:
        results = self.queue()
        with filelock.locked(self.path, blocking=True):
            self.assertEqual(self.path.stat().st_size, 0)
            child = self.start(try_nonblocking, str(self.path), results)
            acquired_in_child = results.get(timeout=WAIT)
            child.join(WAIT)
        self.assertFalse(acquired_in_child)

    @windows_only
    def test_windows_blocking_does_not_time_out_after_10s(self) -> None:
        started, results = CTX.Event(), self.queue()
        with filelock.locked(self.path, blocking=True):
            child = self.start(wait_blocking, str(self.path), started, results)
            self.assertTrue(started.wait(WAIT))
            time.sleep(12)
            parent_released_at = time.time()
        entered, child_entered_at = results.get(timeout=WAIT)
        child.join(WAIT)
        self.assertTrue(entered)
        self.assertGreaterEqual(child_entered_at, parent_released_at)


if __name__ == "__main__":
    unittest.main()
