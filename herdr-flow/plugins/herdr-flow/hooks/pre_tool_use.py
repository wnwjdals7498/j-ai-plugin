#!/usr/bin/env python3
"""herdr-flow L1 보안 훅(PreToolUse). 사용: pre_tool_use.py <claude|codex|agy>

데몬 모드 서브(HFLOW_TASK가 있는 세션)와 데몬이 띄운 메인(HFLOW_ROLE=daemon-main, 쓰기 위치 제한)에만 적용한다.
그 밖의 세션은 아무것도 읽지 않고 즉시 통과한다.
적용 대상에서는 fail-closed다: 어떤 오류든 종료 코드 2(차단)로 끝난다. 판정은 hflow/guard.py에 있다.
"""
import os
import sys


def main(argv):
    if not (os.environ.get('HFLOW_TASK') or os.environ.get('HFLOW_ROLE') == 'daemon-main'):
        return 0  # 적용 대상이 아니다: 입력도 읽지 않고, hflow도 불러오지 않는다
    try:
        from pathlib import Path
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from hflow import guard
        raw = sys.stdin.buffer.read().decode('utf-8', 'replace')
        outcome = guard.run(argv[1] if len(argv) > 1 else '', raw, os.environ)
    except BaseException as exc:  # noqa: B902 - 불러오기 실패도 막는다
        sys.stderr.write('herdr-flow 보안 훅: 시작 오류(%s)로 도구 호출을 막았다\n' % type(exc).__name__)
        return 2
    if outcome.stdout:
        sys.stdout.buffer.write(outcome.stdout.encode('utf-8'))
        sys.stdout.flush()
    if outcome.stderr:
        sys.stderr.buffer.write(outcome.stderr.encode('utf-8'))
        sys.stderr.flush()
    return outcome.code


if __name__ == '__main__':
    sys.exit(main(sys.argv))
