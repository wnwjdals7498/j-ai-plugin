"""`hflow daemon|start|decide|status` 사용자 진입점과 요구 문서 분할."""
import io
import json
import os
from pathlib import Path
import sys
import threading
import time

import gsupport
import qsupport
import support  # noqa: F401
from support import spawn
from hflow import cli, daemon as daemon_mod, daemon_cli, plan_docs, scope
from hflow.util import process_start

DOC = """# 요구 문서

머리말 한 줄.

## 인증
로그인 기능을 만든다.

### 세부
토큰 갱신 포함.

## 결제
결제 모듈을 만든다.
"""


class CliCase(gsupport.RepoCase):
    def call(self, fn, *argv, env=None, expect=0):
        out, err = io.StringIO(), io.StringIO()
        code = fn(list(argv), env=env or self.env, cwd=self.repo, out=out, err=err)
        if expect is not None:
            self.assertEqual(code, expect, out.getvalue() + err.getvalue())
        return out.getvalue(), err.getvalue()

    def write_doc(self, text=DOC, name='요구사항.md'):
        path = self.tmp / name
        path.write_text(text, encoding='utf-8')
        return str(path)


class SplitTest(CliCase):
    def test_split_by_headings(self):
        secs = plan_docs.split_markdown(DOC, 20000)
        self.assertEqual(len(secs), 1)   # 최상위 제목 하나 -> 한 구역
        self.assertEqual([s.title for s in plan_docs.split_markdown(DOC, 60)], ['요구 문서', '인증', '결제'])
        secs = plan_docs.split_markdown(DOC, 30)
        self.assertEqual([s.title for s in secs], ['요구 문서', '인증', '세부', '결제'])
        self.assertEqual((secs[1].start, secs[1].end), (5, 7))

    def test_every_section_respects_the_limit(self):
        text = '# A\n\n' + '\n\n'.join('문단 %d ' % i + '가' * 200 for i in range(30)) + '\n\n## B\n' + 'x' * 1000 + '\n'
        for limit in (500, 1000, 3000):
            secs = plan_docs.split_markdown(text, limit)
            self.assertTrue(all(len(s) <= limit for s in secs), [len(s) for s in secs])
            joined = '\n'.join(s.text for s in secs)
            self.assertIn('문단 29', joined)

    def test_code_fence_headings_are_not_sections(self):
        text = '# A\n```\n# not a heading\n```\n## B\nb\n'
        self.assertEqual([s.title for s in plan_docs.split_markdown(text, 30)], ['A', 'B'])

    def test_empty_doc_has_no_sections(self):
        self.assertEqual(plan_docs.split_markdown(' \n\n', 100), [])


class StartTest(CliCase):
    def test_start_registers_plan_tasks_and_specs(self):
        out, _ = self.call(daemon_cli.main_start, self.write_doc(), '--no-daemon', '--section-chars', '30')
        tasks = self.q.tasks()
        self.assertEqual(len(tasks), 4)
        self.assertTrue(all(t['type'] == 'PLAN' and t['status'] == 'PENDING' for t in tasks))
        first = tasks[1]
        spec = self.repo / first['spec_path']
        self.assertTrue(spec.is_file())
        text = spec.read_text(encoding='utf-8')
        self.assertIn('로그인 기능을 만든다', text)
        self.assertIn('queue propose', text)
        self.assertIn('줄 5~7', text)
        self.assertNotIn('.herdr-flow', first['spec_path'], '큐 폴더는 서브가 읽을 수 없다')
        # 범위는 outputs/ 아래(RESEARCH·PLAN 예외 규칙)이고 서로 겹치지 않는다
        scopes = [t['target_scope'] for t in tasks]
        self.assertTrue(all(s[0].startswith('outputs/') for s in scopes))
        self.assertFalse(any(scope.overlaps(a, b) for i, a in enumerate(scopes) for b in scopes[i + 1:]))
        event = self.q.events(type='DOCUMENT_REGISTERED')[0]
        self.assertEqual(event['payload']['sections'], 4)
        self.assertIn('4개 구역', out)
        # 저장소를 더럽히지 않는다
        self.assertEqual(self.git('status', '--porcelain'), '')

    def test_size_budget_comes_from_section_length_not_model_tier(self):
        self.call(daemon_cli.main_start, self.write_doc('# 큰 문서\n' + '가' * 9500 + '\n'), '--no-daemon', '--section-chars', '20000')
        self.assertEqual(self.q.tasks()[0]['size_budget'], 'L')

    def test_bad_documents_are_rejected(self):
        self.call(daemon_cli.main_start, str(self.tmp / 'none.md'), '--no-daemon', expect=2)
        bad = self.tmp / 'bad.md'
        bad.write_bytes(b'\xff\xfe\x00\x00')
        self.call(daemon_cli.main_start, str(bad), '--no-daemon', expect=2)
        empty = self.write_doc('  \n', 'empty.md')
        self.call(daemon_cli.main_start, empty, '--no-daemon', expect=2)
        self.assertEqual(self.q.tasks(), [])

    def test_sub_sessions_cannot_use_daemon_mode_commands(self):
        sub_env = dict(self.env, HERDR_CREW_ROLE='sub', HFLOW_TASK='T-001')
        for fn, args in ((daemon_cli.main_start, ['x.md']), (daemon_cli.main_decide, []), (daemon_cli.main_status, []),
                         (daemon_cli.main_daemon, ['stop'])):
            self.call(fn, *args, env=sub_env, expect=4)


class DecideTest(CliCase):
    def needs_human(self):
        tid = self.new_task()
        self.lease(tid)
        doc = self.write('.hflow/decisions/%s.md' % tid, '# 결정 문서\n## 질문\nA냐 B냐\n')
        self.q.human(tid, doc='.hflow/decisions/%s.md' % tid, summary='저장소 형식', actor=__import__('hflow.queue_ops', fromlist=['x']).DAEMON)
        return tid

    def test_list_show_and_record_decision(self):
        tid = self.needs_human()
        out, _ = self.call(daemon_cli.main_decide)
        self.assertIn(tid, out)
        self.assertIn('저장소 형식', out)
        shown, _ = self.call(daemon_cli.main_decide, tid, '--show')
        self.assertIn('A냐 B냐', shown)
        out, _ = self.call(daemon_cli.main_decide, tid, 'B로 간다')
        self.assertIn('기록했다', out)
        task = self.q.task(tid)
        self.assertEqual(task['human_decision'], 'B로 간다')
        self.assertEqual(task['status'], 'NEEDS_HUMAN', '재개는 메인이 requeue로 한다')
        self.assertEqual(len(self.q.events(type='HUMAN_DECISION_RECEIVED')), 1)
        listing, _ = self.call(daemon_cli.main_decide)
        self.assertIn('결정 입력됨', listing)

    def test_decision_from_file_and_json_list(self):
        tid = self.needs_human()
        path = self.tmp / 'decision.txt'
        path.write_text('파일로 준 결정\n', encoding='utf-8')
        self.call(daemon_cli.main_decide, tid, '--file', str(path))
        self.assertEqual(self.q.task(tid)['human_decision'], '파일로 준 결정')
        data = json.loads(self.call(daemon_cli.main_decide, '--json')[0])
        self.assertEqual(data['needs_human'][0]['task_id'], tid)

    def test_only_waiting_tasks_can_be_decided(self):
        tid = self.new_task()
        _, err = self.call(daemon_cli.main_decide, tid, '결정', expect=2)
        self.assertIn('NOT_WAITING', err)
        out, _ = self.call(daemon_cli.main_decide)
        self.assertIn('기다리는 작업이 없다', out)


class StatusTest(CliCase):
    def test_status_text_and_json(self):
        self.new_task()
        out, _ = self.call(daemon_cli.main_status)
        self.assertIn('데몬: 멈춰 있음', out)
        self.assertIn('PENDING=1', out)
        data = json.loads(self.call(daemon_cli.main_status, '--json')[0])
        self.assertFalse(data['daemon']['running'])
        self.assertEqual(data['counts']['PENDING'], 1)

    def test_dispatch_through_hflow_entry(self):
        script = support.PLUGIN / 'scripts' / 'hflow.py'
        done = spawn.run([sys.executable, str(script), 'status'], cwd=str(self.repo), env=qsupport.clean_env(**{
            k: v for k, v in self.env.items() if k.startswith('HFLOW_')}), capture_output=True, encoding='utf-8')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('데몬:', done.stdout)


class DaemonProcessTest(CliCase):
    def setUp(self):
        super().setUp()
        self.env = dict(self.env, HFLOW_DAEMON_TICK='1', HERDR_CREW_HOME=str(self.tmp / 'crewhome'), XDG_STATE_HOME=str(self.tmp / 'state'))

    def test_foreground_daemon_runs_stops_on_request_and_holds_the_lock(self):
        flow = self.q.flow
        results = {}

        def target():
            results['code'] = daemon_cli.main_daemon(['start', '--foreground'], env=self.env, cwd=self.repo,
                                                     out=io.StringIO(), err=io.StringIO())
        thread = threading.Thread(target=target)
        thread.start()
        deadline = time.time() + 20
        while time.time() < deadline and not daemon_mod.is_running(flow):
            time.sleep(0.1)
        self.assertTrue(daemon_mod.is_running(flow))
        out, _ = self.call(daemon_cli.main_daemon, 'start')
        self.assertIn('이미 돌고 있다', out)
        status, _ = self.call(daemon_cli.main_status)
        self.assertIn('실행 중', status)
        _, err = self.call(daemon_cli.main_daemon, 'run-once', expect=3)
        self.assertIn('DAEMON_RUNNING', err)
        out, _ = self.call(daemon_cli.main_daemon, 'stop', '--wait', '20')
        self.assertIn('멈췄다', out)
        thread.join(20)
        self.assertEqual(results.get('code'), 0)
        self.assertFalse(daemon_mod.is_running(flow))
        self.assertFalse((flow / daemon_mod.STOP_FILE).exists())

    def reap_daemon(self):
        """시험이 실패하거나 중단돼도 분리 데몬을 남기지 않는다: 상태 파일의 pid가 그 데몬(시작 토큰 일치)일 때만 끝낸다."""
        flow = self.q.flow
        state = daemon_cli._read_state(flow)
        pid = state.get('pid')
        if pid and state.get('pid_token') and process_start(pid) == state['pid_token']:
            spawn.kill_tree(pid)

    def test_background_start_and_stop_as_a_detached_process(self):
        flow = self.q.flow
        self.addCleanup(self.reap_daemon)
        before = support.visible_console_windows() if os.name == 'nt' else set()
        out, _ = self.call(daemon_cli.main_daemon, 'start')
        try:
            self.assertIn('시작했다', out)
            self.assertTrue(daemon_mod.is_running(flow))
            deadline = time.time() + 20
            while time.time() < deadline and not (flow / daemon_mod.STATE_FILE).is_file():
                time.sleep(0.1)
            state = json.loads((flow / daemon_mod.STATE_FILE).read_text(encoding='utf-8'))
            self.assertTrue(state['pid'])
            self.assertTrue((flow / daemon_cli.LOG_FILE).is_file())
            if os.name == 'nt':
                self.assert_daemon_console_is_hidden(state['pid'], before)
        finally:
            stopped, _ = self.call(daemon_cli.main_daemon, 'stop', '--wait', '30', expect=None)
        self.assertFalse(daemon_mod.is_running(flow), stopped)

    def assert_daemon_console_is_hidden(self, pid, before):
        """분리 데몬은 콘솔이 없으면(DETACHED_PROCESS) 자식마다 창이 뜬다. 자기 숨은 콘솔이 있고 창이 없어야 한다.

        창을 띄우지 않고 본다: 별도 조사 프로세스가 자기 콘솔을 놓고 데몬의 콘솔에 붙어 본다.
        """
        out = self.tmp / 'attach.json'
        done = spawn.run([sys.executable, str(support.TESTS / '_console_probe.py'), 'attach', str(out), str(pid)],
                         stdin=spawn.DEVNULL, capture_output=True, timeout=60)
        self.assertTrue(out.is_file(), done.stderr.decode('utf-8', 'replace'))
        seen = json.loads(out.read_text(encoding='utf-8'))
        self.assertTrue(seen['attached'], '데몬(pid %s)에 콘솔이 없다(오류 %s): 콘솔 자식이 새 창을 만든다' % (pid, seen['error']))
        self.assertEqual(seen['hwnd'], 0, '데몬의 콘솔 창이 보인다')
        self.assertEqual(support.visible_console_windows() - before, set(), '데몬을 띄우는 동안 새로 보이는 콘솔 창이 생겼다')

    def test_stop_when_not_running_is_harmless(self):
        out, _ = self.call(daemon_cli.main_daemon, 'stop')
        self.assertIn('돌고 있지 않다', out)

    def test_run_once_on_an_empty_queue_finishes(self):
        out, _ = self.call(daemon_cli.main_daemon, 'run-once', '--max-ticks', '3')
        self.assertIn('바퀴 돌았다', out)
        self.assertFalse(daemon_mod.is_running(self.q.flow))

    def test_cli_help_lists_the_new_commands(self):
        out = io.StringIO()
        old = sys.stdout
        sys.stdout = out
        try:
            cli.main([])
        finally:
            sys.stdout = old
        for name in ('daemon', 'start', 'decide', 'status'):
            self.assertIn('  %s ' % name, out.getvalue())
