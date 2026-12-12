"""hf-f5 D3 재현: 메인 패널이 `CREW-DONE`을 찍지 않으면 데몬이 완료를 `IDLE_TIMEOUT`(600초)에야 안다.

herdr가 알려 주는 `agent_status`(idle·done)를 메인·권한 메인 패널의 완료 판정에 쓴다. 일찍 죽이지 않도록 조건을 둔다:
  - 일을 하는(working·blocked) 모습을 한 번 본 뒤에만(지시문을 받기 전의 idle로 끝내지 않는다)
  - idle·done이 `MAIN_DONE_IDLE`초 동안 이어지고 그동안 화면이 그대로일 때
  - 패널의 에이전트가 우리가 띄운 이름일 때, 상태를 읽을 수 있을 때
서브는 이 판정을 쓰지 않는다(표지 또는 패널 종료만).
"""
import os
from pathlib import Path
import shutil
import tempfile
import unittest

import dsupport
import support  # noqa: F401
from hflow import params as params_mod, sessions
from test_sessions import SpecMixin
from test_f4_sessions import PaneHerdr

TIERS = {'agents': {'claude-a': {'kind': 'claude', 'command': 'claude'}}, 'tiers': {}, 'tasks': {}}


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class DoneByStatusTest(SpecMixin, unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='hflow-f5d-')).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.addCleanup(os.environ.__setitem__, 'HERDR_WORKSPACE_ID', os.environ.get('HERDR_WORKSPACE_ID', ''))
        os.environ['HERDR_WORKSPACE_ID'] = 'wtest'
        self.herdr = PaneHerdr(screen='booting')
        self.herdr.status = 'idle'
        self.clock = Clock()

    def handle(self, role='main', done_idle=30, **kw):
        spec = self.make_spec(tiers=TIERS, role=role, task_id=None if role != 'sub' else 'T-001', label='S-1' if role != 'sub' else 'T-001',
                              done_idle=done_idle, **kw)
        handle = sessions.HerdrBackend(self.herdr).start(spec)
        handle.clock = self.clock
        return handle

    def poll(self, handle, seconds=0, screen=None):
        self.clock.advance(seconds)
        if screen is not None:
            self.herdr.screen = screen
        handle.activity()
        return handle.exited()

    def test_main_is_done_when_the_agent_stays_idle_after_working(self):
        handle = self.handle()
        self.herdr.status = 'working'
        self.assertIsNone(self.poll(handle, 2, 'working...'))
        self.herdr.status = 'done'
        self.assertIsNone(self.poll(handle, 2, 'finished\n'), '막 끝난 순간에 바로 끝내지 않는다')
        self.assertIsNone(self.poll(handle, 20))
        self.assertEqual(self.poll(handle, 11), 0, '30초 넘게 가만히 있으면 완료')

    def test_idle_status_counts_like_done(self):
        handle = self.handle()
        self.herdr.status = 'working'
        self.poll(handle, 1, 'a')
        self.herdr.status = 'idle'
        self.poll(handle, 1, 'b')
        self.assertEqual(self.poll(handle, 31), 0)

    def test_never_ends_a_pane_that_was_only_idle_before_the_brief(self):
        handle = self.handle()
        for _ in range(10):
            self.assertIsNone(self.poll(handle, 60), '일하는 모습을 보기 전에는 완료로 보지 않는다')

    def test_back_to_work_resets_the_wait(self):
        handle = self.handle()
        self.herdr.status = 'working'
        self.poll(handle, 1, 'a')
        self.herdr.status = 'done'
        self.poll(handle, 25, 'b')
        self.herdr.status = 'working'
        self.assertIsNone(self.poll(handle, 2, 'c'))
        self.herdr.status = 'done'
        self.assertIsNone(self.poll(handle, 0), '여기서부터 다시 센다')
        self.assertIsNone(self.poll(handle, 20))
        self.assertIsNone(self.poll(handle, 5))
        self.assertEqual(self.poll(handle, 6), 0)

    def test_screen_change_while_idle_resets_the_wait(self):
        handle = self.handle()
        self.herdr.status = 'working'
        self.poll(handle, 1, 'a')
        self.herdr.status = 'done'
        self.poll(handle, 1, 'b')
        self.assertIsNone(self.poll(handle, 25, 'b'))
        self.assertIsNone(self.poll(handle, 25, 'c'), '화면이 바뀌었다(스트림 중일 수 있다)')
        self.assertIsNone(self.poll(handle, 25, 'c'))
        self.assertEqual(self.poll(handle, 10), 0)

    def test_blocked_agent_is_never_done(self):
        handle = self.handle()
        self.herdr.status = 'working'
        self.poll(handle, 1, 'a')
        self.herdr.status = 'blocked'
        for _ in range(10):
            self.assertIsNone(self.poll(handle, 30, 'permission?'))

    def test_unreadable_status_or_foreign_agent_is_never_done(self):
        handle = self.handle()
        self.herdr.status = 'working'
        self.poll(handle, 1, 'a')
        self.herdr.status = 'done'
        self.poll(handle, 1, 'b')
        self.herdr.fail_get = True
        self.assertIsNone(self.poll(handle, 100))
        self.herdr.fail_get = False
        self.herdr.agent = 'someone-else'
        self.assertIsNone(self.poll(handle, 100))

    def test_marker_still_ends_immediately(self):
        handle = self.handle()
        self.herdr.status = 'working'
        self.poll(handle, 1, 'a')
        self.assertEqual(self.poll(handle, 1, 'a\nCREW-DONE S-1\n'), 0)

    def test_sub_never_uses_the_status(self):
        handle = self.handle(role='sub')
        before = len([c for c in self.herdr.commands if c[:2] == ['agent', 'get']])
        self.herdr.status = 'working'
        self.poll(handle, 1, 'a')
        self.herdr.status = 'done'
        self.poll(handle, 1, 'b')
        self.assertIsNone(self.poll(handle, 500))
        self.assertEqual(len([c for c in self.herdr.commands if c[:2] == ['agent', 'get']]), before, '서브는 상태를 묻지도 않는다')

    def test_perm_main_is_covered_too(self):
        handle = self.handle(role='perm')
        self.herdr.status = 'working'
        self.poll(handle, 1, 'a')
        self.herdr.status = 'done'
        self.poll(handle, 1, 'b')
        self.assertEqual(self.poll(handle, 40), 0)

    def test_disabled_when_the_setting_is_zero(self):
        handle = self.handle(done_idle=0)
        self.herdr.status = 'working'
        self.poll(handle, 1, 'a')
        self.herdr.status = 'done'
        self.poll(handle, 1, 'b')
        self.assertIsNone(self.poll(handle, 1000))


class DaemonPassesTheSettingTest(dsupport.DaemonCase):
    def test_default_setting_is_short_enough_and_below_the_idle_timeout(self):
        p = params_mod.load(None, {})
        self.assertGreaterEqual(p['MAIN_DONE_IDLE'], 10)
        self.assertLess(p['MAIN_DONE_IDLE'], p['IDLE_TIMEOUT'])

    def test_main_and_perm_specs_get_it_and_subs_do_not(self):
        tid = self.commit_spec_task()
        self.backend.mains = [lambda ctx: iter(())]
        self.until(lambda: self.status(tid) == 'DONE', what='서브 완료')
        self.until(lambda: self.backend.main_specs(), advance=30, what='메인')
        self.assertTrue(self.backend.sub_specs(tid))
        for spec in self.backend.sub_specs(tid):
            self.assertEqual(spec.done_idle, 0)
        for spec in self.backend.main_specs():
            self.assertEqual(spec.done_idle, self.d.p['MAIN_DONE_IDLE'])


if __name__ == '__main__':
    unittest.main()
