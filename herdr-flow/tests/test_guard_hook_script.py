"""훅 스크립트(`hooks/pre_tool_use.py`)를 subprocess로 실행해 실제 출력 형식(종료 코드·stdout·stderr)을 검사한다."""
import json
import os
import subprocess
import sys
import unittest

import guardsupport
from guardsupport import GuardCase, TASK
from support import PLUGIN, spawn

SCRIPT = str(PLUGIN / 'hooks' / 'pre_tool_use.py')


class HookScriptTest(GuardCase):
    def run_script(self, payload, host='claude', env=None, raw=None, timeout=60):
        data = raw if raw is not None else json.dumps(guardsupport.subst(payload, self.mapping))
        env = self.env() if env is None else env
        env = dict(env, PYTHONUTF8='1')
        return spawn.run([sys.executable, SCRIPT, host], input=data.encode('utf-8'), env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)

    def call(self, tool='Bash', **tool_input):
        return {'session_id': 's', 'cwd': str(self.wt), 'hook_event_name': 'PreToolUse', 'tool_name': tool, 'tool_input': tool_input}

    def test_plain_session_exits_zero_silently_even_with_garbage_input(self):
        env = {key: os.environ[key] for key in ('PATH', 'SYSTEMROOT', 'SYSTEMDRIVE') if key in os.environ}
        for raw in ('', 'garbage', json.dumps(self.call(command='git push'))):
            done = self.run_script(None, env=env, raw=raw)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b'', b''), raw[:20])

    def test_other_herdr_sub_sessions_are_untouched(self):
        env = {key: os.environ[key] for key in ('PATH', 'SYSTEMROOT', 'SYSTEMDRIVE') if key in os.environ}
        env.update(HERDR_ENV='1', HERDR_CREW_ROLE='sub')
        done = self.run_script(self.call(command='git push'), env=env)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b'', b''))

    def test_applicable_garbage_is_blocked(self):
        for raw in ('', 'garbage', '[]'):
            done = self.run_script(None, raw=raw)
            self.assertEqual(done.returncode, 2, raw)
            self.assertEqual(done.stdout, b'')
            self.assertIn('herdr-flow 보안 훅'.encode('utf-8'), done.stderr)

    def test_claude_allow_json_is_valid_utf8(self):
        self.open_queue()
        done = self.run_script(self.call(command='git status'))
        self.assertEqual((done.returncode, done.stderr), (0, b''))
        body = json.loads(done.stdout.decode('utf-8'))
        self.assertEqual(body['hookSpecificOutput']['permissionDecision'], 'allow')
        self.assertEqual(body['hookSpecificOutput']['hookEventName'], 'PreToolUse')

    def test_codex_allow_is_empty_success(self):
        self.open_queue()
        done = self.run_script(self.call(command='git status'), host='codex')
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b'', b''))

    def test_deny_is_exit_two_with_korean_reason_on_stderr(self):
        queue = self.open_queue()
        done = self.run_script(self.call('Write', file_path='{OTHER}/x', content='x'))
        self.assertEqual((done.returncode, done.stdout), (2, b''))
        self.assertIn('작업 폴더 밖'.encode('utf-8'), done.stderr)
        self.assertEqual(queue.task(TASK)['status'], 'NEEDS_HUMAN')  # 거부 목록(L3)이라 사람에게 넘어간다
        done = self.run_script(self.call(command='hflow queue add'))
        self.assertEqual(done.returncode, 2)  # (이미 NEEDS_HUMAN이라 진행 중이 아님으로 막힌다)

    def test_l3_through_the_script_records_needs_human(self):
        queue = self.open_queue()
        done = self.run_script(self.call(command='git push'))
        self.assertEqual(done.returncode, 2)
        self.assertEqual(queue.task(TASK)['status'], 'NEEDS_HUMAN')
        self.assertTrue((self.wt / queue.task(TASK)['decision_doc']).is_file())

    def test_missing_queue_is_blocked(self):
        # 큐가 없는 곳(HFLOW_DIR 미설정, 임시 폴더)에서 적용 대상이면 막는다
        env = self.env()
        env.pop('HFLOW_DIR')
        env['HFLOW_ROOT'] = str(self.other)
        payload = self.call(command='ls')
        payload['cwd'] = str(self.other)
        done = self.run_script(payload, env=env)
        self.assertEqual(done.returncode, 2)

    def test_import_failure_is_blocked(self):
        """플러그인 폴더가 깨져 hflow를 불러오지 못해도(훅이 죽어도) 적용 대상은 막힌다."""
        import shutil
        import tempfile
        from pathlib import Path
        broken = Path(tempfile.mkdtemp(prefix='hflow-broken-'))
        self.addCleanup(shutil.rmtree, str(broken), True)
        (broken / 'hooks').mkdir()
        shutil.copy(SCRIPT, str(broken / 'hooks' / 'pre_tool_use.py'))
        (broken / 'hflow').mkdir()
        (broken / 'hflow' / '__init__.py').write_text('raise RuntimeError("부서짐")\n', encoding='utf-8')
        done = spawn.run([sys.executable, str(broken / 'hooks' / 'pre_tool_use.py'), 'claude'], input=b'{}', env=self.env(),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        self.assertEqual(done.returncode, 2)
        self.assertIn(b'RuntimeError', done.stderr)

    def test_syntax_error_in_hflow_is_blocked(self):
        import shutil
        import tempfile
        from pathlib import Path
        broken = Path(tempfile.mkdtemp(prefix='hflow-broken-'))
        self.addCleanup(shutil.rmtree, str(broken), True)
        (broken / 'hooks').mkdir()
        shutil.copy(SCRIPT, str(broken / 'hooks' / 'pre_tool_use.py'))
        (broken / 'hflow').mkdir()
        (broken / 'hflow' / '__init__.py').write_text('def (:\n', encoding='utf-8')
        done = spawn.run([sys.executable, str(broken / 'hooks' / 'pre_tool_use.py'), 'claude'], input=b'{}', env=self.env(),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        self.assertEqual(done.returncode, 2)

    def test_non_applicable_never_imports_hflow(self):
        """비적용 세션은 hflow를 불러오지 않는다: 깨진 플러그인 폴더여도 통과한다."""
        import shutil
        import tempfile
        from pathlib import Path
        broken = Path(tempfile.mkdtemp(prefix='hflow-broken-'))
        self.addCleanup(shutil.rmtree, str(broken), True)
        (broken / 'hooks').mkdir()
        shutil.copy(SCRIPT, str(broken / 'hooks' / 'pre_tool_use.py'))
        (broken / 'hflow').mkdir()
        (broken / 'hflow' / '__init__.py').write_text('def (:\n', encoding='utf-8')
        env = {key: os.environ[key] for key in ('PATH', 'SYSTEMROOT', 'SYSTEMDRIVE') if key in os.environ}
        done = spawn.run([sys.executable, str(broken / 'hooks' / 'pre_tool_use.py'), 'claude'], input=b'{}', env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b'', b''))


if __name__ == '__main__':
    unittest.main()
