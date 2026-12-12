"""데몬 전체 흐름(가짜 세션, 진짜 큐·git·병합 관문·L1 훅): 문서 등록부터 QUEUE_DRAINED까지, 훅이 데몬이 준 환경으로 도는지."""
import io
import json
import threading
import time

import dsupport
from dsupport import IDLE, OUT, good_sub
from hflow import daemon_cli, guard
from hflow.queue_daemon import DaemonQueue
import support  # noqa: F401
from test_daemon_cli import DOC


def smart_main(self):
    """제안이 열려 있으면 모두 승인하고, 판단 한 줄과 보고서를 남기는 메인."""
    def script(ctx):
        yield OUT
        for proposal in self.d.q.proposals('OPEN'):
            ctx.cli('accept', proposal['proposal_id'])
        ctx.cli('log', '이벤트 처리')
        ctx.report('# 보고\n처리함\n')
        yield OUT
    return script


def smart_sub(self):
    """PLAN은 구역마다 제안 1건, 그 밖에는 범위 디렉터리에 파일 하나를 커밋하고 finish."""
    def script(ctx):
        yield OUT
        task = self.d.q.task(ctx.task_id)
        if task['type'] == 'PLAN':
            number = task['task_id'][-1]
            ctx.cli('propose', '--from', ctx.task_id, '--spec', 'specs/impl-%s.md' % number, '--scope', 'src/m%s/**' % number,
                    '--reason', '구현 %s' % number, '--type', 'EDIT', '--size', 'S')
            ctx.cli('finish', ctx.task_id, '--summary', '계획 제안')
        else:
            rel = task['target_scope'][0].replace('**', 'f.txt')
            ctx.commit(rel, '%s\n' % ctx.task_id)
            ctx.cli('finish', ctx.task_id, '--summary', '구현 완료', '--outputs', rel)
        yield OUT
    return script


class FullFlowTest(dsupport.DaemonCase):
    def test_document_to_drained(self):
        for n in (1, 2):
            self.write('specs/impl-%d.md' % n, '구현 명세 %d\n' % n)
        doc = self.tmp / '요구.md'
        doc.write_text(DOC, encoding='utf-8')
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(daemon_cli.main_start([str(doc), '--no-daemon', '--section-chars', '60'], env=self.env, cwd=self.repo, out=out, err=err, clock=self.clock), 0, err.getvalue())
        plans = [t['task_id'] for t in self.q.tasks()]
        self.assertEqual(len(plans), 3)   # 요구 문서 / 인증 / 결제
        # 구역 3개 중 앞 2개만 계획을 올리면 되도록: 모든 PLAN이 같은 규칙으로 제안한다(번호 = 작업 id 끝자리)
        for n in (1, 2, 3):
            self.write('specs/impl-%d.md' % n, '구현 명세 %d\n' % n)
        self.backend.mains = [smart_main(self)] * 6
        self.backend.default_sub = smart_sub(self)
        self.until(lambda: all(self.status(t) == 'DONE' for t in plans), what='PLAN 모두 완료')
        self.until(lambda: len(self.q.tasks()) == 6, advance=30, what='제안 승인으로 EDIT 3건 등록')
        edits = [t['task_id'] for t in self.q.tasks() if t['type'] == 'EDIT']
        self.until(lambda: all(self.status(t) == 'DONE' for t in edits), advance=30, what='EDIT 모두 완료')
        for n in (1, 2, 3):
            self.assertEqual(self.git('show', 'main:src/m%d/f.txt' % n), 'T-%03d' % (3 + n))
        self.until(lambda: self.q.events(type='QUEUE_DRAINED') and not self.d.runs, advance=30, what='최종 보고')
        self.tick(count=8, advance=30)
        self.assertEqual(len(self.q.events(type='QUEUE_DRAINED')), 1)
        signals = [s for _k, s in self.main_signals()]
        self.assertIn('DOCUMENT_REGISTERED', signals[0])
        self.assertEqual(signals[-1], ['QUEUE_DRAINED'])
        self.assertTrue(any('PROPOSALS_PENDING' in s for s in signals))
        # 세션 기록: 서브 6건(PLAN 3 + EDIT 3) + 메인 호출 수
        rows = self.q.sessions()
        self.assertEqual(len([r for r in rows if r['role'] == 'sub']), 6)
        self.assertEqual(len([r for r in rows if r['role'] == 'main']), len(signals))
        self.assertTrue(all(r['ended_at'] for r in rows))
        self.assertEqual(self.git('status', '--porcelain', '--', 'src'), '')


class RealHookTest(dsupport.DaemonCase):
    """가짜 서브가 진짜 L1 훅(`guard.run`)을 데몬이 준 환경으로 부른다. 환경 변수가 모자라면 훅이 막는다."""
    env_extra = {'HFLOW_IDLE_TIMEOUT': '60', 'HFLOW_LEASE_TTL': '600', 'HFLOW_MAIN_PERMISSION_WAIT': '60'}

    def hook(self, ctx, tool, **tool_input):
        payload = json.dumps({'tool_name': tool, 'tool_input': tool_input, 'cwd': str(ctx.cwd)}, ensure_ascii=False)
        return guard.run('claude', payload, ctx.env, poll=0.05,
                         opener=lambda cwd=None, env=None: DaemonQueue.open(cwd=cwd, env=env, clock=self.clock))

    def test_l2_request_from_the_real_hook_is_answered_by_the_priority_main(self):
        tid = self.commit_spec_task()
        result = {}

        def script(ctx):
            yield OUT
            ok = self.hook(ctx, 'Read', file_path=str(ctx.cwd / 'src' / 'app.py'))
            result['read'] = ok.code
            thread = threading.Thread(target=lambda: result.setdefault('bash', self.hook(ctx, 'Bash', command='make build')))
            thread.start()
            while thread.is_alive():
                yield IDLE
                time.sleep(0.05)
            thread.join()
            ctx.commit('src/new.py', 'x\n')
            ctx.cli('finish', ctx.task_id, '--summary', '완료', '--outputs', 'src/new.py')
            yield OUT

        def perm_main(ctx):
            yield OUT
            request = self.d.q.open_permissions()[0]
            result['request'] = (request['action'], request['target'])
            ctx.cli('permit', request['req_id'], '--once', '--scope', request['target'])
            yield OUT
        self.backend.subs[tid] = [script]
        self.backend.perms = [perm_main]
        self.until(lambda: self.status(tid) == 'DONE', limit=200, advance=2, what='허용 뒤 완료')
        self.assertEqual(result['read'], 0)
        self.assertEqual(result['bash'].code, 0, result['bash'].stderr)
        self.assertEqual(result['request'], ('command', 'make build'))
        self.assertEqual([k for k, _s in self.main_signals()], ['perm'])
        self.assertFalse(self.backend.killed)

    def test_l1_denial_becomes_needs_human_with_preserved_decision_doc(self):
        tid = self.commit_spec_task()
        result = {}

        def script(ctx):
            yield OUT
            result['push'] = self.hook(ctx, 'Bash', command='git push origin main')
            yield OUT
        self.backend.subs[tid] = [script]
        self.backend.mains = [lambda ctx: iter(())]
        self.until(lambda: self.status(tid) == 'NEEDS_HUMAN', what='L3')
        self.assertEqual(result['push'].code, 2)
        self.until(lambda: not self.d.runs, advance=5)
        doc = self.q.task(tid)['decision_doc']
        self.assertTrue(doc.startswith('.hflow/decisions/'))
        saved = self.d.flow / 'artifacts' / tid / 'files' / doc
        self.assertTrue(saved.is_file(), '결정 문서가 worktree 정리 전에 보존돼야 한다')
        self.until(lambda: self.backend.main_specs(), advance=30, what='메인 호출')
        self.assertIn('NEEDS_HUMAN', self.backend.main_specs()[0].prompt)

    def test_hook_blocks_when_the_daemon_env_is_incomplete(self):
        tid = self.commit_spec_task()
        result = {}

        def script(ctx):
            yield OUT
            env = dict(ctx.env)
            env['HFLOW_WORKER'] = 'someone-else'
            ctx.env = env
            result['other'] = self.hook(ctx, 'Read', file_path=str(ctx.cwd / 'src' / 'app.py'))
            yield IDLE
        self.backend.subs[tid] = [script]
        self.tick(count=3)
        self.assertEqual(result['other'].code, 2, '리스 소유자가 아닌 세션의 호출은 막힌다')

