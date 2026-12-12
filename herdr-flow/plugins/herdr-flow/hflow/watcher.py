"""서브 감시: 서브 패널 화면과 보고서 파일을 주기적으로 보고 멈춤 종류를 한 단어로 돌려준다.

herdr-crew `scripts/watch_sub.sh`를 Python으로 옮겼다(Windows PowerShell·Git Bash·POSIX 공용).
출력 첫 줄: DONE | QUESTION | LIMIT | PROMPT | GONE. LIMIT·PROMPT는 화면 꼬리 20줄을 이어서 출력한다.
권한 창 자동 승인(`--auto-approve`)과 프로젝트 전용 정규식은 옮기지 않았다.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import time

LIMIT_RE = re.compile(r'usage limit|rate.?limit|limit reached|hit your limit|5-hour limit|weekly limit|quota exceeded|'
                      r'quota reached|RESOURCE_EXHAUSTED|out of credits|resets at|try again (later|in)', re.I)
PROMPT_RE = re.compile(r'Run this command\?|Requesting permission|Do you want to (proceed|allow|make)|Allow this|'
                       r'trust this folder|Accessing workspace')


def marker_re(kind, task):
    """줄 전체가 `<글머리 기호> CREW-<kind> <task>`뿐인 줄만 맞는다(지시문 속 문장은 제외)."""
    return re.compile(r'(?:[^\w\n]|_)*CREW-' + kind + ' ' + re.escape(task) + r'\s*')


def has_marker(screen, regex):
    return any(regex.fullmatch(line) for line in screen.splitlines())


def tail(screen, lines=20):
    return '\n'.join(screen.rstrip('\n').splitlines()[-lines:])


def pane_gone(herdr, pane):
    """pane read가 실패한 뒤 pane list에도 그 패널이 없으면 사라진 것으로 본다."""
    code, listing = herdr.run_text(['pane', 'list'])
    return code != 0 or '"' + pane + '"' not in listing


def watch(task, pane, run_dir, herdr, interval=60.0, grace=20.0, sleep=time.sleep):
    """이벤트가 날 때까지 돈다. (종류, 꼬리 텍스트)를 돌려준다."""
    done_re, question_re = marker_re('DONE', task), marker_re('QUESTION', task)
    report, question = Path(run_dir) / (task + '.report.md'), Path(run_dir) / (task + '.question.md')
    prompts = 0
    while True:
        if report.is_file():
            sleep(grace)
            return 'DONE', ''
        if question.is_file():
            return 'QUESTION', ''
        code, screen = herdr.run_text(['pane', 'read', pane, '--source', 'recent-unwrapped', '--lines', '40'])
        if code != 0 and pane_gone(herdr, pane):
            return 'GONE', ''
        if LIMIT_RE.search(screen):
            return 'LIMIT', tail(screen)
        if has_marker(screen, question_re):
            return 'QUESTION', ''
        if has_marker(screen, done_re) and not report.is_file():
            return 'DONE', ''
        if PROMPT_RE.search(screen):
            prompts += 1
            if prompts >= 2:
                return 'PROMPT', tail(screen)
        else:
            prompts = 0
        sleep(interval)


def float_env(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return float(default)
