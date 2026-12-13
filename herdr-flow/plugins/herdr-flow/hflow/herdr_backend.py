"""herdr 백엔드: herdr 명령 실행, subs 탭 슬롯 배치, 서브 기동 명령 생성."""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from pathlib import Path

from . import models, proc
from .util import TEXT, WINDOWS, process_name

SHELLS = {'bash', 'zsh', 'sh', 'fish', 'dash', 'pwsh', 'powershell', 'cmd', 'nu'}


def ps_quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def shell_command(shell, config, model, extra_env=None, extra_args=None, cwd=None):
    """서브 패널 셸 문법에 맞춘 claude 실행 줄. 추가 인자가 없으면 기존 형식을 그대로 유지한다.

    `extra_env`(이름 -> 값, 값이 None이면 해제)는 이 프로세스에만 넣을 환경 변수, `extra_args`는 `--model` 앞에 붙일 인자,
    `cwd`는 먼저 옮겨 갈 폴더다(데몬이 쓴다. 이미 열려 있는 빈 패널은 다른 폴더에 있을 수 있어서).
    `HERDR_CREW_ROLE`은 기본이 `sub`이고 `extra_env`로 바꾸거나(None이면 해제) 할 수 있다(메인 세션).
    """
    env, argv = models.launch_spec(config)
    merged = {'HERDR_CREW_ROLE': 'sub'}
    merged.update(extra_env or {})
    sets = [(k, v) for k, v in merged.items() if v is not None]
    unsets = [k for k, v in merged.items() if v is None]
    argv = list(argv) + [str(a) for a in (extra_args or [])]
    if shell == 'posix':
        move = 'cd %s && ' % shlex.quote(str(cwd)) if cwd else ''
        head = move + ' '.join('%s=%s' % (k, shlex.quote(str(v))) for k, v in sets)
        if config.get('env') or extra_args or unsets:
            prefix = ['env'] + [x for k in unsets for x in ('-u', k)]
            prefix += [x for k, v in env.items() for x in (['-u', k] if v is None else [k + '=' + v])]
            return head + ' ' + shlex.join(prefix + argv) + ' --model ' + shlex.quote(model)
        return head + ' ' + config['command'] + ' --model ' + shlex.quote(model)
    if shell == 'cmd':
        move = 'cd /d "%s" && ' % cwd if cwd else ''
        parts = ['set "%s=%s"' % (k, v) for k, v in sets] + ['set "%s="' % k for k in unsets]
        parts += ['set "' + k + '=' + ('' if v is None else v) + '"' for k, v in env.items()]
        return move + ' && '.join(parts + [subprocess.list2cmdline(argv + ['--model', model])])
    move = 'Set-Location -LiteralPath %s; ' % ps_quote(cwd) if cwd else ''
    parts = ['$env:%s=%s' % (k, ps_quote(v)) for k, v in sets] + ['Remove-Item Env:%s -ErrorAction SilentlyContinue' % k for k in unsets]
    for key, val in env.items():
        parts.append(f'Remove-Item Env:{key} -ErrorAction SilentlyContinue' if val is None else f'$env:{key}={ps_quote(val)}')
    return move + '; '.join(parts + ['& ' + ' '.join(ps_quote(x) for x in argv + ['--model', model])])


def pane_shell(herdr, pane):
    try:
        info = herdr.run(['pane', 'process-info', '--pane', pane])
        info = info.get('result', info) if isinstance(info, dict) else {}
        info = info.get('process_info', info)
        names = [process_name(p.get('name', '') if isinstance(p, dict) else p) for p in info.get('foreground_processes', [])]
    except (RuntimeError, AttributeError):
        names = []
    for name in names:
        if name in ('pwsh', 'powershell'): return 'powershell'
        if name == 'cmd': return 'cmd'
        if name in SHELLS: return 'posix'
    return 'powershell' if WINDOWS else 'posix'



class HerdrError(RuntimeError):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


class Herdr:
    def run(self, args):
        try:
            result = proc.run([proc.which('herdr') or 'herdr'] + args, capture_output=True, check=False, **TEXT)
        except OSError as exc:
            raise RuntimeError(str(exc)) from exc
        if result.returncode:
            message = result.stderr.strip() or result.stdout.strip() or 'herdr failed'
            code = None
            for output in (result.stderr, result.stdout):
                try:
                    data = json.loads(output)
                    error = data.get('error', {}) if isinstance(data, dict) else {}
                    if isinstance(error, dict) and error.get('code'):
                        code = error['code']
                        break
                except ValueError:
                    pass
            raise HerdrError(message, code)
        try:
            return json.loads(result.stdout) if result.stdout.strip() else {}
        except ValueError:
            return result.stdout.strip()

    def run_text(self, args):
        """JSON으로 해석하지 않고 (종료 코드, stdout+stderr 합친 텍스트)를 돌려준다. 화면 읽기용."""
        try:
            result = proc.run([proc.which('herdr') or 'herdr'] + args, capture_output=True, check=False, **TEXT)
        except OSError as exc:
            return 127, str(exc)
        return result.returncode, (result.stdout or '') + (result.stderr or '')


def items(data, key):
    data = data.get('result', data) if isinstance(data, dict) else data
    return data if isinstance(data, list) else data.get(key, [])


def workspace():
    value = os.environ.get('HERDR_WORKSPACE_ID')
    if not value:
        raise RuntimeError('HERDR_WORKSPACE_ID is required')
    return value


def subs_panes(herdr, wid):
    tabs = items(herdr.run(['tab', 'list', '--workspace', wid]), 'tabs')
    tab = next((t for t in tabs if t.get('label') == 'subs'), None)
    if not tab:
        return None, []
    tid = tab.get('tab_id', tab.get('id'))
    panes = items(herdr.run(['pane', 'list', '--workspace', wid]), 'panes')
    return tab, [p for p in panes if p.get('tab_id') == tid]


def pane_id(pane):
    return pane.get('pane_id', pane.get('id'))


def split_direction(width, height):
    return 'right' if width / 2 >= height else 'down'


def generate_name(wid, pane, agent):
    name = (wid.lower() + '-' + pane.rsplit(':', 1)[-1].lower() + '-' + agent.lower())[:32]
    validate_name(name)
    return name


def validate_name(name):
    if not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', name):
        raise ValueError('invalid agent name: ' + name)


def rundir():
    """지시문·보고서 폴더(`~/.local/state/herdr-crew/<workspace>/`). 호환을 위해 경로 이름을 유지한다."""
    wid = workspace()
    if wid in ('.', '..') or '/' in wid or '\\' in wid:
        raise ValueError('invalid workspace id')
    path = Path(os.environ.get('XDG_STATE_HOME', str(Path.home() / '.local/state'))).expanduser() / 'herdr-crew' / wid
    path.mkdir(parents=True, exist_ok=True)
    return path


# ---- 슬롯 배정과 기동(`hflow crew slot|launch`와 제어 데몬이 함께 쓴다) --------------------------------------------

class NoSlot(RuntimeError):
    def __init__(self, panes):
        super().__init__('NO_SLOT')
        self.panes = panes


def _foreground_names(herdr, pane):
    info = herdr.run(['pane', 'process-info', '--pane', pane_id(pane)])
    info = info.get('result', info)
    info = info.get('process_info', info)
    return [process_name(p.get('name', '') if isinstance(p, dict) else p) for p in info.get('foreground_processes', [])]


def allocate_slot(herdr, cwd, env=None):
    """subs 탭에서 쓸 빈 패널 id를 돌려준다(탭이 없으면 만들고, 모자라면 최대 4개까지 쪼갠다). 없으면 NoSlot.

    `env`는 새 패널에 줄 환경 변수 목록(`KEY=VALUE`)이다. 기본은 서브 표지 하나다.
    """
    wid = workspace()
    env_args = []
    for item in (env if env is not None else ['HERDR_CREW_ROLE=sub']):
        env_args += ['--env', item]
    tab, panes = subs_panes(herdr, wid)
    if tab is None:
        data = herdr.run(['tab', 'create', '--workspace', wid, '--cwd', cwd, '--label', 'subs', '--no-focus'] + env_args)
        return data['result']['root_pane']['pane_id']
    for pane in panes:
        if 'agent' in pane:
            continue
        names = _foreground_names(herdr, pane)
        if names and all(n in SHELLS for n in names):
            return pane_id(pane)
    if len(panes) < 4 and panes:
        layout = herdr.run(['pane', 'layout', '--pane', pane_id(panes[0])])
        layout = layout.get('result', layout)
        rectangles = items(layout.get('layout', layout), 'panes')
        candidates = [p for p in rectangles if pane_id(p) in {pane_id(x) for x in panes}]
        chosen = max(candidates, key=lambda p: p['rect']['width'] * p['rect']['height'])
        rect = chosen['rect']
        data = herdr.run(['pane', 'split', pane_id(chosen), '--direction', split_direction(rect['width'], rect['height']),
                          '--cwd', cwd, '--no-focus'] + env_args)
        return data['result']['pane']['pane_id']
    raise NoSlot(panes)


def opencode_has_standalone(run=proc.run):
    """OpenCode 2는 `--standalone`이어야 서버가 패널의 환경 변수를 받는다. 1.x에는 없는 옵션이라 도움말로 확인한다."""
    try:
        done = run([proc.which('opencode') or 'opencode', '--help'], capture_output=True, timeout=30, check=False, **TEXT)
    except (OSError, subprocess.SubprocessError):
        return False
    return '--standalone' in (done.stdout or '') + (done.stderr or '')


def launch_agent(herdr, tiers, agent, model, pane, name=None, effort=None, timeout_ms=60000, extra_env=None,
                 extra_args=None, on_command=None, clock=None, sleep=None, cwd=None):
    """패널에서 에이전트를 띄우고 준비될 때까지 기다린다. (결과, 이름, 실행한 herdr 명령들)을 돌려준다.

    결과는 `READY` 또는 `BLOCKED`(승인·폴더 신뢰 창에서 멈춤). `extra_env`·`extra_args`는 claude 계열에만 적용된다.
    """
    import time as _time
    clock = clock or _time.monotonic
    sleep = sleep or _time.sleep
    if agent not in tiers['agents']:
        raise ValueError('unknown agent')
    config = tiers['agents'][agent]
    if agent == 'opencode' and model not in config.get('interactive_models', []):
        raise ValueError('model is not interactive')
    name = name or generate_name(workspace(), pane, agent)
    validate_name(name)
    if timeout_ms < 0:
        raise ValueError('invalid timeout')
    commands = []

    def execute(cmd):
        commands.append('herdr ' + shlex.join(cmd))
        if on_command:
            on_command(commands[-1])
        return herdr.run(cmd)

    if agent.startswith('claude-'):
        execute(['pane', 'run', pane, shell_command(pane_shell(herdr, pane), config, model, extra_env, extra_args, cwd)])
        deadline = clock() + timeout_ms / 1000
        while True:
            try:
                execute(['agent', 'get', pane])
                break
            except RuntimeError:
                if clock() >= deadline:
                    raise
                sleep(min(1, max(0, deadline - clock())))
        execute(['agent', 'rename', pane, name])
        waited = execute(['agent', 'wait', name, '--until', 'idle', '--until', 'blocked', '--timeout', '60000'])
        if isinstance(waited, dict) and waited.get('result', {}).get('agent', {}).get('agent_status') == 'blocked':
            return 'BLOCKED', name, commands
    else:
        cmd = ['agent', 'start', name, '--kind', config['kind'], '--pane', pane]
        if agent == 'opencode' and opencode_has_standalone():
            cmd += ['--', '--standalone']
        if agent == 'agy':
            cmd += ['--', '--model', model]
        if agent == 'codex':
            cmd += ['--', '-m', model, '-c', 'model_reasoning_effort=' + (effort or config.get('effort', 'high'))]
        try:
            execute(cmd)
        except HerdrError as exc:
            if exc.code != 'agent_not_ready':
                raise
            return 'BLOCKED', name, commands
    return 'READY', name, commands
