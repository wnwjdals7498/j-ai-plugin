"""Codex 호스트의 훅 출력이 Codex의 판정 규칙(`codexsupport.py`)을 통과하는가. 다른 호스트의 출력은 그대로인가."""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import codexsupport
import support
from support import PLUGIN, spawn

from hflow import context, guard

SCRIPT = PLUGIN / 'hooks' / 'session_start.py'
SPEC = importlib.util.spec_from_file_location('hflow_session_start', str(SCRIPT))
session_start = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(session_start)

# 안내문이 있는 갈래 전부: 이름 -> (환경 변수, 안내문에 있어야 하는 글)
BRANCHES = {
    'main': ({'HERDR_ENV': '1'}, 'herdr 안의 메인 세션이다'),
    'sub': ({'HERDR_ENV': '1', 'HERDR_CREW_ROLE': 'sub'}, 'herdr 서브 세션이다'),
    'daemon sub': ({'HFLOW_TASK': 'T-1', 'HERDR_CREW_ROLE': 'sub'}, '데몬 모드 서브 세션이다(작업 T-1)'),
    'daemon main': ({'HFLOW_ROLE': 'daemon-main'}, '비상주 메인이다'),
}


def run_script(script, host, env, data=b'{}'):
    base = {k: os.environ[k] for k in ('PATH', 'SYSTEMROOT') if k in os.environ}
    return spawn.run([sys.executable, '-B', str(script), host], input=data, capture_output=True,
                     env=dict(base, **env), timeout=60)


class CodexRuleTest(unittest.TestCase):
    """흉내 낸 규칙 자체: 실제 세션에서 본 오류가 그대로 나와야 한다."""

    def test_bracket_text_is_rejected_as_broken_json(self):
        self.assertEqual(codexsupport.session_start(0, '[herdr-flow] 안내\n'.encode('utf-8')),
                         ('failed', 'hook returned invalid session start JSON output', []))

    def test_plain_text_and_empty_output_pass(self):
        self.assertEqual(codexsupport.session_start(0, b'hello\n'), ('completed', None, ['hello']))
        self.assertEqual(codexsupport.session_start(0, b''), ('completed', None, []))

    def test_unknown_field_is_rejected(self):
        self.assertEqual(codexsupport.session_start(0, b'{"injectSteps": []}')[0], 'failed')


class SessionStartOutputTest(unittest.TestCase):
    def test_codex_accepts_every_branch_and_gets_the_notice(self):
        for name, (env, expected) in BRANCHES.items():
            with self.subTest(name):
                proc = run_script(SCRIPT, 'codex', env)
                status, error, contexts = codexsupport.session_start(proc.returncode, proc.stdout)
                self.assertEqual((status, error), ('completed', None), proc.stdout)
                self.assertEqual(contexts, [session_start.message('codex', env)])
                self.assertIn(expected, contexts[0])

    def test_codex_stays_silent_without_a_notice(self):
        proc = run_script(SCRIPT, 'codex', {})
        self.assertEqual((proc.returncode, proc.stdout), (0, b''))

    def test_other_hosts_keep_their_format(self):
        for name, (env, _expected) in BRANCHES.items():
            for host in ('claude', 'opencode'):
                with self.subTest('%s %s' % (name, host)):
                    self.assertEqual(run_script(SCRIPT, host, env).stdout.decode('utf-8'),
                                     session_start.message(host, env) + '\n')
            with self.subTest('%s agy' % name):
                notice = {'systemMessage': {'systemMessage': session_start.message('agy', env)}}
                self.assertEqual(run_script(SCRIPT, 'agy', env).stdout.decode('utf-8'),
                                 json.dumps({'injectSteps': [notice]}, ensure_ascii=False) + '\n')


class PreToolUseOutputTest(unittest.TestCase):
    SCRIPT = PLUGIN / 'hooks' / 'pre_tool_use.py'

    def judge(self, env, data):
        proc = run_script(self.SCRIPT, 'codex', env, data)
        return codexsupport.pre_tool_use(proc.returncode, proc.stdout, proc.stderr)

    def test_other_sessions_pass_silently(self):
        self.assertEqual(self.judge({}, b'not json'), 'passed')

    def test_task_session_blocks_with_a_reason_on_stderr(self):
        self.assertEqual(self.judge({'HFLOW_TASK': 'T-1'}, b'not json'), 'blocked')

    def test_allow_has_no_output_even_with_a_pending_notice(self):
        with tempfile.TemporaryDirectory() as flow:
            folder = Path(flow) / context.RUNS_DIR / 's1'
            folder.mkdir(parents=True)
            (folder / context.NOTICE_FILE).write_text(json.dumps({'text': '컨텍스트 안내'}), encoding='utf-8')
            env = {'HFLOW_DIR': flow, 'HFLOW_SESSION': 's1'}
            outcome = guard._relay(guard.allow_output('codex', '읽기'), 'codex', '{}', env)
            self.assertEqual((outcome.code, outcome.stdout, outcome.stderr), (0, '', ''))


if __name__ == '__main__':
    unittest.main()
