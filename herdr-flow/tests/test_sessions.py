"""세션 백엔드: headless는 가짜 `claude`(실제 자식 프로세스)로, herdr는 가짜 herdr 객체로 시험한다. 실제 LLM·herdr는 쓰지 않는다."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest

import support
from hflow import sessions, watcher

FAKE = str(support.TESTS / '_fake_claude.py')
COMMAND = json.dumps([sys.executable, FAKE])


class SpecMixin:
    def make_spec(self, **overrides):
        base = dict(session_id='S-1', role='sub', task_id='T-001', cwd=self.tmp, env=dict(os.environ, HFLOW_TASK='T-001', FAKE_RECORD=str(self.tmp / 'rec.json')),
                    env_extra={'HFLOW_TASK': 'T-001', 'HERDR_CREW_ROLE': 'sub'}, prompt='지시문 본문 한글\n', prompt_file=self.tmp / 'prompt.md',
                    agent='claude-a', model='m1', config={'kind': 'claude', 'command': 'claude'}, tiers={'agents': {'claude-a': {'kind': 'claude', 'command': 'claude'}}},
                    extra_args=['--allowedTools', 'Read'], label='T-001', log_dir=self.tmp / 'log')
        base.update(overrides)
        return sessions.SessionSpec(**base)

    def wait_exit(self, handle, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            code = handle.exited()
            if code is not None:
                return code
            time.sleep(0.05)
        self.fail('프로세스가 끝나지 않았다')


class HeadlessTest(SpecMixin, unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='hflow-s-')).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.backend = sessions.HeadlessBackend(COMMAND)

    def test_argv_loads_the_plugin_hooks_and_streams_json(self):
        argv, _ = self.backend.argv(self.make_spec())
        self.assertEqual(argv[:2], [sys.executable, FAKE])
        for flag in ('-p', '--verbose', '--plugin-dir', '--allowedTools'):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index('--output-format') + 1], 'stream-json')
        self.assertEqual(argv[argv.index('--model') + 1], 'm1')
        plugin = Path(argv[argv.index('--plugin-dir') + 1])
        self.assertTrue((plugin / 'hooks' / 'hooks.json').is_file(), '플러그인 폴더를 가리켜야 훅이 로드된다')
        self.assertNotIn('--bare', argv)

    def test_default_command_comes_from_the_agent_config(self):
        argv, _ = sessions.HeadlessBackend().argv(self.make_spec())
        self.assertEqual(argv[0], 'claude')

    def test_prompt_env_and_cwd_reach_the_child_and_output_counts_as_activity(self):
        handle = self.backend.start(self.make_spec())
        self.assertEqual(self.wait_exit(handle), 0)
        self.assertEqual(handle.activity(), 3)
        record = json.loads((self.tmp / 'rec.json').read_text(encoding='utf-8'))
        self.assertEqual(record['prompt'], '지시문 본문 한글\n')
        self.assertEqual(record['env']['HFLOW_TASK'], 'T-001')
        self.assertEqual(os.path.realpath(record['cwd']), os.path.realpath(str(self.tmp)))
        self.assertIn('--plugin-dir', record['argv'])
        log = (self.tmp / 'log' / sessions.OUTPUT_LOG).read_text(encoding='utf-8')
        self.assertEqual(len(log.strip().splitlines()), 3)
        self.assertTrue(handle.ref.startswith('pid:'))
        handle.close()

    def test_silent_process_is_killed(self):
        handle = self.backend.start(self.make_spec(env=dict(os.environ, FAKE_MODE='silent')))
        time.sleep(0.5)
        self.assertIsNone(handle.exited())
        self.assertEqual(handle.activity(), 0)
        started = time.time()
        handle.kill()
        self.assertLess(time.time() - started, 15)
        self.assertIsNotNone(handle.exited())
        handle.close()

    def test_limit_is_judged_only_after_a_failed_exit(self):
        failing = self.backend.start(self.make_spec(env=dict(os.environ, FAKE_MODE='limit')))
        self.assertEqual(self.wait_exit(failing), 1)
        self.assertTrue(failing.limit_hit())
        failing.close()
        chatty = self.backend.start(self.make_spec(env=dict(os.environ, FAKE_MODE='chatty')))
        self.assertEqual(self.wait_exit(chatty), 0)
        self.assertFalse(chatty.limit_hit(), '작업 내용에 "usage limit" 글자가 있어도 성공한 세션은 한도가 아니다')
        chatty.close()

    def test_stream_usage_lines_are_the_context_measurement(self):
        handle = self.backend.start(self.make_spec(env=dict(os.environ, FAKE_MODE='usage')))
        self.assertEqual(self.wait_exit(handle), 0)
        reading = handle.context()
        self.assertEqual((reading.tokens, reading.output), (40103, 9), '마지막 주 대화 턴 하나의 값이다(서브에이전트·result의 누적값이 아니다)')
        self.assertIsNone(handle.unmeasurable)
        handle.close()

    def test_no_usage_lines_means_no_reading(self):
        handle = self.backend.start(self.make_spec())
        self.assertEqual(self.wait_exit(handle), 0)
        self.assertIsNone(handle.context())
        handle.close()

    def test_missing_executable_is_a_start_error(self):
        backend = sessions.HeadlessBackend(json.dumps(['hflow-no-such-program-xyz']))
        with self.assertRaises(sessions.SessionStartError):
            backend.start(self.make_spec())

    def test_terminate_stale_process_by_ref(self):
        handle = self.backend.start(self.make_spec(env=dict(os.environ, FAKE_MODE='silent')))
        self.assertIsNone(handle.exited())
        self.backend.terminate(handle.ref)
        self.wait_exit(handle)
        handle.close()
        self.backend.terminate('pid:notanumber')
        self.backend.terminate('pane:p1')

    def test_split_command(self):
        self.assertEqual(sessions.split_command('["a b", "c"]'), ['a b', 'c'])
        self.assertEqual(sessions.split_command('claude --foo'), ['claude', '--foo'])
        with self.assertRaises(ValueError):
            sessions.split_command('[]')

    def test_backend_choice(self):
        self.assertEqual(sessions.choose_backend('', {'HERDR_ENV': '1'}).name, 'herdr')
        self.assertEqual(sessions.choose_backend('', {}).name, 'headless')
        self.assertEqual(sessions.choose_backend('headless', {'HERDR_ENV': '1'}).name, 'headless')
        self.assertEqual(sessions.choose_backend('herdr', {}, herdr=object()).name, 'herdr')


class FakeHerdr:
    """herdr 명령을 기록하고 미리 정한 답을 준다."""

    def __init__(self, blocked=False):
        self.commands = []
        self.screen = 'booting'
        self.blocked = blocked
        self.panes_alive = True

    def run(self, args):
        self.commands.append(list(args))
        head = ' '.join(args[:2])
        if head == 'tab list':
            return {'result': {'tabs': []}}
        if head == 'tab create':
            return {'result': {'root_pane': {'pane_id': 'p9'}}}
        if head == 'pane process-info':
            return {'result': {'process_info': {'foreground_processes': [{'name': 'pwsh.exe'}]}}}
        if head == 'agent wait':
            return {'result': {'agent': {'agent_status': 'blocked' if self.blocked else 'idle'}}}
        if head == 'agent get' and getattr(self, 'agent_name', None):
            return {'result': {'agent': {'name': self.agent_name}}}
        if head == 'pane close':
            self.panes_alive = False
        return {}

    def run_text(self, args):
        self.commands.append(list(args))
        if args[:2] == ['pane', 'read']:
            return (0, self.screen) if self.panes_alive else (1, 'gone')
        if args[:2] == ['pane', 'list']:
            return 0, '"p9"' if self.panes_alive else '[]'
        return 0, ''


class HerdrBackendTest(SpecMixin, unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='hflow-h-')).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.addCleanup(os.environ.__setitem__, 'HERDR_WORKSPACE_ID', os.environ.get('HERDR_WORKSPACE_ID', ''))
        os.environ['HERDR_WORKSPACE_ID'] = 'wtest'

    def spec(self, **kw):
        tiers = {'agents': {'claude-a': {'kind': 'claude', 'command': 'claude'}}, 'tiers': {}, 'tasks': {}}
        return self.make_spec(tiers=tiers, **kw)

    def test_start_launches_in_a_slot_with_env_plugin_dir_and_sends_the_brief(self):
        herdr = FakeHerdr()
        backend = sessions.HerdrBackend(herdr)
        handle = backend.start(self.spec())
        flat = [' '.join(c) for c in herdr.commands]
        run = next(c for c in herdr.commands if c[:2] == ['pane', 'run'])
        line = run[3]
        self.assertIn('HFLOW_TASK', line)
        self.assertIn('HERDR_CREW_ROLE', line)
        self.assertIn('--allowedTools', line)
        self.assertIn(str(self.tmp), line)
        prompt = next(c for c in herdr.commands if c[:2] == ['agent', 'prompt'])
        self.assertIn(str(self.tmp / 'prompt.md'), prompt[3])
        self.assertTrue(any(f.startswith('tab create') for f in flat))
        self.assertTrue(handle.ref.startswith('pane:p9|wtest-p9-claude-a-'), handle.ref)

    def test_marker_means_done_and_gone_pane_means_exit(self):
        herdr = FakeHerdr()
        handle = sessions.HerdrBackend(herdr).start(self.spec())
        self.assertEqual(handle.activity(), 1)
        self.assertIsNone(handle.exited())
        self.assertEqual(handle.activity(), 1, '화면이 같으면 활동이 아니다')
        herdr.screen = 'booting\nCREW-DONE T-001\n'
        self.assertEqual(handle.activity(), 2)
        self.assertEqual(handle.exited(), 0)
        herdr2 = FakeHerdr()
        handle2 = sessions.HerdrBackend(herdr2).start(self.spec())
        herdr2.panes_alive = False
        handle2.activity()
        self.assertEqual(handle2.exited(), 1)

    def test_main_session_unsets_the_sub_marker(self):
        herdr = FakeHerdr()
        spec = self.spec(role='main', task_id=None, label='S-1', env_extra={'HERDR_CREW_ROLE': None, 'HFLOW_ROLE': 'daemon-main'})
        sessions.HerdrBackend(herdr).start(spec)
        line = next(c for c in herdr.commands if c[:2] == ['pane', 'run'])[3]
        self.assertIn('HFLOW_ROLE', line)
        self.assertRegex(line, r'Remove-Item Env:HERDR_CREW_ROLE|-u HERDR_CREW_ROLE|set "HERDR_CREW_ROLE="')
        tab = next(c for c in herdr.commands if c[:2] == ['tab', 'create'])
        self.assertNotIn('HERDR_CREW_ROLE=sub', tab)

    def test_blocked_agent_keeps_the_pane_and_waits_for_a_person(self):
        herdr = FakeHerdr(blocked=True)
        with self.assertRaises(sessions.SessionWait) as caught:
            sessions.HerdrBackend(herdr).start(self.spec())
        self.assertTrue(herdr.panes_alive, '창이 뜬 패널을 닫으면 사람이 누를 수 없다')
        self.assertIsNotNone(caught.exception.parked)

    def test_kill_closes_the_pane(self):
        herdr = FakeHerdr()
        handle = sessions.HerdrBackend(herdr).start(self.spec())
        handle.kill()
        self.assertIn(['pane', 'close', 'p9'], herdr.commands)

    def test_marker_regex_matches_the_watcher(self):
        self.assertTrue(watcher.has_marker('x\n● CREW-DONE T-001\n', watcher.marker_re('DONE', 'T-001')))


if __name__ == '__main__':
    unittest.main()


class HerdrContextTest(SpecMixin, unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='hflow-hc-')).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.addCleanup(os.environ.__setitem__, 'HERDR_WORKSPACE_ID', os.environ.get('HERDR_WORKSPACE_ID', ''))
        os.environ['HERDR_WORKSPACE_ID'] = 'wtest'

    def start(self, kind='claude'):
        tiers = {'agents': {'claude-a': {'kind': kind, 'command': kind}}, 'tiers': {}, 'tasks': {}}
        spec = self.make_spec(tiers=tiers, config={'kind': kind, 'command': kind})
        return sessions.HerdrBackend(FakeHerdr()).start(spec)

    def test_claude_panel_is_measured_from_the_transcript_the_hook_reported(self):
        (self.tmp / 'log').mkdir(exist_ok=True)      # 데몬이 세션 폴더를 먼저 만든다
        handle = self.start()
        self.assertIsNone(handle.context(), '훅이 아직 경로를 알리지 않았다')
        transcript = self.tmp / 'session.jsonl'
        line = {'type': 'assistant', 'message': {'usage': {'input_tokens': 1, 'cache_creation_input_tokens': 10, 'cache_read_input_tokens': 1000, 'output_tokens': 5}}}
        transcript.write_text(json.dumps(line) + '\n', encoding='utf-8')
        (self.tmp / 'log' / 'transcript.path').write_text(str(transcript), encoding='utf-8')
        self.assertEqual(handle.context().tokens, 1011)
        (self.tmp / 'log' / 'transcript.path').write_text('/etc/passwd', encoding='utf-8')
        self.assertIsNone(handle.context(), 'jsonl이 아닌 경로는 읽지 않는다')

    def test_other_hosts_cannot_be_measured_and_say_why(self):
        handle = self.start('codex')
        self.assertIn('codex', handle.unmeasurable)
        self.assertIsNone(handle.context())
