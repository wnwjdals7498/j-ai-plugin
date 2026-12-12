"""herdr 백엔드: herdr 명령 실행, subs 탭 슬롯 배치, 서브 기동 명령 생성."""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

from . import models
from .util import TEXT, WINDOWS, process_name

SHELLS = {'bash', 'zsh', 'sh', 'fish', 'dash', 'pwsh', 'powershell', 'cmd', 'nu'}


def ps_quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def shell_command(shell, config, model):
    """서브 패널 셸 문법에 맞춘 claude 실행 줄. posix는 기존 형식을 그대로 유지한다."""
    env, argv = models.launch_spec(config)
    if shell == 'posix':
        if config.get('env'):
            prefix = ['env'] + [x for k, v in env.items() for x in (['-u', k] if v is None else [k + '=' + v])]
            return 'HERDR_CREW_ROLE=sub ' + shlex.join(prefix + argv) + ' --model ' + shlex.quote(model)
        return 'HERDR_CREW_ROLE=sub ' + config['command'] + ' --model ' + shlex.quote(model)
    if shell == 'cmd':
        parts = ['set "HERDR_CREW_ROLE=sub"'] + ['set "' + k + '=' + ('' if v is None else v) + '"' for k, v in env.items()]
        return ' && '.join(parts + [subprocess.list2cmdline(argv + ['--model', model])])
    parts = ["$env:HERDR_CREW_ROLE='sub'"]
    for key, val in env.items():
        parts.append(f'Remove-Item Env:{key} -ErrorAction SilentlyContinue' if val is None else f'$env:{key}={ps_quote(val)}')
    return '; '.join(parts + ['& ' + ' '.join(ps_quote(x) for x in argv + ['--model', model])])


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
            result = subprocess.run([shutil.which('herdr') or 'herdr'] + args, capture_output=True, check=False, **TEXT)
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
            result = subprocess.run([shutil.which('herdr') or 'herdr'] + args, capture_output=True, check=False, **TEXT)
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
