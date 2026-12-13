"""`hflow` 진입점. 하위 명령: crew, watch, queue, gate, worktree, install-hosts."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys

from . import __version__

DESCRIPTION = """herdr 안에서 메인 세션 1개와 서브 세션으로 일하는 도구.

  crew           모델 선택·herdr 서브 슬롯 관리 (status|models|refresh|pick|slot|launch|release|cooldown|rundir|agents)
  watch          서브 감시 (DONE|QUESTION|LIMIT|PROMPT|GONE 중 하나를 첫 줄에 출력)
  queue          작업 큐 쓰기 경로 (finish|fail|handoff|human|propose / add|accept|reject|requeue|cancel|permit|deny|snapshot|log / init|show|path)
  gate           종료 보고한 작업을 병합 관문(범위·검증·rebase·병합)에 보낸다 (메인 전용)
  worktree       작업별 외부 git worktree (add|list|remove|keep) (메인 전용)
  guard          L1 보안 훅의 호스트별 강제 가능 여부와 데몬 모드 서브 배정 전 점검 (hosts|check <호스트>)
  daemon         제어 데몬 (start|stop|status|run-once): 배정·리스·병합 관문·재시도·메인 호출
  start          요구 문서를 구역별 PLAN 작업으로 등록하고 데몬을 시작한다
  decide         사람의 결정이 필요한 작업(NEEDS_HUMAN)을 보고 결정을 입력한다
  status         데몬 모드 현황(작업·세션·사람 대기·보고서)
  install-hosts  agy·여러 Claude 계정·opencode에 스킬 링크와 세션 시작 안내를 등록하고 옛 herdr-crew 링크·훅을 해제한다
"""


def build_parser():
    parser = argparse.ArgumentParser(prog='hflow', description=DESCRIPTION, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--version', action='version', version='hflow ' + __version__)
    subs = parser.add_subparsers(dest='cmd', metavar='<명령>')
    crew = subs.add_parser('crew', add_help=False, help='모델 선택·herdr 서브 슬롯 관리 (`hflow crew --help`)')
    crew.add_argument('rest', nargs=argparse.REMAINDER)
    watch = subs.add_parser('watch', help='서브 감시')
    watch.add_argument('task_id')
    watch.add_argument('pane')
    watch.add_argument('agent_name', help='호환용 인자. 감시 결과에는 쓰지 않는다')
    queue = subs.add_parser('queue', add_help=False, help='작업 큐 (`hflow queue --help`)')
    queue.add_argument('rest', nargs=argparse.REMAINDER)
    gate = subs.add_parser('gate', add_help=False, help='병합 관문 (`hflow gate --help`)')
    gate.add_argument('rest', nargs=argparse.REMAINDER)
    worktree = subs.add_parser('worktree', add_help=False, help='작업별 worktree (`hflow worktree --help`)')
    worktree.add_argument('rest', nargs=argparse.REMAINDER)
    guard = subs.add_parser('guard', add_help=False, help='L1 보안 훅 점검 (`hflow guard --help`)')
    guard.add_argument('rest', nargs=argparse.REMAINDER)
    for name, text in (('daemon', '제어 데몬'), ('start', '요구 문서 등록'), ('decide', '사람 결정 조회·입력'), ('status', '데몬 모드 현황')):
        sub = subs.add_parser(name, add_help=False, help='%s (`hflow %s --help`)' % (text, name))
        sub.add_argument('rest', nargs=argparse.REMAINDER)
    hosts = subs.add_parser('install-hosts', add_help=False, help='agy·여러 Claude 계정·opencode용 설치 보조 (`hflow install-hosts --help`)')
    hosts.add_argument('rest', nargs=argparse.REMAINDER)
    return parser


def run_watch(args):
    from . import herdr_backend, watcher
    run_dir = os.environ.get('RUN') or str(herdr_backend.rundir())
    interval = watcher.float_env('WATCH_INTERVAL', 60)
    grace = watcher.float_env('HFLOW_WATCH_GRACE', 20)
    kind, text = watcher.watch(args.task_id, args.pane, run_dir, herdr_backend.Herdr(), interval, grace)
    print(kind, flush=True)
    if text:
        print(text, flush=True)
    return 0


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    argv = list(sys.argv[1:] if argv is None else argv)
    # 데몬이 띄운 메인은 `queue`만 쓴다. 권한 규칙과 별개로 여기서도 막는다(설치·관문·데몬 제어로 번지지 않게).
    if os.environ.get('HFLOW_ROLE') == 'daemon-main' and argv[:1] != ['queue']:
        print('ERROR: 데몬 메인은 `hflow queue ...`만 쓸 수 있다', file=sys.stderr)
        return 4
    # crew·queue·gate·worktree·install-hosts는 자기 인자 해석기(--help 포함)에 그대로 넘긴다.
    if argv[:1] == ['crew']:
        from . import crew_cli
        return crew_cli.main_cli(argv[1:])
    if argv[:1] == ['queue']:
        from . import queue_cli
        return queue_cli.main(argv[1:])
    if argv[:1] == ['gate']:
        from . import gate_cli
        return gate_cli.main_gate(argv[1:])
    if argv[:1] == ['worktree']:
        from . import gate_cli
        return gate_cli.main_worktree(argv[1:])
    if argv[:1] == ['guard']:
        from . import guard_hosts
        return guard_hosts.main(argv[1:])
    if argv[:1] in (['daemon'], ['start'], ['decide'], ['status']):
        from . import daemon_cli
        return getattr(daemon_cli, 'main_' + argv[0])(argv[1:])
    if argv[:1] == ['install-hosts']:
        from . import install_hosts
        return install_hosts.main(argv[1:])
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cmd is None:
        parser.print_help()
        return 0
    try:
        return run_watch(args)
    except ValueError as exc:
        print('ERROR: ' + str(exc), file=sys.stderr)
        return 2
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print('ERROR: ' + str(exc), file=sys.stderr)
        return 5
