"""hf-f5 D1 재현: herdr 서브가 지시문이 가리키는 큐 폴더 문서를 L1 훅 때문에 읽지 못한다.

herdr 백엔드는 서브에게 "<큐 폴더>/runs/<세션>/prompt.md를 읽고 수행해"라고 보낸다. 사람 결정으로 재개하면 지시문이
<큐 폴더>/artifacts/<작업>/files/... 의 결정 문서를 읽으라고 한다. 둘 다 `.herdr-flow` 아래라 훅이 무조건 거부했다.
이 시험은 **진짜 훅(`guard.run`)에 서브의 `Read` 입력을 넣어** 본다.
- 허용: 자기 세션의 지시문, 자기 작업의 보존 문서, 자기 작업 명세가 가리키는 제안 명세 사본(읽기만).
- 거부: 다른 세션·다른 작업·DB·쓰기·셸 읽기·링크와 `..` 우회.
- 지시문이 가리키는 큐 폴더 경로 전부가 훅을 통과하는지 데몬 시험으로 자동 검사한다.
"""
import os
from pathlib import Path
import re
import unittest

import dsupport
import guardsupport
from dsupport import OUT, good_sub
from guardsupport import GuardCase  # noqa: F401
from test_guard_runtime import GuardRuntimeBase
from test_daemon_flow import human_sub, logger_main
from hflow import prompts
from hflow.queue_ops import sub_actor
import support  # noqa: F401

SESSION = 'S-aaaa1111'
OTHER_SESSION = 'S-bbbb2222'


def allowed(out):
    return out.code == 0 and '"allow"' in out.stdout


class FlowReadHookTest(GuardRuntimeBase):
    def setUp(self):
        super().setUp()
        self.flow = self.repo / '.herdr-flow'
        files = {
            'runs/%s/prompt.md' % SESSION: '내 지시문\n',
            'runs/%s/transcript.path' % SESSION: 'x\n',
            'runs/%s/prompt.md' % OTHER_SESSION: '남의 지시문\n',
            'artifacts/T-001/files/.hflow/decisions/T-001-L1.md': '내 결정 문서\n',
            'artifacts/T-001/files/.hflow/handoff/T-001.md': '내 인계 노트\n',
            'artifacts/T-009/files/.hflow/decisions/T-009.md': '남의 결정 문서\n',
            'proposals/P-001/spec.md': '내 명세\n',
            'proposals/P-002/spec.md': '남의 명세\n',
            'decisions.log': '판단\n',
        }
        for rel, text in files.items():
            path = self.flow / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
        self.queue.conn.execute("UPDATE tasks SET spec_path = ? WHERE task_id = 'T-001'", ('@flow/proposals/P-001/spec.md',))

    def read(self, path, tool='Read', session=SESSION, key='file_path', **extra):
        env = self.env(HFLOW_SESSION=session) if session else self.env()
        return self.run_hook(self.payload(tool, **{key: str(path), **extra}), env=env)

    def assertAllowed(self, out, what=''):
        self.assertTrue(allowed(out), '허용돼야 한다: %s %s %s' % (what, out.code, out.stderr))

    def assertBlocked(self, out, what=''):
        self.assertEqual(out.code, 2, '거부돼야 한다: %s %s' % (what, out.stdout))

    # ---- 허용: 자기 세션·자기 작업의 읽기 ----
    def test_own_prompt_is_readable(self):
        self.assertAllowed(self.read(self.flow / 'runs' / SESSION / 'prompt.md'))

    def test_own_preserved_docs_are_readable(self):
        self.assertAllowed(self.read(self.flow / 'artifacts' / 'T-001' / 'files' / '.hflow' / 'decisions' / 'T-001-L1.md'))
        self.assertAllowed(self.read(self.flow / 'artifacts' / 'T-001' / 'files' / '.hflow' / 'handoff' / 'T-001.md'))

    def test_own_proposal_spec_copy_is_readable(self):
        self.assertAllowed(self.read(self.flow / 'proposals' / 'P-001' / 'spec.md'))

    def test_grep_on_own_prompt_file_is_allowed(self):
        self.assertAllowed(self.read(self.flow / 'runs' / SESSION / 'prompt.md', tool='Grep', key='path', pattern='지시'))

    # ---- 거부: 다른 세션·작업, DB, 그 밖의 큐 폴더 ----
    def test_other_sessions_and_tasks_are_refused(self):
        for rel in ('runs/%s/prompt.md' % OTHER_SESSION, 'runs/%s/transcript.path' % SESSION, 'runs/%s/notice.json' % SESSION,
                    'artifacts/T-009/files/.hflow/decisions/T-009.md', 'proposals/P-002/spec.md', 'decisions.log'):
            self.assertBlocked(self.read(self.flow / rel), rel)

    def test_database_and_queue_internals_are_refused(self):
        for rel in ('queue.db', 'queue.db-wal', 'daemon.lock', 'daemon.log', 'daemon-state.json', 'config.json',
                    'artifacts/T-001/queue.db', 'artifacts/T-001', 'artifacts', 'runs', 'proposals', 'reports/x.md'):
            self.assertBlocked(self.read(self.flow / rel), rel)

    def test_without_a_session_id_the_prompt_is_refused(self):
        self.assertBlocked(self.read(self.flow / 'runs' / SESSION / 'prompt.md', session=None))

    def test_bad_session_id_never_widens_access(self):
        for bad in ('..', '../runs/%s' % SESSION, 'S-aaaa1111/..', 'S aaaa1111', ''):
            out = self.read(self.flow / 'runs' / OTHER_SESSION / 'prompt.md', session=bad)
            self.assertBlocked(out, bad)

    def test_dotdot_cannot_reach_other_session_or_task(self):
        self.assertBlocked(self.read(str(self.flow / 'runs' / SESSION / '..' / OTHER_SESSION / 'prompt.md')))
        self.assertBlocked(self.read(str(self.flow / 'artifacts' / 'T-001' / 'files' / '..' / '..' / 'T-009' / 'files' / '.hflow' / 'decisions' / 'T-009.md')))
        self.assertBlocked(self.read(str(self.flow / 'artifacts' / 'T-001' / 'files' / '..' / '..' / '..' / 'queue.db')))
        self.assertBlocked(self.read(str(self.flow / 'proposals' / 'P-001' / '..' / 'P-002' / 'spec.md')))

    def test_task_spec_pointing_outside_proposals_does_not_open_the_queue_folder(self):
        for spec in ('@flow/queue.db', '@flow/../outside.md', '@flow/runs/%s/prompt.md' % OTHER_SESSION, '@flow/artifacts/T-009/files/.hflow/decisions/T-009.md'):
            self.queue.conn.execute("UPDATE tasks SET spec_path = ? WHERE task_id = 'T-001'", (spec,))
            target = self.flow / spec[len('@flow/'):]
            self.assertBlocked(self.read(target), spec)

    # ---- 거부: 쓰기·셸·글롭 ----
    def test_writes_into_allowed_files_are_refused(self):
        for path in (self.flow / 'runs' / SESSION / 'prompt.md', self.flow / 'artifacts' / 'T-001' / 'files' / '.hflow' / 'decisions' / 'T-001-L1.md',
                     self.flow / 'proposals' / 'P-001' / 'spec.md', self.flow / 'artifacts' / 'T-001' / 'files' / 'new.md'):
            for tool in ('Write', 'Edit'):
                extra = {'content': 'x'} if tool == 'Write' else {'old_string': 'a', 'new_string': 'b'}
                self.assertBlocked(self.read(path, tool=tool, **extra), '%s %s' % (tool, path.name))

    def test_shell_reads_of_the_queue_folder_stay_refused(self):
        prompt = self.flow / 'runs' / SESSION / 'prompt.md'
        for command in ('cat "%s"' % prompt, 'head -5 "%s"' % prompt, 'cat .herdr-flow/queue.db'):
            out = self.run_hook(self.payload(command=command), env=self.env(HFLOW_SESSION=SESSION))
            self.assertEqual(out.code, 2, command)

    def test_glob_with_absolute_pattern_into_the_queue_folder_is_refused(self):
        out = self.read(self.flow / 'runs', tool='Glob', key='path', pattern=str(self.flow / 'runs' / '*' / 'prompt.md'))
        self.assertBlocked(out)

    def test_grep_over_the_whole_artifacts_folder_is_not_auto_allowed(self):
        out = self.read(self.flow / 'artifacts' / 'T-001' / 'files', tool='Grep', key='path', pattern='x')
        self.assertNotEqual((out.code, '"allow"' in out.stdout), (0, True))

    # ---- 거부: 링크 우회 ----
    def test_link_inside_own_artifacts_cannot_reach_the_queue_database(self):
        link = self.flow / 'artifacts' / 'T-001' / 'files' / 'escape'
        if not guardsupport.make_dir_link(link, self.flow):
            self.skipTest('디렉터리 링크를 만들 수 없다')
        self.assertBlocked(self.read(link / 'queue.db'))
        self.assertBlocked(self.read(link / 'runs' / OTHER_SESSION / 'prompt.md'))

    def test_file_link_named_like_the_prompt_cannot_point_elsewhere(self):
        run = self.flow / 'runs' / 'S-cccc3333'
        run.mkdir(parents=True)
        link = run / 'prompt.md'
        try:
            os.symlink(str(self.flow / 'runs' / OTHER_SESSION / 'prompt.md'), str(link))
        except (OSError, NotImplementedError):
            self.skipTest('파일 링크를 만들 수 없다')
        self.assertBlocked(self.read(link, session='S-cccc3333'))

    def test_task_that_already_reported_cannot_read_anything(self):
        self.queue.finish('T-001', summary='끝', outputs=[], actor=sub_actor('T-001'), worker='w-1')
        self.assertBlocked(self.read(self.flow / 'runs' / SESSION / 'prompt.md'))


FLOW_PATH = re.compile(r'(?:[A-Za-z]:[\\/]|/)[^\s`\'"<>|*?]+')


def flow_paths(text, flow):
    """지시문 속 절대 경로 가운데 큐 폴더 안의 것."""
    root = os.path.normcase(os.path.normpath(str(flow)))
    found = []
    for hit in FLOW_PATH.findall(text):
        norm = os.path.normcase(os.path.normpath(hit.rstrip('.,)')))
        if norm == root or norm.startswith(root + os.sep):
            found.append(hit.rstrip('.,)'))
    return found


class PromptPathsPassTheHookTest(dsupport.DaemonCase):
    """데몬이 만든 지시문(과 herdr가 보내는 `prompt_file`)이 가리키는 큐 폴더 경로가 전부 훅을 통과해야 한다."""
    env_extra = {'HFLOW_EVENT_COALESCE': '5'}

    def checker(self, seen, then=None):
        def script(ctx):
            yield OUT
            paths = [str(ctx.spec.prompt_file)] + flow_paths(ctx.prompt, self.d.flow)
            seen.setdefault(ctx.task_id, []).append({'paths': paths, 'unresolved': '@flow/' in ctx.prompt})
            for path in paths:
                out = self.hook(ctx, 'Read', file_path=path)
                seen[ctx.task_id][-1].setdefault('results', []).append((path, out.code, out.stderr))
            if then:
                yield from then(ctx)
            else:
                ctx.commit('src/new_%s.py' % ctx.task_id.lower(), 'x = 1\n')
                ctx.cli('finish', ctx.task_id, '--summary', '완료', '--outputs', 'src/new_%s.py' % ctx.task_id.lower())
            yield OUT
        return script

    def assertAllPass(self, record, expect_paths):
        self.assertFalse(record['unresolved'], '지시문에 풀지 않은 @flow/ 경로가 남아 있다')
        self.assertGreaterEqual(len(record['paths']), expect_paths, record['paths'])
        for path, code, err in record['results']:
            self.assertEqual(code, 0, '훅이 막았다: %s -> %s' % (path, err))

    def test_plain_run_prompt_file_passes(self):
        seen = {}
        tid = self.commit_spec_task(scope='src/**')
        self.backend.subs[tid] = [self.checker(seen)]
        self.until(lambda: self.status(tid) == 'DONE', what='완료')
        self.assertAllPass(seen[tid][0], 1)

    def test_resume_after_human_decision_passes(self):
        seen = {}
        tid = self.commit_spec_task(scope='src/**')
        self.backend.subs[tid] = [human_sub(), self.checker(seen)]
        self.backend.mains = [logger_main('사람 대기'), logger_main('결정 반영', commands=[('requeue', tid)])]
        self.until(lambda: self.status(tid) == 'NEEDS_HUMAN', what='NEEDS_HUMAN')
        self.until(lambda: self.backend.main_specs(), advance=30, what='메인')
        self.until(lambda: not self.d.runs, advance=30)
        self.d.q.receive_human_decision(tid, 'B로 간다')
        self.until(lambda: self.status(tid) == 'DONE', limit=120, advance=30, what='재개')
        record = seen[tid][0]
        self.assertAllPass(record, 2)   # 지시문 + 결정 문서
        self.assertTrue(any('decisions' in p for p in record['paths']), record['paths'])

    def test_accepted_proposal_run_passes(self):
        seen = {}
        plan = self.commit_spec_task(scope='outputs/p/**', type='PLAN')

        def planner(ctx):
            yield OUT
            spec = ctx.write_local('spec/proposals/impl.md', '구현 명세\n')
            ctx.cli('propose', '--from', ctx.task_id, '--spec', spec, '--scope', 'src/impl/**', '--reason', '구현')
            ctx.cli('finish', ctx.task_id, '--summary', '계획')
            yield OUT

        self.backend.subs[plan] = [planner]
        self.backend.default_sub = self.checker(seen)
        self.backend.mains = [logger_main('승인', commands=[('accept', 'P-001')])]
        self.until(lambda: 'T-002' in seen, limit=200, advance=10, what='승인된 작업 실행')
        record = seen['T-002'][0]
        self.assertAllPass(record, 1)
        # 제안 명세 사본(큐 폴더)도 자기 작업의 것이라 읽을 수 있다
        spec_copy = self.d.flow / 'proposals' / 'P-001' / 'impl.md'
        self.assertTrue(spec_copy.is_file())

    def test_sub_prompt_shows_a_real_path_for_a_queue_folder_spec(self):
        tid = self.commit_spec_task(scope='src/**')
        task = self.q.task(tid)
        task = dict(task, spec_path='@flow/proposals/P-001/impl.md')
        text = prompts.sub_prompt(self.q, task, {'path': str(self.repo), 'spec_file': None}, 'hflow', 'M')
        self.assertNotIn('@flow/', text)
        self.assertIn(str(self.d.flow / 'proposals' / 'P-001' / 'impl.md'), text)


if __name__ == '__main__':
    unittest.main()
