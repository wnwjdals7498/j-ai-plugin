"""컨텍스트 사용률 집행(설계서 5.2)을 데몬 E2E로 고정한다: 60% 기록, 80% 인계, 90% 강제 종료, MAX_HANDOFFS 초과, 측정 불가.

토큰 값은 가짜다(`ctx.use(pct)`). 가짜 서브가 진짜 L1 훅·진짜 `hflow queue` CLI를 데몬이 준 환경으로 부른다.
"""
import json
from pathlib import Path

import dsupport
from dsupport import HANG, IDLE, OUT, good_sub  # noqa: F401
import support  # noqa: F401
from hflow import daemon as daemon_mod, prompts
from hflow.worktree import Worktrees


def real_hflow(env):
    """훅이 믿는 실제 hflow 명령 문자열(데몬이 지시문에 적는 것과 같다)."""
    return daemon_mod.hflow_command(env)


class ContextCase(dsupport.DaemonCase):
    env_extra = {'HFLOW_LEASE_TTL': '600', 'HFLOW_IDLE_TIMEOUT': '600'}

    def sessions(self, tid):
        return [dict(row) for row in self.q.sessions(task_id=tid)]

    def event_types(self, tid):
        return [e['type'] for e in self.q.events(tid)]

    def handing_off_sub(self, pct, seen, finish_after=False):
        """`pct`까지 올라가고, 훅이 붙인 안내를 받으면 인계 노트를 쓰고 `queue handoff`로 끝내는 서브."""
        def script(ctx):
            yield OUT
            ctx.use(pct)
            yield OUT
            result = self.hook(ctx, 'Read', file_path=str(ctx.cwd / 'src' / 'app.py'))
            seen.setdefault('read', []).append(result)
            note = '.hflow/handoff/%s.md' % ctx.task_id
            seen.setdefault('write', []).append(self.hook(ctx, 'Write', file_path=str(ctx.cwd / note), content='진행: 절반\n남은 일: 나머지\n'))
            ctx.write_local('handoff/%s.md' % ctx.task_id, '진행: 절반\n남은 일: 나머지\n')
            seen.setdefault('bash', []).append(self.hook(ctx, 'Bash', command='%s queue handoff %s --note %s' % (real_hflow(ctx.env), ctx.task_id, note)))
            ctx.cli('handoff', ctx.task_id, '--note', note)
            yield OUT
        return script


class SoftLimitTest(ContextCase):
    def test_60_percent_is_recorded_and_changes_nothing(self):
        tid = self.commit_spec_task()

        def script(ctx):
            yield OUT
            ctx.use(50)
            yield OUT
            ctx.use(65)
            yield OUT
            yield OUT
            result = self.hook(ctx, 'Read', file_path=str(ctx.cwd / 'src' / 'app.py'))
            self.assertNotIn('additionalContext', result.stdout, '소프트 한도는 지시를 넣지 않는다')
            ctx.commit('src/new.py', 'x\n')
            ctx.cli('finish', ctx.task_id, '--summary', '완료', '--outputs', 'src/new.py')
            yield OUT
        self.backend.subs[tid] = [script]
        self.until(lambda: self.status(tid) == 'DONE', what='DONE')
        row = self.sessions(tid)[0]
        self.assertEqual(row['peak_ctx_pct'], 65.0)
        self.assertEqual(row['input_tokens'], 130000)
        self.assertEqual(self.event_types(tid).count('context_soft'), 1)
        self.assertNotIn('context_handoff_requested', self.event_types(tid))
        self.assertEqual(len(self.backend.sub_specs(tid)), 1)

    def test_peak_does_not_go_down_when_the_context_shrinks(self):
        tid = self.commit_spec_task()

        def script(ctx):
            ctx.use(55)
            yield OUT
            ctx.use(20)        # 압축 뒤 같은 상황
            yield OUT
            ctx.commit('src/new.py', 'x\n')
            ctx.cli('finish', ctx.task_id, '--summary', '완료', '--outputs', 'src/new.py')
            yield OUT
        self.backend.subs[tid] = [script]
        self.until(lambda: self.status(tid) == 'DONE')
        self.assertEqual(self.sessions(tid)[0]['peak_ctx_pct'], 55.0)


class HandoffAt80Test(ContextCase):
    def test_80_percent_injects_the_notice_through_the_hook_and_the_same_worktree_resumes(self):
        tid = self.commit_spec_task()
        seen = {}

        def second(ctx):
            seen['resume_prompt'] = ctx.prompt
            yield OUT
            ctx.commit('src/new.py', 'done\n')
            ctx.cli('finish', ctx.task_id, '--summary', '완료', '--outputs', 'src/new.py')
            yield OUT
        first = self.handing_off_sub(82, seen)
        self.backend.subs[tid] = [first, second]
        self.until(lambda: self.status(tid) == 'DONE', limit=200, what='인계 뒤 완료')
        first_spec, second_spec = self.backend.sub_specs(tid)
        self.assertEqual(first_spec.cwd, second_spec.cwd, '같은 worktree에서 이어서 한다')
        # 훅 응답으로 안내가 들어갔다
        out = json.loads(seen['read'][0].stdout)['hookSpecificOutput']
        self.assertEqual(out['hookEventName'], 'PreToolUse')
        self.assertEqual(out['permissionDecision'], 'allow')
        self.assertIn(prompts.NOTICE_MARK, out['additionalContext'])
        self.assertIn('82.0%', out['additionalContext'])
        self.assertIn('queue handoff %s --note .hflow/handoff/%s.md' % (tid, tid), out['additionalContext'])
        # 인계 지시를 받은 서브가 L1 훅 때문에 막히지 않는다: 노트 쓰기와 handoff 명령 모두 허용
        self.assertEqual(seen['write'][0].code, 0, seen['write'][0].stderr)
        self.assertEqual(seen['bash'][0].code, 0, seen['bash'][0].stderr)
        self.assertIn('allow', seen['write'][0].stdout)
        self.assertIn('allow', seen['bash'][0].stdout)
        # 두 번째 세션은 인계 노트를 읽으라는 지시를 받는다. 시도 횟수는 그대로다
        self.assertIn('이어서 하는 작업', seen['resume_prompt'])
        self.assertIn('.hflow/handoff/%s.md' % tid, seen['resume_prompt'])
        task = self.q.task(tid)
        self.assertEqual((task['attempt'], task['handoff_count']), (1, 1))
        # 측정값과 이벤트
        rows = self.sessions(tid)
        self.assertEqual([r['peak_ctx_pct'] for r in rows], [82.0, None])
        types = self.event_types(tid)
        self.assertEqual(types.count('context_handoff_requested'), 1)
        self.assertFalse(self.backend.killed)

    def test_the_notice_is_delivered_only_a_few_times_and_never_on_blocked_calls(self):
        tid = self.commit_spec_task()
        seen = []

        def script(ctx):
            yield OUT
            ctx.use(85)
            yield OUT
            for _ in range(5):
                seen.append(self.hook(ctx, 'Read', file_path=str(ctx.cwd / 'src' / 'app.py')))
            seen.append(self.hook(ctx, 'Bash', command='git push origin main'))
            yield HANG
        self.backend.subs[tid] = [script]
        self.tick(count=4)
        delivered = ['additionalContext' in r.stdout for r in seen[:5]]
        self.assertEqual(delivered, [True, True, True, False, False])
        self.assertEqual(seen[5].code, 2)
        self.assertNotIn('additionalContext', seen[5].stdout)

    def test_hook_reports_the_transcript_path_for_the_daemon(self):
        tid = self.commit_spec_task()
        seen = {}

        def script(ctx):
            yield OUT
            import hflow.guard as guard
            payload = json.dumps({'tool_name': 'Read', 'tool_input': {'file_path': str(ctx.cwd / 'src' / 'app.py')}, 'cwd': str(ctx.cwd),
                                  'transcript_path': '/some/where/abc.jsonl'})
            from hflow.queue_daemon import DaemonQueue
            guard.run('claude', payload, ctx.env, poll=0.05, opener=lambda cwd=None, env=None: DaemonQueue.open(cwd=cwd, env=env, clock=self.clock))
            seen['file'] = (Path(ctx.env['HFLOW_DIR']) / 'runs' / ctx.env['HFLOW_SESSION'] / 'transcript.path').read_text(encoding='utf-8')
            yield HANG
        self.backend.subs[tid] = [script]
        self.tick(count=3)
        self.assertEqual(seen['file'], '/some/where/abc.jsonl')


class KillAt90Test(ContextCase):
    def test_90_percent_kills_keeps_the_worktree_and_retries_in_a_new_one(self):
        tid = self.commit_spec_task()
        seen = {}

        def runaway(ctx):
            yield OUT
            ctx.write_local('logs/partial.md', '조사용 흔적\n')
            ctx.use(91)
            yield OUT
            seen['alive_after_kill'] = True      # 죽었다면 여기까지 오지 않는다
            yield HANG

        def retry(ctx):
            seen['retry_prompt'] = ctx.prompt
            seen['old_trace_in_new_worktree'] = (ctx.cwd / '.hflow' / 'logs' / 'partial.md').exists()
            yield OUT
            ctx.commit('src/new.py', 'done\n')
            ctx.cli('finish', ctx.task_id, '--summary', '완료', '--outputs', 'src/new.py')
            yield OUT
        self.backend.subs[tid] = [runaway, retry]
        self.until(lambda: self.q.task(tid)['status'] == 'FAILED_RETRYABLE', what='CONTEXT_KILLED')
        task = self.q.task(tid)
        self.assertEqual(task['error_code'], 'CONTEXT_KILLED')
        first = self.backend.sub_specs(tid)[0]
        self.assertEqual(self.backend.killed, [first.session_id])
        self.assertNotIn('alive_after_kill', seen)
        self.assertEqual(self.sessions(tid)[0]['end_reason'], 'context_killed')
        self.assertEqual(self.sessions(tid)[0]['peak_ctx_pct'], 91.0)
        # worktree는 지우지 않고 조사용으로 보존한다
        self.assertFalse(Path(first.cwd).exists(), '작업 폴더는 이름이 바뀌어 보존된다')
        kept = [p for p in Path(first.cwd).parent.iterdir() if '.kept-' in p.name and p.name.startswith(tid)]
        self.assertEqual(len(kept), 1, kept)
        self.assertIn('worktree_kept', self.event_types(tid))
        self.until(lambda: self.status(tid) == 'DONE', limit=200, what='새 worktree에서 재시도')
        self.assertFalse(seen['old_trace_in_new_worktree'], '재시도는 깨끗한 새 worktree에서 시작한다')
        self.assertTrue((kept[0] / '.hflow' / 'logs' / 'partial.md').is_file(), '보존본에는 조사용 흔적이 남는다')
        self.assertIn('컨텍스트 90%', seen['retry_prompt'])
        self.assertEqual(self.q.task(tid)['attempt'], 2)
        self.assertTrue(kept[0].exists(), '재시도 뒤에도 보존본은 남는다')

    def test_a_session_that_already_reported_is_not_killed(self):
        tid = self.commit_spec_task()

        def script(ctx):
            yield OUT
            ctx.commit('src/new.py', 'x\n')
            ctx.cli('finish', ctx.task_id, '--summary', '완료', '--outputs', 'src/new.py')
            ctx.use(95)
            yield OUT
            yield OUT
        self.backend.subs[tid] = [script]
        self.until(lambda: self.status(tid) == 'DONE')
        self.assertFalse(self.backend.killed)
        self.assertNotIn('context_killed', self.event_types(tid))

    def test_killed_tasks_stop_after_max_attempts(self):
        tid = self.commit_spec_task()

        def runaway(ctx):
            yield OUT
            ctx.use(95)
            yield HANG
        self.backend.subs[tid] = [runaway]
        self.until(lambda: self.status(tid) == 'FAILED_FATAL', limit=400, advance=20, what='재시도 소진')
        self.assertEqual(self.q.task(tid)['attempt'], 3)
        self.assertEqual(len(self.backend.sub_specs(tid)), 3)


class TaskTooLargeTest(ContextCase):
    env_extra = dict(ContextCase.env_extra, HFLOW_MAX_HANDOFFS='2')

    def test_third_handoff_exceeds_max_handoffs_and_becomes_task_too_large(self):
        tid = self.commit_spec_task()
        seen = {}
        self.backend.subs[tid] = [self.handing_off_sub(83, seen)]      # 모든 세션이 80%를 넘겨 인계한다
        self.backend.mains = [lambda ctx: iter(())]
        self.until(lambda: self.status(tid) == 'FAILED_FATAL', limit=300, what='TASK_TOO_LARGE')
        task = self.q.task(tid)
        self.assertEqual(task['error_code'], 'TASK_TOO_LARGE')
        self.assertEqual(task['handoff_count'], 3)
        self.assertEqual(len(self.backend.sub_specs(tid)), 3, '세 번 인계한 뒤에는 새 세션을 띄우지 않는다')
        self.assertEqual({s.cwd for s in self.backend.sub_specs(tid)}.__len__(), 1, '인계는 모두 같은 worktree다')
        self.tick(count=30)
        self.assertEqual(len(self.backend.sub_specs(tid)), 3)
        self.until(lambda: self.backend.main_specs(), advance=30, what='메인 호출')
        self.assertIn('FAILED_FATAL', self.backend.main_specs()[0].prompt)
        self.assertIn('TASK_TOO_LARGE', self.backend.main_specs()[0].prompt)

    def test_two_handoffs_are_still_allowed(self):
        tid = self.commit_spec_task()
        seen = {}

        def last(ctx):
            yield OUT
            ctx.commit('src/new.py', 'done\n')
            ctx.cli('finish', ctx.task_id, '--summary', '완료', '--outputs', 'src/new.py')
            yield OUT
        self.backend.subs[tid] = [self.handing_off_sub(83, seen), self.handing_off_sub(84, seen), last]
        self.until(lambda: self.status(tid) == 'DONE', limit=300, what='인계 두 번 뒤 완료')
        self.assertEqual(self.q.task(tid)['handoff_count'], 2)


class UnmeasurableTest(ContextCase):
    def test_a_host_that_cannot_be_measured_is_recorded_once_and_not_enforced(self):
        self.backend.unmeasurable = '호스트(codex)의 세션 기록 형식을 읽을 수 없다'
        tid = self.commit_spec_task()

        def script(ctx):
            yield OUT
            ctx.use(95)      # 읽을 수 없는 호스트이므로 이 값은 보이지 않는다
            yield OUT
            yield OUT
            ctx.commit('src/new.py', 'x\n')
            ctx.cli('finish', ctx.task_id, '--summary', '완료', '--outputs', 'src/new.py')
            yield OUT
        self.backend.subs[tid] = [script]
        self.tick(count=2)
        record = [r for r in self.d.summary()['sessions']][0]
        self.assertEqual(record['ctx_note'], self.backend.unmeasurable)
        self.assertIsNone(record['ctx_pct'])
        self.until(lambda: self.status(tid) == 'DONE')
        self.assertEqual(self.event_types(tid).count('context_unmeasured'), 1)
        self.assertIsNone(self.sessions(tid)[0]['peak_ctx_pct'])
        self.assertFalse(self.backend.killed)

    def test_no_reading_within_the_first_read_time_is_unmeasured(self):
        tid = self.commit_spec_task()

        def script(ctx):
            for _ in range(8):
                yield OUT
            ctx.commit('src/new.py', 'x\n')
            ctx.cli('finish', ctx.task_id, '--summary', '완료', '--outputs', 'src/new.py')
            yield OUT
        self.backend.subs[tid] = [script]
        self.d.p['CONTEXT_FIRST_READ'] = 10
        self.tick(count=2)
        self.assertEqual(self.event_types(tid).count('context_unmeasured'), 0)
        self.tick(count=3)
        self.assertEqual(self.event_types(tid).count('context_unmeasured'), 1)
        event = [e for e in self.q.events(tid) if e['type'] == 'context_unmeasured'][0]
        self.assertIn('10초', event['payload']['reason'])

    def test_status_shows_the_measurement_state(self):
        from hflow import daemon_cli
        self.backend.unmeasurable = '읽을 수 없는 호스트'
        tid = self.commit_spec_task()
        self.backend.subs[tid] = [lambda ctx: iter([OUT, OUT, OUT, OUT])]
        self.tick(count=2)
        info = daemon_cli.collect_status(self.q, self.d.flow)
        text = daemon_cli.render_status(info)
        self.assertIn('측정 불가', text)
        self.assertIn('읽을 수 없는 호스트', text)

    def test_status_shows_the_percentage_when_measured(self):
        from hflow import daemon_cli
        tid = self.commit_spec_task()

        def script(ctx):
            yield OUT
            ctx.use(42)
            yield OUT
            yield OUT
            yield OUT
        self.backend.subs[tid] = [script]
        self.tick(count=3)
        text = daemon_cli.render_status(daemon_cli.collect_status(self.q, self.d.flow))
        self.assertIn('컨텍스트 42.0%', text)


class MainLimitTest(ContextCase):
    def test_main_at_its_limit_gets_a_finish_notice_and_only_acked_events_are_consumed(self):
        for n in (1, 2):
            self.q.note_event(None, 'GATE_STUCK', {'n': n})
        ids = [e['event_id'] for e in self.d.pending_signals()]
        self.assertEqual(len(ids), 2)
        seen = {}

        def main_one(ctx):
            yield OUT
            ctx.use(65)
            yield OUT
            seen['hook'] = self.hook(ctx, 'Read', file_path=str(ctx.cwd / 'README.md'))
            ctx.cli('ack', str(ids[0]))
            yield OUT

        def main_two(ctx):
            seen['prompt2'] = ctx.prompt
            yield OUT
            for event_id in ids[1:]:
                ctx.cli('ack', str(event_id))
            yield OUT
        self.backend.mains = [main_one, main_two]
        self.until(lambda: 'prompt2' in seen, limit=200, advance=30, what='두 번째 메인')
        out = json.loads(seen['hook'].stdout)['hookSpecificOutput']
        self.assertIn('additionalContext', out)
        self.assertNotIn('permissionDecision', out, '메인에게는 판정을 바꾸지 않고 안내만 붙인다')
        self.assertIn('queue ack', out['additionalContext'])
        self.assertIn('"event_id": %d' % ids[1], seen['prompt2'])
        self.assertNotIn('"event_id": %d,' % ids[0], seen['prompt2'].split('## 이벤트(원문)')[1].split('## 큐 스냅샷')[0])
        self.assertIn('main_partial', [e['type'] for e in self.q.events()])
        self.assertEqual(self.q.sessions()[0]['peak_ctx_pct'], 65.0)

    def test_main_that_never_acks_still_makes_progress(self):
        for n in (1, 2):
            self.q.note_event(None, 'GATE_STUCK', {'n': n})
        ids = [e['event_id'] for e in self.d.pending_signals()]

        def main_one(ctx):
            ctx.use(70)
            yield OUT
            yield OUT
        self.backend.mains = [main_one]
        self.until(lambda: len(self.backend.main_specs()) >= 2, limit=200, advance=30, what='두 번째 메인')
        self.assertGreaterEqual(self.d.state['main_cursor'], ids[0])
        self.assertIn('"event_id": %d' % ids[1], self.backend.main_specs()[1].prompt)

    def test_main_below_the_limit_consumes_the_whole_bundle(self):
        for n in (1, 2):
            self.q.note_event(None, 'GATE_STUCK', {'n': n})
        ids = [e['event_id'] for e in self.d.pending_signals()]

        def main_one(ctx):
            ctx.use(30)
            yield OUT
            yield OUT
        self.backend.mains = [main_one]
        self.until(lambda: self.d.state['main_cursor'] >= ids[1], limit=200, advance=30, what='묶음 전체 소비')
        self.assertNotIn('main_partial', [e['type'] for e in self.q.events()])


class AckCommandTest(ContextCase):
    def test_sub_cannot_ack_and_unknown_events_are_rejected(self):
        from hflow import queue_cli
        import io
        env = dict(self.env, HERDR_CREW_ROLE='sub', HFLOW_TASK='T-001')
        err = io.StringIO()
        self.assertEqual(queue_cli.main(['ack', '1'], env=env, cwd=self.repo, out=io.StringIO(), err=err), 4)
        env = dict(self.env)
        self.assertNotEqual(queue_cli.main(['ack', '99999'], env=env, cwd=self.repo, out=io.StringIO(), err=err), 0)
        self.assertEqual(queue_cli.main(['ack', '0'], env=env, cwd=self.repo, out=io.StringIO(), err=err), 2)
