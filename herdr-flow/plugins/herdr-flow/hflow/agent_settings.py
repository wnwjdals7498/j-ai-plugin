"""에이전트 켜고 끄기: 사용자 설정 `agents.json`과 `hflow crew agents` 목록.

설정은 설정 폴더(`~/.config/herdr-crew`)의 `agents.json`에 `{"disabled": [이름...]}`로 둔다. 손으로 쓰는 `local.json`,
주간 갱신이 고치는 `tiers.json`·`catalog.json`과 다른 파일이라 플러그인 갱신·`crew refresh`에도 남는다.
파일이 없으면 전부 사용이다. 파일이 깨져 있으면 전부 켠 것으로 보지 않고 오류를 낸다(꺼 둔 에이전트가 다시 뽑히지 않게).
"""
from __future__ import annotations

import json
import shutil

from . import models
from .util import expand, home, now, read_json, write_json

SETTINGS = 'agents.json'


def settings_path():
    return home() / SETTINGS


def disabled_agents():
    path = settings_path()
    if not path.exists():
        return frozenset()
    try:
        names = json.loads(path.read_text(encoding='utf-8-sig'))['disabled']
        if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
            raise ValueError('disabled는 이름 목록이어야 한다')
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError('에이전트 설정을 읽지 못했다: %s (%s). 파일을 고치거나 지운다(지우면 전부 사용)' % (path, exc)) from exc
    return frozenset(names)


def set_enabled(tiers, names, enabled):
    """이름들을 켜거나 끈다. 하나라도 모르는 이름이면 아무것도 바꾸지 않는다. 바뀐 뒤의 꺼진 이름 집합을 돌려준다."""
    if not names:
        raise ValueError('에이전트 이름이 필요하다')
    disabled = set(disabled_agents())
    # 등급표에서 사라진 이름도 꺼져 있으면 다시 켤 수 있다(설정 정리).
    known = set(tiers['agents']) | (disabled if enabled else set())
    unknown = [name for name in names if name not in known]
    if unknown:
        raise ValueError('unknown agent: %s (있는 이름: %s)' % (', '.join(unknown), ', '.join(tiers['agents'])))
    disabled = disabled - set(names) if enabled else disabled | set(names)
    write_json(settings_path(), {'disabled': sorted(disabled)})
    return frozenset(disabled)


def launch_problem(agent, config, executable):
    """herdr 서브로 띄울 수 없는 이유. 띄울 수 있으면 None."""
    if not executable:
        config_dir = config.get('config_dir')
        if config.get('kind') == 'claude' and config_dir and not expand(config_dir).is_dir():
            return '계정 설정 폴더 없음'
        return '실행 파일 없음'
    if not models.host_allowed(agent, config):
        return '이 호스트는 대상이 아님(hosts)'
    if agent == 'opencode' and not config.get('interactive_models'):
        return 'interactive_models 없음'
    if not shutil.which('herdr'):
        return 'herdr 없음'
    return None


def overview(tiers, current=None):
    """에이전트별 설치·herdr 기동 가능·사용 여부·사용량·차단 사유. 모델 목록 명령은 실행하지 않는다."""
    current = current or now()
    disabled = disabled_agents()
    usage = models.usages(tiers)
    state = read_json(home() / 'state.json', {})
    handoff = models.handoff_status()
    rows = []
    for agent, config in tiers['agents'].items():
        executable = models.find_executable(agent, config)
        problem = launch_problem(agent, config, executable)
        used = usage.get(agent, {})
        rows.append({'name': agent, 'enabled': agent not in disabled, 'installed': bool(executable),
                     'launchable': problem is None, 'problem': problem, 'five': used.get('five'), 'week': used.get('week'),
                     'blocked': models.gate_reasons(agent, used, state, handoff, current)
                     + ['scoped:%s>=95%%' % model for model, percent in used.get('scoped', {}).items() if models.over_limit(percent)]})
    return rows


def format_row(row, main=None):
    def shown(value):
        return 'unknown' if value is None else value

    return '%s: use=%s installed=%s herdr=%s 5h=%s week=%s blocked=%s%s' % (
        row['name'], 'on' if row['enabled'] else 'off', 'yes' if row['installed'] else 'no',
        'yes' if row['launchable'] else 'no(%s)' % row['problem'], shown(row['five']), shown(row['week']),
        ','.join(row['blocked']) or '-', ' (main)' if row['name'] == main else '')
