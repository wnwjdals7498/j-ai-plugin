"""`hflow crew` 명령: herdr-crew `crew.py`와 같은 하위 명령·출력·종료 코드.

status | models | refresh | pick | slot | launch | release | cooldown | rundir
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
    for name in ['status', 'models', 'refresh', 'pick', 'slot', 'launch', 'release', 'cooldown', 'rundir']:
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
        usage = models.usages(tiers)
        state = read_json(home() / 'state.json', {})
        live_models = models.get_live_models(tiers, ranked, state)
        selected, fallback = models.select_candidates(ranked, main, usage, state, models.handoff_status(), live_models=live_models)
        if args.json:
            emit({'selected': selected, 'main_fallback': fallback, 'stale': stale, 'candidates': ranked}, True)
        elif selected:
            u = usage.get(selected['agent'], {})
            print(f"PICK {selected['key']} cost={selected['effective_cost']} perf={selected['perf']} 5h={u.get('five', 'unknown')}% week={u.get('week', 'unknown')}% reset={u.get('week_reset') or 'unknown'} reason={'MAIN_FALLBACK' if fallback else 'available'}")
            print('hflow crew launch ' + shlex.quote(selected['agent']) + ' ' + shlex.quote(selected['model']) + ' --pane <pane>')
            for c in ranked: print(f"{c['key']}: {'selected' if c is selected else ','.join(c['reasons']) or 'lower priority'}")
        else: print('ALL_GATED')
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
        wid = backend.workspace(); tab, panes = backend.subs_panes(herdr, wid)
        if tab is None:
            data = herdr.run(['tab', 'create', '--workspace', wid, '--cwd', args.cwd, '--label', 'subs', '--no-focus', '--env', 'HERDR_CREW_ROLE=sub'])
            result = data['result']['root_pane']['pane_id']
        else:
            result = None
            for pane in panes:
                if 'agent' in pane: continue
                info = herdr.run(['pane', 'process-info', '--pane', backend.pane_id(pane)])
                info = info.get('result', info)
                info = info.get('process_info', info)
                processes = info.get('foreground_processes', [])
                if processes and all(backend.process_name(p.get('name', '') if isinstance(p, dict) else p) in backend.SHELLS for p in processes):
                    result = backend.pane_id(pane); break
            if result is None and len(panes) < 4 and panes:
                layout = herdr.run(['pane', 'layout', '--pane', backend.pane_id(panes[0])])
                layout = layout.get('result', layout)
                rectangles = backend.items(layout.get('layout', layout), 'panes')
                candidates = [p for p in rectangles if backend.pane_id(p) in {backend.pane_id(x) for x in panes}]
                chosen = max(candidates, key=lambda p: p['rect']['width'] * p['rect']['height'])
                rect = chosen['rect']
                data = herdr.run(['pane', 'split', backend.pane_id(chosen), '--direction', backend.split_direction(rect['width'], rect['height']), '--cwd', args.cwd, '--no-focus', '--env', 'HERDR_CREW_ROLE=sub'])
                result = data['result']['pane']['pane_id']
            if result is None:
                emit({'error': 'NO_SLOT', 'panes': panes} if args.json else 'NO_SLOT ' + json.dumps(panes, ensure_ascii=False), args.json); return 4
        emit({'pane': result} if args.json else result, args.json)
    elif args.cmd == 'launch':
        agent = args.agent
        if agent not in tiers['agents']: raise ValueError('unknown agent')
        config = tiers['agents'][agent]
        if agent == 'opencode' and args.model not in config.get('interactive_models', []): raise ValueError('model is not interactive')
        name = args.name or backend.generate_name(backend.workspace(), args.pane, agent); backend.validate_name(name)
        if args.timeout < 0: raise ValueError('invalid timeout')
        commands = []
        def execute(cmd):
            commands.append('herdr ' + shlex.join(cmd))
            if not args.json: print(commands[-1], flush=True)
            return herdr.run(cmd)
        if agent.startswith('claude-'):
            execute(['pane', 'run', args.pane, backend.shell_command(backend.pane_shell(herdr, args.pane), config, args.model)])
            deadline = time.monotonic() + args.timeout / 1000
            while True:
                try: execute(['agent', 'get', args.pane]); break
                except RuntimeError:
                    if time.monotonic() >= deadline: raise
                    time.sleep(min(1, max(0, deadline - time.monotonic())))
            execute(['agent', 'rename', args.pane, name])
            waited = execute(['agent', 'wait', name, '--until', 'idle', '--until', 'blocked', '--timeout', '60000'])
            if isinstance(waited, dict) and waited.get('result', {}).get('agent', {}).get('agent_status') == 'blocked':
                emit({'blocked': name, 'pane': args.pane} if args.json else f'BLOCKED {name} {args.pane}', args.json)
                return 4
        else:
            cmd = ['agent', 'start', name, '--kind', config['kind'], '--pane', args.pane]
            if agent == 'agy': cmd += ['--', '--model', args.model]
            if agent == 'codex': cmd += ['--', '-m', args.model, '-c', 'model_reasoning_effort=' + (args.effort or config.get('effort', 'high'))]
            try:
                execute(cmd)
            except backend.HerdrError as exc:
                if exc.code != 'agent_not_ready':
                    raise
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
