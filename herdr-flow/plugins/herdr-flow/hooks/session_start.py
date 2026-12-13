#!/usr/bin/env python3
"""herdr-flow 세션 시작 훅. 사용: session_start.py <claude|codex|agy|opencode>

herdr 안(HERDR_ENV=1)일 때만 메인/서브 역할 한 줄을 문맥에 넣는다.
claude·opencode는 stdout 텍스트, codex는 hookSpecificOutput JSON, agy는 injectSteps JSON을 쓴다. 출력은 로캘과 상관없이 UTF-8이다.
Codex는 `{`·`[`로 시작하는 stdout을 JSON으로 읽어서, `[herdr-flow]`로 시작하는 안내를 텍스트로 내면 훅이 실패한다.
Linux·macOS·Windows 공용이다. 환경 변수 이름(HERDR_ENV, HERDR_CREW_ROLE)은 herdr-crew와 같다.
"""
import json
import os
import sys
from pathlib import Path

HOSTS = ('claude', 'codex', 'agy', 'opencode')
ROOT = Path(__file__).resolve().parent.parent


def daemon_message(env):
    """데몬이 띄운 세션(HERDR_ENV와 무관). 비상주 메인은 `HFLOW_ROLE=daemon-main`, 데몬 모드 서브는 `HFLOW_TASK`가 있다."""
    if env.get('HFLOW_ROLE') == 'daemon-main':
        return ('[herdr-flow] 이 세션은 제어 데몬이 이벤트 때문에 띄운 비상주 메인이다(HFLOW_ROLE=daemon-main). '
                '지시문의 입력(이벤트·스냅샷·판단 이력)이 맥락의 전부다. herdr-flow-main 스킬의 references/daemon.md를 따르고, '
                '위임하지 않고 `hflow queue`로 직접 판단을 반영한 뒤 끝낸다.')
    if env.get('HFLOW_TASK') and env.get('HERDR_CREW_ROLE') == 'sub':
        return ('[herdr-flow] 이 세션은 데몬 모드 서브 세션이다(작업 %s). 위임하지 않는다. herdr-flow-sub 스킬의 "큐 작업(데몬 모드)" 절과 '
                '받은 지시문을 따르고, 작업 하나만 한 뒤 `hflow queue`로 보고하고 끝낸다.' % env['HFLOW_TASK'])
    return ''


def message(host, env, root=ROOT):
    daemon = daemon_message(env)
    if daemon:
        return daemon
    if env.get('HERDR_ENV') != '1':
        return ''
    if env.get('HERDR_CREW_ROLE') == 'sub':
        return ('[herdr-flow] 이 세션은 herdr 서브 세션이다(HERDR_CREW_ROLE=sub). herdr-flow-main 스킬을 적용하지 않는다. '
                '받은 지시문을 직접 수행하고 다른 에이전트에게 위임하지 않는다. 규약은 herdr-flow-sub 스킬을 따른다.')
    return (f'[herdr-flow] 이 세션은 herdr 안의 메인 세션이다(HERDR_ENV=1). 호스트: {host}. '
            '어떤 작업이든 시작하기 전에 herdr-flow-main 스킬을 읽고 따른다. '
            '메인은 판단·서브 지시·사용자 소통만 한다. '
            f'hflow 폴더: {Path(root).as_posix()}')


def render(host, env, root=ROOT):
    if host not in HOSTS:
        return ''
    msg = message(host, env, root)
    if host == 'agy':
        return json.dumps({'injectSteps': [{'systemMessage': {'systemMessage': msg}}]} if msg else {}, ensure_ascii=False) + '\n'
    if host == 'codex' and msg:
        body = {'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': msg}}
        return json.dumps(body, ensure_ascii=False) + '\n'
    return msg + '\n' if msg else ''


def leave_probe_mark(env):
    """배정 전 점검(guard_hosts.load_probe): 이 플러그인의 훅이 그 계정에서 실제로 실행됐다는 표지를 남긴다."""
    path = env.get('HFLOW_HOOK_PROBE_FILE')
    if not path:
        return
    try:
        with open(path + '.tmp', 'w', encoding='utf-8') as handle:
            handle.write(str(ROOT))
        os.replace(path + '.tmp', path)
    except OSError:
        pass


def main(argv):
    leave_probe_mark(os.environ)
    out = render(argv[1] if len(argv) > 1 else '', os.environ)
    if out:
        sys.stdout.buffer.write(out.encode('utf-8'))
        sys.stdout.flush()
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
