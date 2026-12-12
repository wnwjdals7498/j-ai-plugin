"""`hflow gate`와 `hflow worktree`: 데몬 없이 메인이 손으로 병합 관문·worktree를 다루는 명령(메인 전용, 서브 거부).

손으로 쓰는 흐름: `queue add` → `queue lease` → `worktree add` → 서브 → 서브의 `queue finish` → `gate`.
종료 코드: 0 성공(gate는 DONE) / 2 입력 오류 / 3 지금 할 수 없는 일 / 4 서브는 불가 / 5 저장소·git 오류 /
6 gate가 작업을 실패로 기록함 / 7 gate가 보류함(상태 그대로, 고친 뒤 같은 명령을 다시 실행).
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys

from . import gitutil
from .merge_gate import MergeGate
from .queue_cli import current_role
from .queue_daemon import DaemonQueue
from .queue_ops import QueueError, RoleError
from .worktree import Worktrees

EXIT_FAILED = 6
EXIT_DEFERRED = 7


def build_gate_parser():
    parser = argparse.ArgumentParser(prog='hflow gate', description='종료 보고(finish)를 낸 작업을 병합 관문에 보낸다(메인 전용).')
    parser.add_argument('task_id')
    parser.add_argument('--json', action='store_true')
    return parser


def build_worktree_parser():
    parser = argparse.ArgumentParser(prog='hflow worktree', description='작업별 git worktree 관리(메인 전용).')
    subs = parser.add_subparsers(dest='cmd', metavar='<명령>')
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--json', action='store_true')
    p = subs.add_parser('add', parents=[common], help='IN_PROGRESS 작업의 worktree를 만든다(CONTEXT_HANDOFF면 재사용)')
    p.add_argument('task_id')
    subs.add_parser('list', parents=[common], help='worktree 목록')
    p = subs.add_parser('remove', parents=[common], help='worktree를 지운다(문서는 큐 폴더에 보존)')
    p.add_argument('task_id')
    p.add_argument('--force', action='store_true', help='미커밋 변경이 있어도, 병합 안 된 브랜치도 지운다')
    p = subs.add_parser('keep', parents=[common], help='조사용으로 보존한다(<작업>.kept-N으로 옮김)')
    p.add_argument('task_id')
    p.add_argument('--reason')
    return parser


def _guard(env, target=None):
    if current_role(env) == 'sub':
        raise RoleError('ROLE_FORBIDDEN', '서브 세션은 이 명령을 쓸 수 없다(메인용 명령)')
    mine = env.get('HFLOW_TASK')
    if mine and target and mine != target:
        raise RoleError('TASK_MISMATCH', '이 세션의 작업은 %s다. 다른 작업(%s)은 건드릴 수 없다' % (mine, target))


def _short(value, size=10):
    return (value or '')[:size]


def render_gate(result):
    head = '%s %s' % (result.task_id, result.outcome)
    if result.outcome == 'DONE':
        text = '%s 병합 완료 commit=%s 산출물=%s%s acceptance=%s' % (
            head, _short(result.commit), ','.join(result.outputs) or '-', '(실제 diff로 보정)' if result.outputs_corrected else '',
            result.acceptance)
        if result.unblocked:
            text += ' 실행 가능해짐=' + ','.join(result.unblocked)
        if result.cleanup == 'failed':
            text += ' [worktree 정리 실패: `hflow worktree remove %s --force`로 지운다]' % result.task_id
        return text
    if result.outcome == 'FAILED':
        return '%s %s(%s) %s → %s | 로그 %s' % (head, result.error_code, '재시도' if result.retryable else '치명',
                                                result.summary, result.status, result.log)
    return '%s %s 작업은 IN_PROGRESS 그대로다. %s | 원인을 고친 뒤 `hflow gate %s`를 다시 실행한다' % (
        head, result.reason, result.summary, result.task_id)


def run_gate(args, env, cwd, runner=None):
    _guard(env, args.task_id)
    queue = DaemonQueue.open(cwd=cwd, env=env)
    try:
        result = MergeGate(queue, cwd=cwd, runner=runner).run(args.task_id)
    finally:
        queue.close()
    code = {'DONE': 0, 'FAILED': EXIT_FAILED, 'DEFERRED': EXIT_DEFERRED}[result.outcome]
    return code, result.to_dict(), render_gate(result)


def render_worktree_add(info):
    lines = [info['path'],
             '브랜치 %s (기준 %s, 통합 브랜치 %s) 재사용=%s' % (info['branch'], _short(info['base'], 8), info['integration'],
                                                          '예' if info['reused'] else '아니오')]
    if info.get('replaced'):
        lines.append('이전 worktree는 %s' % ('조사용으로 보존했다(.kept-N)' if info['replaced'] == 'kept' else '지웠다(문서는 큐 폴더에 보존)'))
    lines.append('명세: %s' % (info['spec_file'] or '없음(원본 폴더에도 없다)'))
    lines.append('문서 폴더: %s (결정 문서·인계 노트·로그는 여기에 쓴다. git이 무시한다)' % info['local_dir'])
    lines.append('서브 환경: ' + ' '.join('%s=%s' % pair for pair in sorted(info['env'].items())) + ' HERDR_CREW_ROLE=sub')
    return '\n'.join(lines)


def run_worktree(args, env, cwd):
    _guard(env, getattr(args, 'task_id', None))
    queue = DaemonQueue.open(cwd=cwd, env=env)
    try:
        wts = Worktrees(queue, cwd=cwd)
        if args.cmd == 'add':
            info = wts.add(args.task_id)
            return info, render_worktree_add(info)
        if args.cmd == 'list':
            items = wts.list()
            lines = ['%s %s %s %s%s' % (i['task_id'], i['kind'], i['branch'] or '-', i['path'],
                                        '' if i['dirty'] is None else (' 미커밋' if i['dirty'] else '') + ' 앞섬=%s' % i['ahead'])
                     for i in items]
            return items, '\n'.join(lines) or 'worktree 없음'
        if args.cmd == 'remove':
            info = wts.remove(args.task_id, force=args.force)
            kept = info['artifacts']['files']
            text = '%s 지움(브랜치 %s)' % (info['path'], '삭제' if info['branch_deleted'] else '남김')
            if kept:
                text += ' | 보존한 문서 %d건: %s' % (len(kept), info['artifacts']['dir'])
            return info, text
        info = wts.keep(args.task_id, reason=args.reason)
        return info, '%s 로 보존(브랜치 %s)' % (info['path'], info['branch'])
    finally:
        queue.close()


def _main(kind, argv, env, cwd, out, err, runner=None):
    env = os.environ if env is None else env
    out = out or sys.stdout
    err = err or sys.stderr
    parser = build_gate_parser() if kind == 'gate' else build_worktree_parser()
    args = parser.parse_args(list(argv))
    if kind == 'worktree' and args.cmd is None:
        parser.print_help(out)
        return 0
    try:
        if kind == 'gate':
            code, data, text = run_gate(args, env, cwd, runner)
        else:
            code = 0
            data, text = run_worktree(args, env, cwd)
    except QueueError as exc:
        print('ERROR [%s] %s' % (exc.code, exc.message), file=err)
        return exc.exit_code
    except gitutil.GitError as exc:
        print('ERROR [GIT] %s' % exc, file=err)
        return 5
    except (sqlite3.Error, OSError) as exc:
        print('ERROR [STORAGE] %s' % exc, file=err)
        return 5
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str), file=out)
    else:
        print(text, file=out)
    return code


def main_gate(argv=None, env=None, cwd=None, out=None, err=None, runner=None):
    return _main('gate', sys.argv[2:] if argv is None else argv, env, cwd, out, err, runner)


def main_worktree(argv=None, env=None, cwd=None, out=None, err=None):
    return _main('worktree', sys.argv[2:] if argv is None else argv, env, cwd, out, err)
