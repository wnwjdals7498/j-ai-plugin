import dsupport
from dsupport import HANG, IDLE, OUT, good_sub  # noqa: F401
import support  # noqa: F401


class NormalCompletionTest(dsupport.DaemonCase):
    def test_one_task_runs_to_done_and_merges(self):
        tid = self.commit_spec_task()
        self.until(lambda: self.status(tid) == 'DONE', what='DONE')
        self.assertEqual(self.git('show', 'main:src/new.py'), 'print("new")')
        self.assertEqual(len(self.backend.sub_specs(tid)), 1)
        self.assertFalse(self.backend.killed)

    def test_sub_env_prompt_and_account(self):
        tid = self.commit_spec_task()
        self.until(lambda: self.status(tid) == 'DONE')
        spec = self.backend.sub_specs(tid)[0]
        task = self.q.task(tid)
        self.assertEqual(spec.env['HERDR_CREW_ROLE'], 'sub')
        self.assertEqual(spec.env['HFLOW_TASK'], tid)
        self.assertTrue(spec.env['HFLOW_WORKER'].startswith('hflow-'))
        self.assertEqual(spec.env['HFLOW_DIR'], str(self.d.flow))
        self.assertEqual(spec.env['HFLOW_ROOT'], spec.cwd)
        self.assertIn(tid, spec.prompt)
        self.assertIn('src/**', spec.prompt)
        self.assertIn('CREW-DONE ' + tid, spec.prompt)
        self.assertTrue(task['worker_id'] is None)


class SlotsAndModelTest(dsupport.DaemonCase):
    env_extra = {'HFLOW_MAX_WORKERS': '2'}

    def test_max_workers_limits_concurrent_sessions(self):
        ids = [self.commit_spec_task(scope='area%d/**' % (i + 1)) for i in range(5)]
        seen = []
        for tid in ids:
            self.backend.subs[tid] = [self.slow_sub(tid)]
        for _ in range(40):
            self.tick()
            seen.append(len(self.d.runs))
            if all(self.status(t) == 'DONE' for t in ids):
                break
        self.assertEqual(max(seen), 2)
        self.assertTrue(all(self.status(t) == 'DONE' for t in ids), self.dump())

    @staticmethod
    def slow_sub(tid):
        def script(ctx):
            yield OUT
            yield OUT
            ctx.commit('area%s/f.txt' % ctx.spec.task_id[-1], 'x')
            ctx.cli('finish', ctx.task_id, '--summary', 'ok', '--outputs', 'area%s/f.txt' % ctx.spec.task_id[-1])
            yield OUT
        return script



class ModelMappingTest(dsupport.DaemonCase):
    env_extra = {'HFLOW_MAX_WORKERS': '4'}

    def test_model_is_picked_by_type_and_failures_not_by_size(self):
        plan = self.new_task(scope='outputs/p/**', type='PLAN', commit_spec=True)
        edit = self.new_task(scope='src/**', type='EDIT', commit_spec=True)
        delete = self.new_task(scope='old/**', type='DELETE', commit_spec=True)
        research = self.new_task(scope='outputs/r/**', type='RESEARCH', commit_spec=True)
        self.tick()
        picked = {}
        for spec_task, request in zip(self.backend.sub_specs(), self.picker.requests):
            picked[spec_task.task_id] = request[0]
        self.assertEqual(picked.get(plan), 'review')
        self.assertEqual(picked.get(edit), 'impl')
        self.assertEqual(picked.get(delete), 'edit')
        self.assertEqual(picked.get(research), 'lookup')

    def test_second_failure_raises_to_hard(self):
        from hflow import dispatch
        base = {'type': 'EDIT', 'attempt': 0}
        self.assertEqual(dispatch.crew_task(base), 'impl')
        self.assertEqual(dispatch.crew_task(dict(base, attempt=1)), 'impl')
        self.assertEqual(dispatch.crew_task(dict(base, attempt=2)), 'hard')
        self.assertEqual(dispatch.crew_task(dict(base, type='PLAN', attempt=2)), 'hard')
        self.assertEqual(dispatch.crew_task(dict(base, type='RESEARCH', attempt=0)), 'lookup')
