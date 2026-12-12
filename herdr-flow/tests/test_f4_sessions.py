"""hf-f4 결함 재현(herdr 백엔드): 승인 창이 뜬 패널은 닫지 않고 남긴다(S2 F1). 가짜 herdr만 쓴다."""
import os
from pathlib import Path
import shutil
import tempfile
import unittest

import support  # noqa: F401
from hflow import herdr_backend, sessions
from test_sessions import SpecMixin

TIERS = {'agents': {'claude-a': {'kind': 'claude', 'command': 'claude'}}, 'tiers': {}, 'tasks': {}}


class PaneHerdr:
    """패널 하나가 있는 가짜 herdr. `status`는 에이전트 상태(blocked·idle·working), `agent`가 None이면 에이전트가 없다."""

    def __init__(self, screen='Accessing workspace: x\n Yes, I trust this folder'):
        self.commands = []
        self.screen = screen
        self.status = 'blocked'
        self.agent = None          # 이름이 정해지면 그 이름의 에이전트가 있다
        self.alive = True
        self.fail_get = False
        self.launched = False      # `pane run`으로 claude를 띄운 뒤에 에이전트가 있다
        self.panes = [{'pane_id': 'p9', 'tab_id': 't1'}]

    def run(self, args):
        self.commands.append(list(args))
        head = ' '.join(args[:2])
        if head == 'tab list':
            return {'result': {'tabs': [{'tab_id': 't1', 'label': 'subs'}]}}
        if head == 'pane list':
            return {'result': {'panes': list(self.panes)}}
        if head == 'pane process-info':
            return {'result': {'process_info': {'foreground_processes': [{'name': 'pwsh.exe'}]}}}
        if head == 'agent rename':
            self.agent = args[3]
            return {}
        if head == 'agent wait':
            return {'result': {'agent': {'agent_status': self.status}}}
        if head == 'pane run':
            self.launched = True
            return {}
        if head == 'agent get':
            if self.fail_get or not self.launched or not self.alive:
                raise RuntimeError('no agent')
            return {'result': {'agent': {'name': self.agent or 'unnamed', 'agent_status': self.status}}}
        if head == 'pane close':
            self.alive = False
        return {}

    def run_text(self, args):
        self.commands.append(list(args))
        if args[:2] == ['pane', 'read']:
            return (0, self.screen) if self.alive else (1, 'gone')
        if args[:2] == ['pane', 'list']:
            return (0, '"p9"') if self.alive else (0, '[]')
        return 0, ''

    def sent(self, *head):
        return [c for c in self.commands if c[:len(head)] == list(head)]


class KeptPaneTest(SpecMixin, unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='hflow-f4-')).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.addCleanup(os.environ.__setitem__, 'HERDR_WORKSPACE_ID', os.environ.get('HERDR_WORKSPACE_ID', ''))
        os.environ['HERDR_WORKSPACE_ID'] = 'wtest'
        self.herdr = PaneHerdr()
        self.backend = sessions.HerdrBackend(self.herdr)

    def blocked(self, screen=None):
        if screen is not None:
            self.herdr.screen = screen
        with self.assertRaises(sessions.SessionWait) as caught:
            self.backend.start(self.make_spec(tiers=TIERS))
        return caught.exception

    def test_blocked_pane_is_kept_open_and_handed_back_to_the_caller(self):
        wait = self.blocked()
        self.assertEqual(wait.reason, 'TRUST_PROMPT')
        self.assertTrue(self.herdr.alive)
        self.assertEqual(self.herdr.sent('pane', 'close'), [])
        self.assertEqual(self.herdr.sent('agent', 'send-keys'), [], '창을 대신 승인하지 않는다')
        self.assertEqual(self.herdr.sent('agent', 'prompt'), [], '승인 전에는 지시문을 보내지 않는다')
        self.assertEqual(wait.parked.pane, 'p9')
        self.assertTrue(wait.parked.ref.startswith('pane:p9|wtest-p9-claude-a-'), wait.parked.ref)

    def test_other_windows_are_kept_too(self):
        wait = self.blocked('Allow this tool?')
        self.assertEqual(wait.reason, 'BLOCKED')
        self.assertIsNotNone(wait.parked)
        self.assertTrue(self.herdr.alive)

    def test_check_waits_while_blocked_and_is_ready_after_a_person_pressed(self):
        parked = self.blocked().parked
        self.assertEqual(self.backend.check(parked), sessions.PARK_WAIT)
        self.herdr.status = 'working'
        self.assertEqual(self.backend.check(parked), sessions.PARK_WAIT, '아직 시작하는 중이다')
        self.herdr.status = 'idle'
        self.assertEqual(self.backend.check(parked), sessions.PARK_READY)

    def test_check_reports_a_closed_pane_and_a_vanished_agent(self):
        parked = self.blocked().parked
        self.herdr.alive = False
        self.assertEqual(self.backend.check(parked), sessions.PARK_GONE)
        self.herdr.alive = True
        self.herdr.launched = False  # 사람이 "No, exit"를 골라 claude가 끝났다
        states = [self.backend.check(parked) for _ in range(4)]
        self.assertEqual(states[0], sessions.PARK_WAIT, '한 번 못 읽은 것으로 닫지 않는다')
        self.assertEqual(states[-1], sessions.PARK_GONE)

    def test_resume_sends_the_brief_once_and_returns_a_live_handle(self):
        spec = self.make_spec(tiers=TIERS)
        with self.assertRaises(sessions.SessionWait) as caught:
            self.backend.start(spec)
        self.herdr.status = 'idle'
        handle = self.backend.resume(caught.exception.parked, spec)
        prompts = self.herdr.sent('agent', 'prompt')
        self.assertEqual(len(prompts), 1)
        self.assertIn(str(spec.prompt_file), prompts[0][3])
        self.assertEqual(handle.ref, caught.exception.parked.ref)
        self.assertIsNone(handle.exited())

    def test_discard_closes_only_a_pane_that_still_holds_our_agent(self):
        parked = self.blocked().parked
        self.backend.discard(parked)
        self.assertFalse(self.herdr.alive)
        other = PaneHerdr()
        other.agent = 'someone-else'
        self.assertFalse(sessions.HerdrBackend(other).terminate(parked.ref))
        self.assertEqual(other.sent('pane', 'close'), [])

    def test_a_kept_pane_is_not_given_to_another_session(self):
        """남겨 둔 패널은 에이전트가 떠 있어 빈 패널로 다시 배정되지 않고, subs 탭은 4개를 넘지 않는다."""
        self.herdr.panes = [{'pane_id': 'p%d' % i, 'tab_id': 't1', 'agent': 'x'} for i in range(1, 5)]
        with self.assertRaises(herdr_backend.NoSlot):
            herdr_backend.allocate_slot(self.herdr, str(self.tmp))
        self.assertEqual(self.herdr.sent('pane', 'split'), [])


if __name__ == '__main__':
    unittest.main()
