"""카탈로그·모델 선택: 등급표 로딩, 사용량 파싱, 순위 계산, 후보 선택, 모델 목록 추출.

herdr-crew `crew.py`의 선택 로직을 옮겼다. herdr 패널을 다루는 코드는 herdr_backend.py에 있다.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import mmap
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import subprocess
import time
from typing import Any

from . import proc
from .util import TEXT, expand, now, parse_time, home, read_json, same_path, write_json

PERF = {'S': 1, 'M': 2, 'L': 3}
SEED = Path(__file__).resolve().parent.parent / 'seed-tiers.json'


def load_tiers(create=False):
    path = home() / 'tiers.json'
    if not path.exists():
        if create:
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(SEED, path)
        else:
            path = SEED
    with path.open(encoding='utf-8') as stream:
        tiers = json.load(stream)
    # 호스트별 덮어쓰기(local.json): 계정 폴더·실행 명령처럼 서버마다 다른 값만 둔다.
    local = read_json(home() / 'local.json', {})
    for agent, override in (local.get('agents', {}) if isinstance(local, dict) else {}).items():
        if isinstance(override, dict) and agent in tiers.get('agents', {}):
            tiers['agents'][agent] = dict(tiers['agents'][agent], **override)
    return tiers


def claude_agents(tiers):
    return {a: c for a, c in tiers.get('agents', {}).items() if c.get('kind') == 'claude'}


def main_agent(value=None, tiers=None):
    value = value or os.environ.get('HERDR_CREW_MAIN')
    if value == 'claude':
        config = os.environ.get('CLAUDE_CONFIG_DIR') or str(Path.home() / '.claude')
        for agent, entry in claude_agents(tiers or load_tiers()).items():
            if entry.get('config_dir') and same_path(config, entry['config_dir']):
                return agent
        return 'claude-co'
    return value


def launch_spec(config):
    """claude 계열 실행 정의를 (환경 변경, argv)로 푼다. command 앞의 `env -u X`·`K=V`도 해석한다."""
    tokens = shlex.split(config.get('command', 'claude'))
    env = {}
    if tokens and tokens[0] == 'env':
        tokens = tokens[1:]
        while tokens:
            if tokens[0] == '-u' and len(tokens) > 1:
                env[tokens[1]] = None; tokens = tokens[2:]
            elif re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*=.*', tokens[0]):
                key, val = tokens[0].split('=', 1); env[key] = val; tokens = tokens[1:]
            else:
                break
    for key, val in (config.get('env') or {}).items():
        env[key] = None if val is None else str(expand(val)) if str(val).startswith('~') else str(val)
    return env, tokens or ['claude']



def normalized_window(percent, reset, current=None):
    reset_time = parse_time(reset)
    if reset_time and reset_time <= (current or now()):
        return 0
    return percent


def claude_usage(data, current=None):
    current = current or now()
    payload = data.get('data', {})
    timestamp = data.get('timestamp')
    age = max(0, current.timestamp() - timestamp / 1000) if isinstance(timestamp, (int, float)) else None
    result = {'five': normalized_window(payload.get('fiveHourPercent'), payload.get('fiveHourResetsAt'), current),
              'week': normalized_window(payload.get('weeklyPercent'), payload.get('weeklyResetsAt'), current),
              'five_reset': payload.get('fiveHourResetsAt'), 'week_reset': payload.get('weeklyResetsAt'),
              'scoped': {}, 'age_seconds': age, 'stale_cache': age is not None and age > 21600, 'source': 'claude cache'}
    for bucket in payload.get('scopedWeeklyBuckets', []):
        result['scoped'][bucket.get('id')] = normalized_window(bucket.get('percent'), bucket.get('resetsAt'), current)
    return result


def find_rates(obj):
    if isinstance(obj, dict):
        if isinstance(obj.get('rate_limits'), dict):
            return obj['rate_limits']
        for value in obj.values():
            found = find_rates(value)
            if found is not None:
                return found
    if isinstance(obj, list):
        for value in obj:
            found = find_rates(value)
            if found is not None:
                return found
    return None


def codex_usage(lines, current=None):
    rates = None
    for line in lines:
        try:
            found = find_rates(json.loads(line))
            if found is not None:
                rates = found
        except (ValueError, TypeError):
            continue
    result: dict[str, Any] = {'source': 'codex session', 'scoped': {}}
    for window in (rates or {}).get('primary', {}), (rates or {}).get('secondary', {}):
        if not isinstance(window, dict) or not isinstance(window.get('window_minutes'), (int, float)):
            continue
        key = 'week' if window['window_minutes'] >= 1440 else 'five'
        result[key] = normalized_window(window.get('used_percent'), window.get('resets_at'), current)
        reset = parse_time(window.get('resets_at'))
        result[key + '_reset'] = reset.isoformat() if reset else None
    return result


def hud_usage(data, current=None):
    """~/.hud/hud.mjs 캐시(/api/oauth/usage 원본)를 claude_usage 형식으로 바꾼다."""
    payload = data.get('data') or {}
    scoped = []
    for key, value in payload.items():
        if key.startswith('seven_day_') and isinstance(value, dict) and isinstance(value.get('utilization'), (int, float)):
            scoped.append({'id': key[len('seven_day_'):], 'percent': value['utilization'], 'resetsAt': value.get('resets_at')})
    for limit in payload.get('limits') or []:
        scope = (limit or {}).get('scope') or {}
        model = scope.get('model') if isinstance(scope, dict) else None
        if isinstance(model, dict) and limit.get('group') != 'session' and isinstance(limit.get('percent'), (int, float)):
            name = str(model.get('id') or model.get('display_name') or '').lower()
            scoped.append({'id': next((a for a in ('haiku', 'sonnet', 'opus', 'fable') if a in name), name), 'percent': limit['percent'], 'resetsAt': limit.get('resets_at')})
    five, week = payload.get('five_hour') or {}, payload.get('seven_day') or {}
    converted = {'timestamp': data.get('fetchedAt'), 'data': {
        'fiveHourPercent': five.get('utilization'), 'fiveHourResetsAt': five.get('resets_at'),
        'weeklyPercent': week.get('utilization'), 'weeklyResetsAt': week.get('resets_at'), 'scopedWeeklyBuckets': scoped}}
    return dict(claude_usage(converted, current), source='hud cache')


def hud_cache_path(config_dir):
    # hud.mjs: sha1(path.resolve(dir).toLowerCase()).slice(0, 10)
    digest = hashlib.sha1(os.path.abspath(expand(config_dir)).lower().encode('utf-8')).hexdigest()[:10]
    return Path(os.environ.get('HERDR_CREW_HUD_DIR', str(Path.home() / '.hud'))).expanduser() / 'cache' / f'claude-usage-{digest}.json'


def claude_dir_usage(config_dir):
    found = []
    omc = expand(config_dir) / 'plugins/oh-my-claudecode/.usage-cache-anthropic.json'
    if omc.exists():
        found.append(claude_usage(read_json(omc, {})))
    hud = hud_cache_path(config_dir)
    data = read_json(hud, {}) if hud.exists() else {}
    if isinstance(data.get('data'), dict) and isinstance(data.get('fetchedAt'), (int, float)):
        found.append(hud_usage(data))
    found = [u for u in found if u.get('age_seconds') is not None] or found
    return min(found, key=lambda u: u.get('age_seconds') if u.get('age_seconds') is not None else float('inf')) if found else {'source': 'unknown'}


def usages(tiers=None):
    result = {}
    for agent, config in claude_agents(tiers or load_tiers()).items():
        result[agent] = claude_dir_usage(config['config_dir']) if config.get('config_dir') else {'source': 'unknown'}
    files = list((Path.home() / '.codex/sessions').glob('*/*/*/*.jsonl'))
    if files:
        try:
            path = max(files, key=lambda p: p.stat().st_mtime)
            with path.open(encoding='utf-8') as stream:
                result['codex'] = codex_usage(stream)
            result['codex']['age_seconds'] = max(0, time.time() - path.stat().st_mtime)
        except OSError:
            result['codex'] = {'source': 'unknown'}
    else:
        result['codex'] = {'source': 'unknown'}
    result.update({'agy': {'source': 'unknown'}, 'opencode': {'source': 'unknown'}})
    return result


def rank(tiers, models, task, secret=False, avoid=(), allow_user_only=False):
    if task not in tiers['tasks']:
        raise ValueError('unknown task: ' + task)
    representatives: dict[str, tuple[tuple[Any, ...], dict[str, Any]]] = {}
    for index, (key, info) in enumerate(tiers['tiers'].items()):
        agent, model = key.split(':', 1)
        config = tiers['agents'].get(agent, {})
        if models is not None and not config.get('volatile_models') and (agent not in models or (models[agent] and model not in models[agent])):
            continue
        if (PERF[info['perf']] < PERF[tiers['tasks'][task]['min_perf']] or
                (info.get('user_only') and not allow_user_only) or agent in avoid or
                (secret and config.get('external_free')) or
                ('interactive_models' in config and model not in config['interactive_models'])):
            continue
        candidate = dict(info, agent=agent, model=model, key=key, index=index)
        score = (info['cost'], -PERF[info['perf']], index)
        if agent not in representatives or score < representatives[agent][0]:
            representatives[agent] = (score, candidate)
    order = tiers.get('tie_order', [])
    return sorted((v[1] for v in representatives.values()), key=lambda c: (c['cost'], -PERF[c['perf']], order.index(c['agent']) if c['agent'] in order else len(order)))


def handoff_status():
    try:
        done = proc.run([shutil.which('handoff') or 'handoff', 'status'], capture_output=True, timeout=10, check=False, **TEXT)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    return {m.group(1): m.group(2) for line in done.stdout.splitlines() if (m := re.match(r'^\s*\d+\.\s+(\S+)\s+(\S+)', line))}


def over_limit(percent):
    return isinstance(percent, (int, float)) and percent >= 95


def gate_reasons(agent, usage, state, handoff, current, model=None):
    """에이전트 하나를 지금 고르지 못하는 사유(사용량 95%·쿨다운·handoff). `model`을 주면 그 모델의 범위 사용량도 본다."""
    windows = [('5h', usage.get('five')), ('week', usage.get('week')), ('scoped', usage.get('scoped', {}).get(model))]
    reasons = [label + '>=95%' for label, value in windows if over_limit(value)]
    until = parse_time(state.get(agent, {}).get('until'))
    if until and until > current:
        reasons.append('cooldown')
    if agent in ('agy', 'codex') and handoff.get(agent) in ('cooldown', 'login_required', 'disabled'):
        reasons.append('handoff:' + handoff[agent])
    return reasons


def select_candidates(candidates, main, usage, state, handoff, current=None, live_models=None, disabled=()):
    current = current or now()
    for c in candidates:
        if c['agent'].startswith('_'):
            continue
        u = usage.get(c['agent'], {})
        c['effective_cost'] = c['cost']
        reset = parse_time(u.get('week_reset'))
        if reset and 0 < (reset - current).total_seconds() <= 86400 and isinstance(u.get('week'), (int, float)) and u['week'] <= 50 and c['cost'] < 3:
            c['effective_cost'] = 0.5
        reasons = ['disabled'] if c['agent'] in disabled else []
        if live_models is not None and c['agent'] in live_models and c['model'] not in live_models[c['agent']]:
            reasons.append('not-listed')
        c['reasons'] = reasons + gate_reasons(c['agent'], u, state, handoff, current, c['model'])
    candidates[:] = [c for c in candidates if not c['agent'].startswith('_')]
    candidates.sort(key=lambda c: (c['agent'] == main, c['effective_cost'], -PERF[c['perf']]))
    selected = next((c for c in candidates if not c['reasons']), None)
    fallback = bool(selected and selected['agent'] == main and any(c['agent'] != main and c['agent'] not in disabled for c in candidates))
    return selected, fallback


def binary_aliases(path):
    names = ('haiku', 'sonnet', 'opus', 'fable')
    with open(os.path.realpath(path), 'rb') as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as mapped:
        # 2.1.339 이후 실행 파일은 JS 문자열을 따옴표 없이 묶어 두므로, 에이전트 도구의 모델 별칭 안내문을 먼저 본다.
        listed = re.search(rb'Model override \(((?:`[a-z]+`, )+)or a full ID\)', mapped)
        if listed:
            return [name for name in names if b'`' + name.encode() + b'`' in listed.group(1)]
        return [name for name in names if mapped.find(('"' + name + '"').encode()) != -1]


def find_executable(agent, config):
    """설치 감지: 실행 파일 경로. 없거나 claude 계열의 계정 설정 폴더가 없으면 None."""
    if config.get('kind') != 'claude':
        return shutil.which(agent)
    executable = shutil.which(launch_spec(config)[1][0])
    if executable and config.get('config_dir') and not expand(config['config_dir']).is_dir():
        return None
    return executable


def host_allowed(agent, config):
    return not (agent == 'opencode' and config.get('hosts') and socket.gethostname() not in config['hosts'])


def extract_models(tiers):
    models: dict[str, list[str]] = {}
    errors = {}
    for agent, config in tiers['agents'].items():
        executable = find_executable(agent, config)
        if not executable or not host_allowed(agent, config):
            continue
        models[agent] = []
        try:
            if agent.startswith('claude-'):
                binary = shutil.which('claude')
                if not binary:
                    raise OSError('claude executable not found')
                models[agent] = binary_aliases(binary)
            else:
                args = {'agy': ['agy', 'models'], 'codex': ['codex', 'debug', 'models'], 'opencode': ['opencode', 'models']}[agent]
                result = proc.run([executable] + args[1:], capture_output=True, timeout=90, check=True, **TEXT)
                if agent == 'codex':
                    models[agent] = [m['slug'] for m in json.loads(result.stdout)['models'] if m.get('visibility') == 'list']
                elif agent == 'agy':
                    models[agent] = [line.split('\t')[0].strip() for line in result.stdout.splitlines() if '\t' in line and line.split('\t')[0].strip() and not line.lower().startswith('fetching')]
                else:
                    models[agent] = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            errors[agent] = str(exc)
    return models, errors


def get_live_models(tiers, candidates, state, current=None):
    current = current or now()
    cache = state.get('_live_models', {})
    if not isinstance(cache, dict):
        cache = {}
    result = {}
    changed = False
    for agent in dict.fromkeys(c['agent'] for c in candidates):
        config = tiers['agents'].get(agent, {})
        if not config.get('volatile_models'):
            continue
        entry = cache.get(agent, {})
        at = parse_time(entry.get('at')) if isinstance(entry, dict) else None
        age = (current - at).total_seconds() if at else None
        if age is not None and 0 <= age < 900 and isinstance(entry.get('models'), list):
            result[agent] = entry['models']
            continue
        models, errors = extract_models({'agents': {agent: config}})
        if agent not in errors and agent in models:
            result[agent] = models[agent]
            cache[agent] = {'at': current.isoformat(), 'models': models[agent]}
            changed = True
    if changed:
        state['_live_models'] = cache
        write_json(home() / 'state.json', state)
    return result


def make_catalog(tiers, models, errors):
    installed = {a + ':' + m for a, entries in models.items() for m in entries}
    known = set(tiers['tiers'])
    tasks = {}
    for task in tiers['tasks']:
        ranked = rank(tiers, models, task)
        tasks[task] = {'per_agent': {c['agent']: c['model'] for c in ranked}, 'priority': [c['key'] for c in ranked]}
    return {'updated_at': now().isoformat(), 'models': models, 'untiered': sorted(installed - known),
            'missing': sorted(known - installed), 'tasks': tasks, 'errors': errors}
