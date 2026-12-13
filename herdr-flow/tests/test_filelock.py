"""filelock: 상호 배제, 시간 제한, 동시에 처음 만드는 경쟁."""
from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest

import support  # noqa: F401
from hflow import filelock


class FileLockTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='hflow-l-'))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.path = self.tmp / 'sub' / 'merge.lock'

    def test_only_one_holder_at_a_time_even_when_created_concurrently(self):
        inside, peak, errors = [0], [0], []

        def work():
            try:
                with filelock.locked(self.path, timeout=30):
                    inside[0] += 1
                    peak[0] = max(peak[0], inside[0])
                    time.sleep(0.05)
                    inside[0] -= 1
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
        threads = [threading.Thread(target=work) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        self.assertEqual((errors, peak[0]), ([], 1))

    def test_times_out_while_held_and_works_after_release(self):
        with filelock.locked(self.path, timeout=5):
            started = time.monotonic()
            with self.assertRaises(filelock.LockTimeout):
                with filelock.locked(self.path, timeout=0.3):
                    pass
            self.assertLess(time.monotonic() - started, 5)
        with filelock.locked(self.path, timeout=1):
            pass

    def test_a_stale_lock_file_does_not_block(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(b'\0')
        with filelock.locked(self.path, timeout=1):
            pass


if __name__ == '__main__':
    unittest.main()
