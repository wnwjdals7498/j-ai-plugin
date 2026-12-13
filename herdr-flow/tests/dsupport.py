"""데몬 시험 공용: 가짜 세션 백엔드(가짜 서브·가짜 메인 스크립트), 가짜 모델 선택, 가짜 시계 위의 데몬.

실제 LLM·herdr·홈 폴더를 건드리지 않는다. 가짜 서브는 제너레이터 스크립트다. 데몬이 세션을 한 번 살필 때마다 `yield` 하나만큼
진행하고, 실제 `hflow queue` CLI를 데몬이 넣어 준 환경으로 불러 큐에 보고한다(환경 변수가 충분한지도 함께 검증된다).
  yield OUT        출력 활동이 있었다
  yield IDLE       출력이 없었다
  yield HANG       이후로 영영 조용하다(강제 종료돼야 끝난다)
  return / EXIT(n) 프로세스 종료
컨텍스트 실측은 `ctx.use(pct)`로 가짜 토큰 값을 정한다(모델 한도 기본 200000 토큰 기준). 값을 정하지 않으면 측정값이 없다.
"""
import io
import json
import os
from pathlib import Path

import gsupport
import qsupport
import support  # noqa: F401
from hflow import context as context_mod, daemon as daemon_mod, dispatch, guard, queue_cli
from hflow.queue_daemon import DaemonQueue
from hflow.sessions import Parked, SessionBackend, SessionHandle, SessionStartError, SessionWait

OUT, IDLE, HANG = 'out', 'idle', 'hang'


class EXIT:
    def __init__(self, code):
        self.code = code


class Ctx:
    """가짜 세션 스크립트가 쓰는 도구."""

    def __init__(self, spec, clock):
        self.spec = spec
        self.clock = clock
        self.env = dict(spec.env)
        self.cwd = Path(spec.cwd)
        self.task_id = spec.task_id
        self.prompt = spec.prompt
        self.calls = []
        self.tokens = None
        self.token_limit = 200000

    def use(self, pct):
        """가짜 컨텍스트 사용률(%): 다음 `context()` 호출이 이 값에 해당하는 토큰 수를 돌려준다."""
        self.tokens = int(self.token_limit * pct / 100)

    def cli(self, *args, expect=0):
        out, err = io.StringIO(), io.StringIO()
        code = queue_cli.main(list(args), env=self.env, cwd=self.cwd, out=out, err=err, clock=self.clock)
        self.calls.append((args, code, out.getvalue(), err.getvalue()))
        if expect is not None and code != expect:
            raise AssertionError('hflow queue %s -> %s: %s%s' % (' '.join(args), code, out.getvalue(), err.getvalue()))
        return code, out.getvalue()

    def commit(self, rel, text):
        path = self.cwd / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8', newline='')
        gsupport.git(self.cwd, 'add', '-A', '--', rel)
        gsupport.git(self.cwd, 'commit', '-q', '-m', 'work ' + rel)

    def report(self, text):
        """메인 지시문에 적힌 보고서 경로에 보고서를 쓴다."""
        import re
        found = re.search(r'`([^`]*reports[^`]*\.md)`', self.prompt)
        path = Path(found.group(1))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def write_local(self, rel, text):
        path = self.cwd / '.hflow' / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return '.hflow/' + rel


def good_sub(rel='src/new.py', text='print("new")\n'):
    """커밋하고 finish하는 정상 서브."""
    def script(ctx):
        yield OUT
        ctx.commit(rel, text)
        yield OUT
        ctx.cli('finish', ctx.task_id, '--summary', '완료', '--outputs', rel)
        yield OUT
    return script


class FakeHandle(SessionHandle):
    def __init__(self, backend, spec, script):
        self.backend = backend
        self.spec = spec
        self.ref = 'fake:%s' % spec.session_id
        self.ctx = Ctx(spec, backend.clock)
        self.gen = script(self.ctx) if script else iter(())
        self.token = 0
        self.code = None
        self.hung = False
        self.unmeasurable = backend.unmeasurable
        self.killed = False
        self.closed = False
        self._advanced = False

    def activity(self):
        if self.code is None and not self.hung:
            try:
                step = next(self.gen)
            except StopIteration:
                self.code = 0
            else:
                if isinstance(step, EXIT):
                    self.code = step.code
                elif step == OUT:
                    self.token += 1
                elif step == HANG:
                    self.hung = True
        return self.token

    def exited(self):
        return self.code

    def kill(self):
        self.killed = True
        self.code = -9
        self.backend.killed.append(self.spec.session_id)

    def close(self):
        self.closed = True

    def limit_hit(self):
        return bool(getattr(self.ctx, 'limit', False) is True)

    def context(self):
        return context_mod.Reading(self.ctx.tokens, 50) if self.ctx.tokens else None


class FakeParked(Parked):
    """승인 창에서 멈춘 가짜 패널. `state`를 시험이 바꾼다: WAIT(창이 떠 있다)·READY(사람이 눌렀다)·GONE(패널이 닫혔다)."""
    state = 'WAIT'


class FakeBackend(SessionBackend):
    name = 'fake'

    def __init__(self, clock):
        self.clock = clock
        self.subs = {}       # task_id -> 스크립트 목록(시도 순서). 마지막 것을 반복해서 쓴다
        self.mains = []      # 메인 호출 순서대로 쓸 스크립트(함수). 부족하면 아무것도 안 하는 메인
        self.perms = []
        self.starts = []     # 시작한 모든 세션의 spec
        self.handles = []
        self.killed = []
        self.terminated = []
        self.fail_start = set()
        self.unmeasurable = None  # 문자열이면 모든 세션이 "측정 불가"(그 사유)
        self.default_sub = None   # 스크립트를 따로 정하지 않은 작업이 쓸 스크립트(없으면 good_sub)
        self.counts = {}
        self.park_roles = set()   # 이 역할('sub'·'main'·'perm')의 세션은 폴더 신뢰 창에서 멈춘다(패널을 닫지 않고 남긴다)
        self.panes = []           # 연 패널(FakeParked) 전부
        self.discarded = []       # 데몬이 닫은 남겨 둔 패널의 ref

    def script_for(self, spec):
        if spec.role == 'sub':
            scripts = self.subs.get(spec.task_id) or [self.default_sub or good_sub()]
            index = self.counts.get(spec.task_id, 0)
            self.counts[spec.task_id] = index + 1
            return scripts[min(index, len(scripts) - 1)]
        pool = self.perms if spec.role == 'perm' else self.mains
        index = self.counts.get(spec.role, 0)
        self.counts[spec.role] = index + 1
        return pool[index] if index < len(pool) else None

    def start(self, spec):
        if spec.task_id in self.fail_start:
            raise SessionStartError('가짜 기동 실패')
        if spec.role in self.park_roles:
            parked = FakeParked('fake-pane:%d' % (len(self.panes) + 1), 'p%d' % (len(self.panes) + 1), 'fake-%s' % spec.session_id,
                                'TRUST_PROMPT', '창이 떴다')
            self.panes.append(parked)
            raise SessionWait('TRUST_PROMPT', '창이 떴다', parked=parked)
        return self._launch(spec)

    def _launch(self, spec):
        self.starts.append(spec)
        handle = FakeHandle(self, spec, self.script_for(spec))
        self.handles.append(handle)
        return handle

    def check(self, parked):
        return parked.state

    def resume(self, parked, spec):
        parked.state = 'USED'
        return self._launch(spec)

    def discard(self, parked):
        self.discarded.append(parked.ref)

    def terminate(self, ref):
        self.terminated.append(ref)

    def sub_specs(self, task_id=None):
        return [s for s in self.starts if s.role == 'sub' and (task_id is None or s.task_id == task_id)]

    def main_specs(self):
        return [s for s in self.starts if s.role != 'sub']


class FakePicker:
    def __init__(self, agents=None):
        self.agent_hosts = agents or {'claude-a': 'claude'}
        self.requests = []        # (crew_task, avoid)
        self.script = None        # callable(crew_task, avoid) -> Pick|Wait|None
        self.cooldowns = []
        self.disabled = set()

    def is_disabled(self, agent):
        return agent in self.disabled

    def tiers(self):
        return {'agents': {a: {'kind': 'claude' if h == 'claude' else h} for a, h in self.agent_hosts.items()}, 'tiers': {}, 'tasks': {}}

    def agents(self):
        return dict(self.agent_hosts)

    def pick(self, crew_task, avoid=()):
        self.requests.append((crew_task, frozenset(avoid)))
        if self.script:
            result = self.script(crew_task, avoid)
            if result is not None:
                return result
        for agent in self.agent_hosts:
            if agent not in avoid and agent not in self.disabled:
                return dispatch.Pick(agent, 'm1', '%s:m1' % agent, crew_task, False)
        return dispatch.Wait('NO_CANDIDATE', '후보 없음')

    def cooldown(self, agent, seconds, reason=''):
        self.cooldowns.append((agent, seconds, reason))


class DaemonCase(gsupport.RepoCase):
    """임시 git 저장소 + 가짜 시계 + 가짜 백엔드 위의 데몬."""
    gate_runner = None
    guard_problems = None
    env_extra = None
    threaded = False

    def setUp(self):
        super().setUp()
        self.clock = qsupport.FakeClock()
        self.backend = FakeBackend(self.clock)
        self.picker = FakePicker()
        self.guard_calls = []
        self.guard_accounts = []
        env = dict(self.env, **(self.env_extra or {}))
        self.daemon = daemon_mod.Daemon(self.repo, env, backend=self.backend, picker=self.picker, guard=self._guard,
                                        clock=self.clock, gate_runner=self.gate_runner, hflow='hflow',
                                        threaded_gates=self.threaded)
        self.addCleanup(self.daemon.close)
        self.d = self.daemon
        self.q = self.daemon.q   # RepoCase의 헬퍼가 이 큐를 쓴다(같은 시계)

    def _guard(self, host, settings_files=(), account=None):
        self.guard_calls.append(host)
        self.guard_accounts.append(account)
        problems = self.guard_problems
        return list(problems(host) if callable(problems) else (problems or []))

    def hook(self, ctx, tool, host='claude', **tool_input):
        """가짜 세션이 진짜 L1 훅(`guard.run`)을 데몬이 준 환경으로 부른다."""
        payload = json.dumps({'tool_name': tool, 'tool_input': tool_input, 'cwd': str(ctx.cwd)}, ensure_ascii=False)
        return guard.run(host, payload, ctx.env, poll=0.05,
                         opener=lambda cwd=None, env=None: DaemonQueue.open(cwd=cwd, env=env, clock=self.clock))

    # ---- 진행 ---------------------------------------------------------------

    def tick(self, count=1, advance=3):
        result = None
        for _ in range(count):
            self.clock.advance(advance)
            result = self.d.tick()
        return result

    def until(self, predicate, limit=60, advance=3, what='조건'):
        for _ in range(limit):
            if predicate():
                return
            self.tick(advance=advance)
        raise AssertionError('%s이 %d번 안에 이뤄지지 않았다. 상태: %s' % (what, limit, self.dump()))

    def dump(self):
        return {'tasks': {t['task_id']: (t['status'], t['error_code']) for t in self.q.tasks()},
                'runs': [(r.kind, r.task_id) for r in self.d.runs.values()], 'log': self.d.last.get('log')}

    def status(self, tid):
        return self.q.task(tid)['status']

    def types(self, task_id=None):
        return [e['type'] for e in self.q.events(task_id)]

    def main_signals(self):
        """메인 세션을 띄운 순서대로 (종류, 신호 목록)."""
        return [(e['payload']['kind'], e['payload']['signals']) for e in self.q.events(type='session_started')
                if e['payload']['role'] == 'main']

    def commit_spec_task(self, scope='src/**', **kwargs):
        return self.new_task(scope=scope, commit_spec=True, **kwargs)
