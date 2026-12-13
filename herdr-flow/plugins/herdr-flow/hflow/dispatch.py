"""데몬의 모델 배정: 작업 유형·재시도 횟수 -> 모델 성능 등급 매핑과 `crew pick`과 같은 선택.

설계서의 `size_budget`(S/M/L = 한 세션 컨텍스트의 20/40/60% 예산)과 herdr-crew의 모델 성능 등급(`tiers.json`의 perf S/M/L,
작업 종류 lookup|edit|impl|review|hard)은 이름만 같은 별개 필드다. 이 모듈은 `size_budget`을 읽지 않는다.
"""
from __future__ import annotations

import collections

from . import agent_settings, models
from .util import home, now, parse_time, read_json

# 작업 유형 -> herdr-crew 작업 종류(`tiers.json`의 tasks). 재시도 매핑은 아래 `HARD_AFTER`.
CREW_TASK = {
    'PLAN': 'review',
    'VERIFY': 'review',
    'RESEARCH': 'lookup',
    'EDIT': 'impl',
    'DELETE': 'edit',
}
MAIN_CREW_TASK = 'review'   # 비상주 메인
HARD_AFTER = 2              # 이만큼 시도하고도 못 끝낸 작업은 `hard`로 올린다(CONTEXT_HANDOFF는 시도로 세지 않는다)
STALE_SECONDS = 168 * 3600

Pick = collections.namedtuple('Pick', 'agent model key crew_task fallback')
Wait = collections.namedtuple('Wait', 'reason detail')


def crew_task(task):
    """작업 한 건의 모델 종류. `attempt`는 리스를 잡을 때마다 오르므로 PENDING일 때는 지난 시도 수다."""
    if task['attempt'] >= HARD_AFTER:
        return 'hard'
    return CREW_TASK[task['type']]


class CrewPicker:
    """`hflow crew pick`과 같은 순서(순위표 -> 사용률 95%·쿨다운 -> 가성비)로 모델을 고른다.

    카탈로그·사용량·상태 파일 읽기는 `loaders`로 바꿔 끼울 수 있다(시험용). 기본은 `~/.config/herdr-crew`를 읽는다.
    """

    def __init__(self, stale_policy='block', loaders=None, clock=None):
        self.stale_policy = stale_policy
        self.loaders = loaders or {}
        self.clock = clock or now
        self._tiers = None

    def _load(self, name, default):
        loader = self.loaders.get(name)
        if loader:
            return loader()
        return default()

    def tiers(self):
        return self._load('tiers', models.load_tiers)

    def agents(self):
        """에이전트 이름 -> 호스트(`claude`·`codex`·`agy`·그 밖은 이름 그대로)."""
        tiers = self.tiers()
        return {name: ('claude' if config.get('kind') == 'claude' else name) for name, config in tiers.get('agents', {}).items()}

    def is_disabled(self, agent):
        """사용자가 꺼 둔 에이전트인지. 설정 파일이 깨져 있으면 ValueError."""
        return agent in self._load('disabled', agent_settings.disabled_agents)

    def pick(self, crew_task_name, avoid=()):
        tiers = self.tiers()
        catalog = self._load('catalog', lambda: read_json(home() / 'catalog.json', None))
        updated = parse_time(catalog.get('updated_at')) if isinstance(catalog, dict) else None
        stale = not updated or (self.clock() - updated).total_seconds() >= STALE_SECONDS
        if stale and self.stale_policy != 'allow':
            return Wait('CATALOG_STALE', '카탈로그를 갱신한다(`hflow crew refresh`)')
        ranked = models.rank(tiers, catalog.get('models') if isinstance(catalog, dict) else None, crew_task_name, False, tuple(avoid))
        if not ranked:
            return Wait('NO_CANDIDATE', '%s 작업을 맡을 수 있는 모델이 없다' % crew_task_name)
        try:
            disabled = self._load('disabled', agent_settings.disabled_agents)
        except ValueError as exc:
            return Wait('AGENT_SETTINGS', str(exc))
        usage = self._load('usage', lambda: models.usages(tiers))
        state = self._load('state', lambda: read_json(home() / 'state.json', {}))
        handoff = self._load('handoff', models.handoff_status)
        live = self._load('live_models', lambda: models.get_live_models(tiers, [c for c in ranked if c['agent'] not in disabled], state))
        selected, fallback = models.select_candidates(ranked, None, usage, state, handoff, current=self.clock(), live_models=live,
                                                      disabled=disabled)
        if not selected:
            if all(c['agent'] in disabled for c in ranked):
                return Wait('ALL_DISABLED', '맡길 수 있는 에이전트가 모두 꺼져 있다(%s). `hflow crew agents enable <이름>`으로 켠다'
                            % ', '.join(sorted({c['agent'] for c in ranked})))
            reasons = sorted({r for c in ranked for r in c.get('reasons', [])})
            return Wait('ALL_GATED', ','.join(reasons) or '모든 후보가 사용 불가')
        return Pick(selected['agent'], selected['model'], selected['key'], crew_task_name, fallback)

    def cooldown(self, agent, seconds, reason=''):
        """한도를 만난 에이전트를 쉬게 한다(`hflow crew cooldown`과 같은 파일)."""
        import datetime as dt
        from .util import write_json
        setter = self.loaders.get('set_cooldown')
        if setter:
            setter(agent, seconds, reason)
            return
        state = read_json(home() / 'state.json', {})
        state[agent] = {'until': (self.clock() + dt.timedelta(seconds=seconds)).isoformat(), 'reason': reason}
        write_json(home() / 'state.json', state)
