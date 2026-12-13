"""2차 검토·실사용 시험 결함 재현(세션·관문): 신원 확인 뒤 종료(M7), herdr 한도 판정(M9), 창 분류, pyc(D4), 점검 사유(D5)."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

import gsupport
import support
from support import spawn
from hflow import guard_hosts, herdr_backend, sessions, util
from hflow.merge_gate import MergeGate
from test_sessions import COMMAND, FakeHerdr, SpecMixin


class ProcessIdentityTest(SpecMixin, unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='hflow-id-')).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_a_reused_pid_is_not_killed(self):
        # 새 그룹으로 띄운다. 그렇지 않으면 마지막 terminate의 killpg가 시험을 돌리는 프로세스 그룹까지 SIGKILL한다(Linux)
        other = spawn.popen([sys.executable, '-c', 'import time; time.sleep(30)'], group=True)
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        backend = sessions.HeadlessBackend(COMMAND)
        for ref in ('pid:%d' % other.pid, 'pid:%d:12345' % other.pid):
            self.assertFalse(backend.terminate(ref))
        time.sleep(0.3)
        self.assertIsNone(other.poll())
        self.assertTrue(backend.terminate('pid:%d:%s' % (other.pid, util.process_start(other.pid))))
        other.wait(timeout=10)

    def test_a_reused_pane_is_not_closed(self):
        herdr = FakeHerdr()
        backend = sessions.HerdrBackend(herdr)
        herdr.agent_name = 'someone-else'
        self.assertFalse(backend.terminate('pane:p9|wtest-p9-claude-a-abc123'))
        self.assertNotIn(['pane', 'close', 'p9'], herdr.commands)
        self.assertFalse(backend.terminate('pane:p9'))
        herdr.agent_name = 'wtest-p9-claude-a-abc123'
        self.assertTrue(backend.terminate('pane:p9|wtest-p9-claude-a-abc123'))
        self.assertIn(['pane', 'close', 'p9'], herdr.commands)


class HerdrScreenTest(SpecMixin, unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='hflow-hs-')).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.addCleanup(os.environ.__setitem__, 'HERDR_WORKSPACE_ID', os.environ.get('HERDR_WORKSPACE_ID', ''))
        os.environ['HERDR_WORKSPACE_ID'] = 'wtest'

    def handle(self, screen):
        herdr = FakeHerdr()
        handle = sessions.HerdrBackend(herdr).start(self.make_spec(tiers={'agents': {'claude-a': {'kind': 'claude', 'command': 'claude'}}}))
        now = [1000.0]
        handle.clock = lambda: now[0]
        herdr.screen = screen
        handle.activity()
        return handle, now

    def test_work_text_about_rate_limits_is_not_a_limit(self):
        handle, now = self.handle('> src/api/ratelimit.py 를 고쳤다. rate limit 미들웨어 테스트를 실행한다\n  try again later\n')
        now[0] += 600
        handle.activity()
        self.assertFalse(handle.limit_hit())

    def test_host_limit_message_needs_a_still_screen(self):
        handle, now = self.handle("  You've hit your limit · resets 5pm\n")
        for _ in range(3):
            now[0] += 2
            handle.activity()
        self.assertFalse(handle.limit_hit())
        now[0] += sessions.LIMIT_STILL
        handle.activity()
        self.assertTrue(handle.limit_hit())

    def test_no_free_pane_is_a_wait(self):
        full = herdr_backend.NoSlot('full')
        with mock.patch.object(herdr_backend, 'allocate_slot', side_effect=full), self.assertRaises(sessions.SessionWait) as caught:
            sessions.HerdrBackend(FakeHerdr()).start(self.make_spec())
        self.assertEqual(caught.exception.reason, 'NO_SLOT')

    def test_blocked_start_is_a_wait_and_names_the_trust_prompt(self):
        for screen, reason in (('Accessing workspace: x\n Yes, I trust this folder', 'TRUST_PROMPT'), ('Allow this?', 'BLOCKED')):
            herdr = FakeHerdr(blocked=True)
            herdr.screen = screen
            with self.assertRaises(sessions.SessionWait) as caught:
                sessions.HerdrBackend(herdr).start(self.make_spec(tiers={'agents': {'claude-a': {'kind': 'claude', 'command': 'claude'}}}))
            self.assertEqual(caught.exception.reason, reason)
            self.assertTrue(herdr.panes_alive, '승인 창이 뜬 패널은 닫지 않고 남긴다(사람이 눌러야 한다)')
            self.assertEqual(caught.exception.parked.pane, 'p9')
            self.assertFalse([c for c in herdr.commands if c[:2] == ['agent', 'send-keys']], '창을 대신 승인하지 않는다')


class PycTest(gsupport.RepoCase):
    def test_test_run_caches_are_not_a_scope_violation_and_are_not_trusted(self):
        tid, path = self.started()
        self.write('src/app.py', 'print("v2")\n', cwd=path)
        cache = path / 'docs' / '__pycache__'
        cache.mkdir(parents=True)
        (cache / 'x.cpython-314.pyc').write_bytes(b'0')
        self.finish(tid, ['src/app.py'])
        result = MergeGate(self.q, self.repo).run(tid)
        self.assertEqual(result.outcome, 'DONE', result.summary)
        self.assertNotIn('pycache', self.git('ls-tree', '-r', '--name-only', 'HEAD'))

    def test_acceptance_does_not_write_bytecode(self):
        check = '"%s" -c "import os,sys; sys.exit(0 if os.environ.get(\'PYTHONDONTWRITEBYTECODE\') == \'1\' else 1)"' % (
            Path(sys.executable).as_posix())
        tid, path = self.started(acceptance=check)
        self.write('src/app.py', 'print("v2")\n', cwd=path)
        self.finish(tid, ['src/app.py'])
        result = MergeGate(self.q, self.repo).run(tid)
        self.assertEqual(result.outcome, 'DONE', result.summary)


class LoadProbeReasonTest(unittest.TestCase):
    def test_missing_git_bash_is_named(self):
        line = json.dumps({'type': 'system', 'content': "Git Bash wasn't found, so a SessionStart hook ran in PowerShell."})
        script = 'print(%r)' % line
        problems = guard_hosts.load_probe([sys.executable, '-c', script], dict(os.environ), str(support.TESTS), timeout=10)
        self.assertIn('Git Bash', problems[0])


if __name__ == '__main__':
    unittest.main()
