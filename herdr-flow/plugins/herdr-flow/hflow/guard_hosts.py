"""호스트별로 L1 훅을 "강제"할 수 있는지와, 데몬 모드 서브로 배정하기 전의 점검(5단계 데몬이 부른다).

판단 기준(공식 문서, 2026-12 확인):
- Claude Code: PreToolUse 훅이 종료 코드 2를 내면 호출이 차단된다. 시간 초과·실행 실패·종료 코드 2 아닌 오류는 호출을
  막지 않는다(`onFailure: "block"`을 줄 때만 막는다). 그래서 훅이 시작조차 못 하는 경우를 배정 전 점검(`check`)으로 막는다.
- Codex: 훅 실패·시간 초과 때 호출이 막히는지 문서에 없고(클라우드 쪽 문서는 "오류·시간 초과·잘못된 응답이면 도구가 실행될 수
  있다"), 훅 신뢰 승인과 `--dangerously-bypass-hook-trust` 우회가 있으며, 문서가 훅을 "완전한 강제 경계가 아니다"라고 적는다.
  호스팅 도구(WebSearch 등)는 훅이 안 불린다. → 불확실.
- agy: 훅 입력·차단 형식을 공식 문서로 확인하지 못했다. → 불확실.
불확실한 호스트는 컨테이너(L0) 어댑터 없이는 데몬 모드 서브로 배정하지 않는다.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import guard

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
HOOK_SCRIPT = PLUGIN_ROOT / 'hooks' / 'pre_tool_use.py'
LOAD_TIMEOUT = 60
NO_ENDPOINT = 'http://127.0.0.1:9'  # 점검 세션이 모델을 부르지 않게 하는 닿지 않는 주소(버리는 포트)

# 호스트 -> 강제 가능 여부와 근거. 근거는 사람이 읽는 문장이다.
SUPPORT = {
    'claude': {
        'enforceable': True,
        'reasons': ['PreToolUse 훅이 종료 코드 2로 호출을 차단한다(공식 문서).',
                    '시간 초과·실행 실패는 호출을 막지 않으므로 배정 전 `check`가 필요하다.'],
    },
    'codex': {
        'enforceable': False,
        'reasons': ['훅 실패·시간 초과 때 도구 실행이 막히는지 공식 문서로 확인하지 못했다(클라우드 문서는 실행될 수 있다고 적음).',
                    '훅은 신뢰 승인이 필요하고 --dangerously-bypass-hook-trust로 우회된다.',
                    'WebSearch 같은 호스팅 도구와 일부 경로는 훅이 불리지 않는다. 문서도 "완전한 강제 경계가 아니다"라고 적는다.'],
    },
    'agy': {
        'enforceable': False,
        'reasons': ['PreToolUse에 해당하는 훅의 입력·차단 형식을 공식 문서로 확인하지 못했다.'],
    },
}


def enforceable(host):
    return bool(SUPPORT.get(host, {}).get('enforceable'))


def unassignable_hosts():
    """데몬 모드 서브로 배정할 수 없는 호스트와 이유. 5단계 데몬이 배정 전에 거른다."""
    return {host: list(info['reasons']) for host, info in SUPPORT.items() if not info['enforceable']}


def python_command(env=None):
    """호스트가 훅을 실행할 때 쓰는 Python 실행 명령(설정 경로 > python > py -3). 못 찾으면 None."""
    env = os.environ if env is None else env
    for configured in (env.get('HFLOW_PYTHON'), env.get('CLAUDE_PLUGIN_OPTION_PYTHON_PATH')):
        if configured:
            return [configured]
    if shutil.which('python'):
        return ['python']
    if shutil.which('py'):
        return ['py', '-3']
    return None


def probe(host='claude', python=None, env=None, timeout=20):
    """훅 스크립트를 호스트와 같은 방식으로 실제 실행해 보고, 차단(종료 코드 2 + 표지)이 나오는지 확인한다. 문제 목록."""
    env = dict(os.environ if env is None else env)
    python = python or python_command(env)
    if not python:
        return ['Python 실행 파일(python, py -3, 설정 경로)을 찾지 못했다: 훅이 시작되지 못하면 호스트는 호출을 막지 않는다']
    if not HOOK_SCRIPT.is_file():
        return ['훅 스크립트가 없다: %s' % HOOK_SCRIPT.name]
    env.update(HFLOW_TASK='T-0', HFLOW_GUARD_PROBE='1')
    payload = json.dumps({'tool_name': guard.PROBE_TOOL, 'tool_input': {}}, ensure_ascii=False)
    try:
        done = subprocess.run(list(python) + [str(HOOK_SCRIPT), host], input=payload.encode('utf-8'), env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return ['훅을 실행하지 못했다(%s): 호스트는 이 경우 호출을 막지 않는다' % type(exc).__name__]
    err = done.stderr.decode('utf-8', 'replace')
    if done.returncode != 2 or guard.PROBE_MARK not in err:
        return ['훅이 차단 신호(종료 코드 2)를 내지 않았다(종료 코드 %s): %s' % (done.returncode, err.strip()[:200])]
    return []


def _marked(marker):
    try:
        return os.path.samefile(marker.read_text(encoding='utf-8'), str(PLUGIN_ROOT))
    except (OSError, ValueError):
        return False


def _load_cause(output):
    """점검 세션의 출력에서 알려진 원인을 찾는다(출력 원문은 사유에 옮기지 않는다)."""
    output.seek(0)
    text = output.read(200000).decode('utf-8', 'replace')
    if "Git Bash wasn't found" in text or 'no_bash_shell' in text:
        return ' — 원인: Git Bash를 찾지 못해 훅이 PowerShell에서 돌았다. Git Bash가 보이는 셸에서 데몬을 띄우거나 CLAUDE_CODE_GIT_BASH_PATH를 지정한다'
    return ''


def load_probe(argv, env, cwd, timeout=LOAD_TIMEOUT):
    """대상 계정의 claude를 배정할 때와 같은 인자로 띄워, 이 플러그인의 훅이 실제로 실행되는지 본다. 문제 목록.

    SessionStart 훅이 표지를 남기는 즉시 세션을 끝낸다(PreToolUse는 같은 파일·같은 방식이라 함께 로드된다). 플러그인이 빠졌거나,
    훅이 꺼졌거나(관리 설정 포함), 셸·Python이 훅을 시작하지 못하면 표지가 없다.
    """
    from .merge_gate import _kill_tree
    failed = '대상 계정에서 플러그인 훅이 로드되는 것을 확인하지 못했다(%s). L1 없이는 배정하지 않는다'
    tmp = tempfile.mkdtemp(prefix='hflow-load-')
    output = None
    try:
        marker = Path(tmp) / 'loaded'
        output = open(os.path.join(tmp, 'output'), 'w+b')
        env = dict(env, HFLOW_HOOK_PROBE_FILE=str(marker), ANTHROPIC_BASE_URL=NO_ENDPOINT,
                   CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1')
        kwargs = {'creationflags': getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)} if os.name == 'nt' else \
            {'start_new_session': True}
        try:
            proc = subprocess.Popen(list(argv), stdin=subprocess.PIPE, stdout=output, stderr=subprocess.STDOUT,
                                    cwd=cwd, env=env, **kwargs)
        except OSError as exc:
            return [failed % ('claude를 실행하지 못함: %s' % type(exc).__name__)]
        try:
            proc.stdin.write(b'ok')
            proc.stdin.close()
        except OSError:
            pass
        deadline = time.monotonic() + timeout
        while not _marked(marker) and proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.1)
        code = proc.poll()
        if code is None:
            _kill_tree(proc)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        if _marked(marker):
            return []
        why = '%d초 안에 표지 없음' % timeout if code is None else '종료 코드 %s' % code
        return [failed % why + _load_cause(output)]
    finally:
        if output:
            output.close()
        shutil.rmtree(tmp, ignore_errors=True)


def _plugin_problems():
    try:
        entries = json.loads((PLUGIN_ROOT / 'hooks' / 'hooks.json').read_text(encoding='utf-8'))['hooks']['PreToolUse']
        if any(e.get('matcher') == '*' and any('pre_tool_use.py' in h.get('command', '') for h in e['hooks']) for e in entries):
            return []
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return ['플러그인 hooks.json에 모든 도구(*)를 거는 PreToolUse 훅이 없다']


def _settings_problems(paths):
    problems = []
    for path in paths:
        try:
            data = json.loads(Path(path).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        for key in ('disableAllHooks', 'allowManagedHooksOnly'):
            if isinstance(data, dict) and data.get(key) is True:
                problems.append('%s에 %s=true가 있어 플러그인 훅이 꺼진다' % (Path(path).name, key))
    return problems


def check(host, python=None, env=None, settings_files=(), account=None):
    """데몬 모드 서브를 이 호스트에 배정해도 되는지 점검한다. 문제 목록이 비면 배정 가능.

    `account`는 (argv, env, cwd): 배정할 계정의 claude 실행 인자. 주면 그 계정에서 훅이 실제로 로드되는지까지 본다.
    """
    if host not in SUPPORT:
        return ['알 수 없는 호스트: %s' % host]
    if not enforceable(host):
        return list(SUPPORT[host]['reasons'])
    problems = probe(host, python, env) + _plugin_problems() + _settings_problems(settings_files)
    if account and not problems:
        problems = load_probe(*account)
    return problems


def main(argv, out=None):
    """`hflow guard hosts` / `hflow guard check <호스트>`: 사람이 손으로 점검할 때 쓴다(데몬은 함수를 직접 부른다)."""
    import argparse
    out = out or sys.stdout
    parser = argparse.ArgumentParser(prog='hflow guard', description='L1 보안 훅의 호스트별 강제 가능 여부와 배정 전 점검')
    subs = parser.add_subparsers(dest='cmd', metavar='<명령>')
    subs.add_parser('hosts', help='호스트별 강제 가능 여부')
    check_parser = subs.add_parser('check', help='데몬 모드 서브를 배정해도 되는지 점검(문제가 있으면 종료 코드 1)')
    check_parser.add_argument('host')
    check_parser.add_argument('--settings', action='append', default=[], help='disableAllHooks를 검사할 settings 파일')
    args = parser.parse_args(argv)
    if args.cmd == 'hosts':
        for host, info in SUPPORT.items():
            print('%s\t%s' % (host, '강제 가능' if info['enforceable'] else '배정 불가'), file=out)
            for reason in info['reasons']:
                print('  - ' + reason, file=out)
        return 0
    if args.cmd == 'check':
        problems = check(args.host, settings_files=args.settings)
        for problem in problems:
            print('문제: ' + problem, file=out)
        if not problems:
            print('%s: 배정 가능(훅이 시작되고 차단 신호를 낸다)' % args.host, file=out)
        return 1 if problems else 0
    parser.print_help(out)
    return 0
