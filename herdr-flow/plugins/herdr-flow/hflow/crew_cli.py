"""`hflow crew` 명령: herdr-crew `crew.py`와 같은 하위 명령·출력·종료 코드.

status | models | refresh | pick | slot | launch | release | cooldown | rundir | agents
종료 코드: 0 정상, 2 잘못된 인자·설정, 3 카탈로그 STALE, 4 선택 불가·슬롯 없음·BLOCKED, 5 실행 오류.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time

from . import agent_settings
from . import herdr_backend as backend
from . import models
from .util import WINDOWS, home, now, parse_time, read_json, write_json


def emit(data, json_output=False):
    print(json.dumps(data, ensure_ascii=False, indent=2) if json_output else data)


def add_common(parser, suppress=False):
    default = argparse.SUPPRESS if suppress else None
    parser.add_argument('--main', choices=['claude', 'claude-co', 'claude-per', 'codex', 'agy', 'opencode'], default=default)
    parser.add_argument('--json', action='store_true', default=argparse.SUPPRESS if suppress else False)


def parser_build():
    p = argparse.ArgumentParser(prog='hflow crew', description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_common(p)
    subs = p.add_subparsers(dest='cmd', required=True)
    for name in ['status', 'models', 'refresh', 'pick', 'slot', 'launch', 'release', 'cooldown', 'rundir', 'agents']:
        sub = subs.add_parser(name)
        add_common(sub, True)
        if name == 'refresh': sub.add_argument('--dry-run', action='store_true')
        if name == 'pick':
            sub.add_argument('task'); sub.add_argument('--secret', action='store_true'); sub.add_argument('--avoid', action='append', default=[])
            sub.add_argument('--allow-stale', action='store_true'); sub.add_argument('--allow-user-only', action='store_true')
        # Windows(Git Bash)의 PWD는 /d/... 형식이라 herdr.exe가 못 읽는다.
        if name == 'slot': sub.add_argument('--cwd', default=str(Path.cwd()) if WINDOWS else os.environ.get('PWD', str(Path.cwd())))
        if name == 'launch':
            sub.add_argument('agent'); sub.add_argument('model'); sub.add_argument('--pane', required=True); sub.add_argument('--name'); sub.add_argument('--effort'); sub.add_argument('--timeout', type=int, default=60000)
        if name == 'release': sub.add_argument('target')
        if name == 'agents':
            sub.add_argument('action', nargs='?', choices=['list', 'enable', 'disable'], default='list'); sub.add_argument('names', nargs='*')
        if name == 'cooldown':
            sub.add_argument('agent', nargs='?'); sub.add_argument('--minutes', type=int); sub.add_argument('--reason', default=''); sub.add_argument('--clear', metavar='AGENT')
    return p


def run(args, herdr=None):
    herdr = herdr or backend.Herdr()
    tiers = models.load_tiers(create=args.cmd == 'refresh' and not args.dry_run)
    main = models.main_agent(args.main, tiers)
    if args.cmd == 'models':
        found, errors = models.extract_models(tiers)
        if args.json: emit({'models': found, 'errors': errors}, True)
        else:
            for agent in tiers['agents']: print(f"{agent}: {len(found.get(agent, []))} {errors.get(agent, '')}")
    elif args.cmd == 'refresh':
        found, errors = models.extract_models(tiers)
        catalog = models.make_catalog(tiers, found, errors)
        old = read_json(home() / 'catalog.json', {})
        changes = {task: {'before': old.get('tasks', {}).get(task, {}).get('priority', []), 'after': value['priority']} for task, value in catalog['tasks'].items() if old.get('tasks', {}).get(task, {}).get('priority', []) != value['priority']}
        if not args.dry_run: write_json(home() / 'catalog.json', catalog)
        if args.json: emit(dict(catalog, changes=changes), True)
        else:
            print('untiered:', ', '.join(catalog['untiered']) or '-')
            print('missing:', ', '.join(catalog['missing']) or '-')
            for task, value in catalog['tasks'].items(): print(task + ': ' + ', '.join(value['priority']))
            print('changes:', json.dumps(changes, ensure_ascii=False))
            for agent, error in errors.items(): print(f'error {agent}: {error}')
    elif args.cmd == 'pick':
        if main not in tiers['agents']: raise ValueError('main agent is required')
        catalog = read_json(home() / 'catalog.json', None)
        updated = parse_time(catalog.get('updated_at')) if isinstance(catalog, dict) else None
        stale = not updated or (now() - updated).total_seconds() >= 168 * 3600
        if stale and not args.allow_stale:
            emit({'error': 'STALE'} if args.json else 'STALE: refresh catalog', args.json); return 3
        if stale and not args.json: print('STALE: using available catalog or seed')
        ranked = models.rank(tiers, catalog.get('models') if catalog else None, args.task, args.secret, args.avoid, args.allow_user_only)
        disabled = agent_settings.disabled_agents()
        usage = models.usages(tiers)
        state = read_json(home() / 'state.json', {})
        live_models = models.get_live_models(tiers, [c for c in ranked if c['agent'] not in disabled], state)
        selected, fallback = models.select_candidates(ranked, main, usage, state, models.handoff_status(), live_models=live_models, disabled=disabled)
        off = sorted({c['agent'] for c in ranked if c['agent'] in disabled})
        if args.json:
            data = {'selected': selected, 'main_fallback': fallback, 'stale': stale, 'candidates': ranked}
            if off: data['disabled'] = off
            emit(data, True)
        elif selected:
            u = usage.get(selected['agent'], {})
            print(f"PICK {selected['key']} cost={selected['effective_cost']} perf={selected['perf']} 5h={u.get('five', 'unknown')}% week={u.get('week', 'unknown')}% reset={u.get('week_reset') or 'unknown'} reason={'MAIN_FALLBACK' if fallback else 'available'}")
            print('hflow crew launch ' + shlex.quote(selected['agent']) + ' ' + shlex.quote(selected['model']) + ' --pane <pane>')
            for c in ranked: print(f"{c['key']}: {'selected' if c is selected else ','.join(c['reasons']) or 'lower priority'}")
        else:
            print('ALL_GATED')
            if off:
                for c in ranked: print(f"{c['key']}: {','.join(c['reasons'])}")
                head = '맡길 수 있는 에이전트가 모두 꺼져 있다' if all(c['agent'] in disabled for c in ranked) else '꺼 둔 에이전트가 있다'
                print(f"{head}({', '.join(off)}). `hflow crew agents`로 확인하고 `hflow crew agents enable <이름>`으로 켠다")
        return 0 if selected else 4
    elif args.cmd == 'status':
        catalog = read_json(home() / 'catalog.json', {})
        updated = parse_time(catalog.get('updated_at'))
        summary = {'main': main, 'updated_at': catalog.get('updated_at'), 'catalog_age_seconds': max(0, (now() - updated).total_seconds()) if updated else None, 'usage': models.usages(tiers), 'panes': []}
        if os.environ.get('HERDR_WORKSPACE_ID'):
            try: summary['panes'] = backend.subs_panes(herdr, backend.workspace())[1]
            except RuntimeError as exc: summary['herdr_error'] = str(exc)
        if args.json: emit(summary, True)
        else:
            print('main:', main or 'unknown', 'catalog:', summary['updated_at'] or 'unknown', 'age_seconds:', summary['catalog_age_seconds'])
            for agent, u in summary['usage'].items(): print(f"{agent}: 5h={u.get('five', 'unknown')} week={u.get('week', 'unknown')} reset={u.get('five_reset', 'unknown')}/{u.get('week_reset', 'unknown')} source={u.get('source')} age={u.get('age_seconds', 'unknown')} stale_cache={u.get('stale_cache', False)}")
            names = {}
            if summary['panes']:
                try:
                    names = {backend.pane_id(a): a.get('name') for a in backend.items(herdr.run(['agent', 'list']), 'agents')}
                except RuntimeError:
                    pass
            for pane in summary['panes']:
                name = pane.get('name') or names.get(backend.pane_id(pane)) or '-'
                agent = pane.get('agent') or 'shell'
                print(f"sub {backend.pane_id(pane)} name={name} agent={agent} status={pane.get('agent_status') or '-'}")
    elif args.cmd == 'slot':
        try:
            result = backend.allocate_slot(herdr, args.cwd)
        except backend.NoSlot as exc:
            emit({'error': 'NO_SLOT', 'panes': exc.panes} if args.json else 'NO_SLOT ' + json.dumps(exc.panes, ensure_ascii=False), args.json); return 4
        emit({'pane': result} if args.json else result, args.json)
    elif args.cmd == 'launch':
        # 사용자 지정이 규칙보다 우선한다: 이름으로 지정한 기동은 막지 않고 알리기만 한다.
        try:
            if args.agent in agent_settings.disabled_agents():
                print(f'WARNING: {args.agent}은(는) 꺼 둔 에이전트다. 이름을 지정했으므로 띄운다(pick·데몬은 고르지 않는다)', file=sys.stderr)
        except ValueError as exc:
            print('WARNING: ' + str(exc), file=sys.stderr)
        def show(command):
            if not args.json: print(command, flush=True)
        state, name, commands = backend.launch_agent(herdr, tiers, args.agent, args.model, args.pane, args.name, args.effort,
                                                     args.timeout, on_command=show, clock=time.monotonic, sleep=time.sleep)
        if state == 'BLOCKED':
            emit({'blocked': name, 'pane': args.pane} if args.json else f'BLOCKED {name} {args.pane}', args.json)
            return 4
        emit({'ready': name, 'pane': args.pane, 'commands': commands} if args.json else f'READY {name} {args.pane}', args.json)
    elif args.cmd == 'release':
        _, panes = backend.subs_panes(herdr, backend.workspace())
        match = next((p for p in panes if backend.pane_id(p) == args.target), None)
        if match is None:
            agents = backend.items(herdr.run(['agent', 'list']), 'agents')
            named = next((a for a in agents if a.get('name') == args.target), None)
            match = next((p for p in panes if named and backend.pane_id(p) == backend.pane_id(named)), None)
        if match is None: raise ValueError('target is not in subs')
        herdr.run(['pane', 'close', backend.pane_id(match)])
        emit({'closed': backend.pane_id(match)} if args.json else 'CLOSED ' + backend.pane_id(match), args.json)
    elif args.cmd == 'cooldown':
        agent = args.clear or args.agent
        if agent not in tiers['agents'] or (args.clear and (args.agent or args.minutes is not None)) or (not args.clear and (args.minutes is None or args.minutes <= 0)):
            raise ValueError('specify an agent and positive --minutes, or --clear agent')
        state = read_json(home() / 'state.json', {})
        if args.clear: state.pop(agent, None)
        else: state[agent] = {'until': (now() + dt.timedelta(minutes=args.minutes)).isoformat(), 'reason': args.reason}
        write_json(home() / 'state.json', state)
        emit(state if args.json else f'cooldown {agent}: ' + ('cleared' if args.clear else state[agent]['until']), args.json)
    elif args.cmd == 'agents':
        if args.action == 'list':
            if args.names: raise ValueError('list takes no names')
            rows = agent_settings.overview(tiers)
            if args.json: emit({'agents': rows, 'settings': str(agent_settings.settings_path())}, True)
            else:
                for row in rows: print(agent_settings.format_row(row, main))
                print('바꾸기: hflow crew agents disable|enable <이름>...')
        else:
            disabled = agent_settings.set_enabled(tiers, args.names, args.action == 'enable')
            if args.json: emit({'disabled': sorted(disabled)}, True)
            else:
                for name in args.names: print(f"{name}: use={'off' if name in disabled else 'on'}")
                print('disabled: ' + (', '.join(sorted(disabled)) or '-'))
                if set(tiers['agents']) <= disabled: print('WARNING: 모든 에이전트가 꺼졌다. pick과 데몬이 고를 것이 없다')
    elif args.cmd == 'rundir':
        path = backend.rundir()
        emit({'path': str(path)} if args.json else str(path), args.json)
    return 0


def main_cli(argv=None):
    args = parser_build().parse_args(argv)
    try:
        return run(args)
    except (ValueError, KeyError) as exc:
        print('ERROR: ' + str(exc), file=sys.stderr); return 2
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print('ERROR: ' + str(exc), file=sys.stderr); return 5


if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    sys.exit(main_cli())
