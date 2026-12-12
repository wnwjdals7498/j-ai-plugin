"""제어 데몬 수명주기: 재시도·타임아웃·재시작 복구·사람 결정·제안 승인·L2 허용·실패 전파·최종 보고."""
import dsupport
from dsupport import EXIT, HANG, IDLE, OUT, good_sub
from hflow import db, merge_gate
import support  # noqa: F401


def failing_sub(code='TOOL_ERROR', retryable=True):
    def script(ctx):
        yield OUT
        args = ['fail', ctx.task_id, '--code', code, '--summary', '실패']
        if retryable:
            args.append('--retryable')
        ctx.cli(*args)
        yield OUT
    return script


def main_script(*commands, report=None):
    """메인 스크립트: (명령 인자 목록...)을 `hflow queue`로 실행하고 보고서를 쓴다."""
    def script(ctx):
        yield OUT
        for args in commands:
            ctx.cli(*(a(ctx) if callable(a) else a for a in args))
        if report:
            ctx.report = report
        yield OUT
    return script


class RetryTest(dsupport.DaemonCase):
    env_extra = {'HFLOW_MAX_ATTEMPTS': '3'}

    def test_retry_waits_for_backoff_then_succeeds(self):
        tid = self.commit_spec_task()
        self.backend.subs[tid] = [failing_sub(), good_sub()]
        self.until(lambda: self.status(tid) == 'FAILED_RETRYABLE', what='첫 실패')
        failed_at = self.clock()
        self.assertEqual(len(self.backend.sub_specs(tid)), 1)
        self.tick(advance=20)
        self.assertEqual(self.status(tid), 'FAILED_RETRYABLE', '백오프(60초) 전에 다시 시작되면 안 된다')
        self.until(lambda: self.status(tid) == 'DONE', what='재시도 성공')
        self.assertGreaterEqual((self.clock() - failed_at).total_seconds(), 60)
        self.assertEqual(self.q.task(tid)['attempt'], 2)
        second = self.backend.sub_specs(tid)[1]
        self.assertIn('TOOL_ERROR', second.prompt)
        self.assertIn('재시도', second.prompt)

    def test_retry_uses_a_fresh_worktree_and_hard_model_after_two_failures(self):
        tid = self.commit_spec_task()
        self.backend.subs[tid] = [failing_sub(), failing_sub(), good_sub()]
        self.until(lambda: self.status(tid) == 'DONE', limit=200, advance=30)
        crews = [crew for crew, _ in self.picker.requests[:3]]
        self.assertEqual(crews, ['impl', 'impl', 'hard'])

    def test_retries_exhausted_becomes_fatal_and_calls_main(self):
        tid = self.commit_spec_task()
        self.backend.subs[tid] = [failing_sub()]
        self.until(lambda: self.status(tid) == 'FAILED_FATAL', limit=300, advance=30, what='재시도 소진')
        self.assertEqual(self.q.task(tid)['attempt'], 3)
        self.backend.mains = [main_script(('log', '재분할 필요', '--task', tid))]
        self.until(lambda: self.backend.main_specs(), limit=20, advance=30, what='메인 호출')
        self.assertIn('FAILED_FATAL', self.backend.main_specs()[0].prompt)
        self.assertIn(tid, self.backend.main_specs()[0].prompt)


class TimeoutTest(dsupport.DaemonCase):
    env_extra = {'HFLOW_IDLE_TIMEOUT': '120', 'HFLOW_LEASE_TTL': '300'}

    def test_output_activity_extends_the_lease_without_llm_heartbeat(self):
        tid = self.commit_spec_task()

        def talkative(ctx):
            for _ in range(30):
                yield OUT
            ctx.commit('src/new.py', 'x\n')
            ctx.cli('finish', ctx.task_id, '--summary', '완료', '--outputs', 'src/new.py')
            yield OUT
        self.backend.subs[tid] = [talkative]
        first = None
        for _ in range(12):
            self.tick(advance=30)
            task = self.q.task(tid)
            if task['status'] == 'IN_PROGRESS' and first is None:
                first = task['lease_expires_at']
        # 30초 x 12 = 360초 > LEASE_TTL(300초)인데도 활동 덕분에 회수되지 않았다
        self.assertNotIn('TIMEOUT', [e['payload'].get('error_code') for e in self.q.events(tid, type='transition') if e['payload']])
        self.assertFalse(self.backend.killed)

    def test_idle_session_is_killed_and_recorded_as_timeout(self):
        tid = self.commit_spec_task()

        def silent(ctx):
            yield OUT
            yield HANG
        self.backend.subs[tid] = [silent, good_sub()]
        self.until(lambda: self.backend.killed, limit=20, advance=30, what='강제 종료')
        self.assertEqual(self.status(tid), 'FAILED_RETRYABLE')
        self.assertEqual(self.q.task(tid)['error_code'], 'TIMEOUT')
        self.assertEqual(len(self.backend.killed), 1)
        self.until(lambda: self.status(tid) == 'DONE', limit=40, advance=30, what='타임아웃 뒤 재시도 성공')

    def test_exit_without_report_is_a_tool_error(self):
        tid = self.commit_spec_task()

        def vanish(ctx):
            yield OUT
            yield EXIT(7)
        self.backend.subs[tid] = [vanish, good_sub()]
        self.until(lambda: self.status(tid) == 'FAILED_RETRYABLE', what='보고 없는 종료')
        task = self.q.task(tid)
        self.assertEqual(task['error_code'], 'TOOL_ERROR')
        self.assertIn('보고 없이', task['summary'])

    def test_report_without_exit_is_killed_after_grace(self):
        tid = self.commit_spec_task()

        def lingering(ctx):
            yield OUT
            ctx.commit('src/new.py', 'x\n')
            ctx.cli('finish', ctx.task_id, '--summary', '완료', '--outputs', 'src/new.py')
            yield HANG
        self.backend.subs[tid] = [lingering]
        self.until(lambda: self.status(tid) == 'DONE', limit=30, advance=10, what='보고 뒤 종료 대기')
        self.assertEqual(len(self.backend.killed), 1)

    def test_start_failure_records_tool_error(self):
        tid = self.commit_spec_task()
        self.backend.fail_start.add(tid)
        self.tick()
        task = self.q.task(tid)
        self.assertEqual(task['status'], 'FAILED_RETRYABLE')
        self.assertEqual(task['error_code'], 'TOOL_ERROR')
        self.assertFalse(self.d.runs)


class RestartRecoveryTest(dsupport.DaemonCase):
    env_extra = {'HFLOW_IDLE_TIMEOUT': '600', 'HFLOW_LEASE_TTL': '300'}

    def new_daemon(self):
        from hflow import daemon as daemon_mod
        backend = dsupport.FakeBackend(self.clock)
        daemon = daemon_mod.Daemon(self.repo, dict(self.env, **self.env_extra), backend=backend, picker=self.picker,
                                   guard=self._guard, clock=self.clock, hflow='hflow')
        self.addCleanup(daemon.close)
        return daemon, backend

    def test_restart_terminates_orphan_and_reclaims_task(self):
        tid = self.commit_spec_task()

        def hang(ctx):
            yield OUT
            yield HANG
        self.backend.subs[tid] = [hang]
        self.tick()
        self.assertEqual(self.status(tid), 'IN_PROGRESS')
        ref = next(iter(self.d.runs.values())).handle.ref
        # 데몬이 죽는다(정리 없이). 새 데몬이 같은 큐·상태 파일로 시작한다.
        second, backend2 = self.new_daemon()
        recovered = second.recover()
        self.assertEqual(recovered, [tid])
        self.assertIn(ref, backend2.terminated)
        task = second.q.task(tid)
        self.assertEqual((task['status'], task['error_code']), ('FAILED_RETRYABLE', 'TIMEOUT'))
        # 복구한 데몬이 백오프 뒤 다시 배정해 끝낸다
        backend2.subs[tid] = [good_sub()]
        for _ in range(40):
            self.clock.advance(30)
            second.tick()
            if second.q.task(tid)['status'] == 'DONE':
                break
        self.assertEqual(second.q.task(tid)['status'], 'DONE')

    def test_restart_reclaims_expired_lease_of_unknown_orphan(self):
        tid = self.commit_spec_task()
        self.d.q.acquire_lease(tid, 'ghost-worker')   # 상태 파일에 없는 세션(기록이 사라진 경우)
        second, _backend = self.new_daemon()
        self.assertEqual(second.recover(), [], '리스가 아직 살아 있으면 건드리지 않는다')
        self.clock.advance(301)
        self.assertEqual(second.recover(), [tid])
        self.assertEqual(second.q.task(tid)['error_code'], 'TIMEOUT')

    def test_restart_sends_reported_task_to_merge_gate(self):
        tid = self.commit_spec_task()

        def report_then_hang(ctx):
            yield OUT
            ctx.commit('src/new.py', 'x\n')
            ctx.cli('finish', ctx.task_id, '--summary', '완료', '--outputs', 'src/new.py')
            yield HANG
        self.backend.subs[tid] = [report_then_hang]
        self.until(lambda: self.q.task(tid)['report_kind'] == 'FINISH', what='종료 보고')
        second, _backend = self.new_daemon()
        self.assertEqual(second.recover(), [], '종료 보고가 있는 작업은 회수하지 않는다')
        second.tick()
        self.assertEqual(second.q.task(tid)['status'], 'DONE')

    def test_clean_shutdown_lets_the_next_start_reclaim_immediately_without_killing_by_stale_ref(self):
        tid = self.commit_spec_task()

        def hang(ctx):
            yield HANG
        self.backend.subs[tid] = [hang]
        self.tick()
        self.d.shutdown()
        self.assertTrue(self.backend.killed)
        second, backend2 = self.new_daemon()
        self.assertEqual(second.recover(), [tid], '리스가 살아 있어도 정상 종료로 끝낸 세션은 바로 회수한다')
        self.assertEqual(backend2.terminated, [], '이미 끝낸 세션을 낡은 참조로 다시 죽이지 않는다(프로세스 id 재사용 위험)')
        self.assertEqual(second.q.task(tid)['error_code'], 'TIMEOUT')

    def test_state_file_records_sessions(self):
        tid = self.commit_spec_task()

        def hang(ctx):
            yield HANG
        self.backend.subs[tid] = [hang]
        self.tick()
        state = self.d._load_state()
        self.assertEqual([r['task'] for r in state['runs'].values()], [tid])


class SingleInstanceTest(dsupport.DaemonCase):
    def test_second_daemon_cannot_take_the_lock(self):
        from hflow import daemon as daemon_mod
        with daemon_mod.daemon_lock(self.d.flow):
            self.assertTrue(daemon_mod.is_running(self.d.flow))
            with self.assertRaises(daemon_mod.DaemonRunning):
                with daemon_mod.daemon_lock(self.d.flow):
                    pass
        self.assertFalse(daemon_mod.is_running(self.d.flow))
