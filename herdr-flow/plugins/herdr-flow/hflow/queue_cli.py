"""`hflow queue ...`: LLM 세션이 큐에 쓰는 유일한 경로(설계서 4.5).

종료 코드: 0 성공 / 2 입력 오류·대상 없음 / 3 현재 상태에서 불가 / 4 이 주체는 불가(역할·HFLOW_TASK) / 5 저장소 오류.
데몬 전용 동작(리스, DONE 판정, 재시도 복귀, 취소 연쇄 등)은 여기에 없다(`queue_daemon.DaemonQueue`).
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys

from . import queue_ops
from .queue_ops import MAIN, Queue, QueueError, RoleError, sub_actor

MAIN_ONLY = ('add', 'lease', 'reclaim', 'accept', 'reject', 'requeue', 'cancel', 'permit', 'deny', 'snapshot', 'log', 'ack')
SUB_COMMANDS = ('finish', 'fail', 'handoff', 'human', 'propose')

DESCRIPTION = """작업 큐 쓰기 경로(SQLite WAL). HERDR_CREW_ROLE=sub이면 메인용 명령은 거부된다.

서브용: finish fail handoff human propose
메인용: add lease reclaim accept reject requeue cancel permit deny snapshot log ack (human은 FAILED_FATAL 작업에 한해 메인도 쓴다)
        lease는 데몬 없이 손으로 돌릴 때 리스를 잡는 용도다(`hflow worktree add` → 서브 → `hflow gate`가 이어진다)
공용:   init show path
"""


def _common():
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument('--json', action='store_true', help='결과를 JSON으로 출력')
    return parent


def build_parser():
    parser = argparse.ArgumentParser(prog='hflow queue', description=DESCRIPTION,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    subs = parser.add_subparsers(dest='cmd', metavar='<명령>')
    common = _common()

    def sub(name, help_text):
        return subs.add_parser(name, parents=[common], help=help_text)

    sub('init', '큐 폴더와 DB를 만든다(없을 때만)')
    sub('path', '큐 폴더 경로를 출력한다(컨테이너 마운트용)')
    p = sub('show', '작업 하나의 상태·파생 상태·최근 이벤트')
    p.add_argument('task_id')
    p.add_argument('--events', type=int, default=10)

    p = sub('add', '작업 등록(메인)')
    p.add_argument('--type', required=True, dest='type_', choices=queue_ops.TYPES)
    p.add_argument('--spec', required=True)
    p.add_argument('--scope', required=True, action='append', help='glob. 여러 번 쓰거나 JSON 배열')
    p.add_argument('--size', required=True, choices=queue_ops.SIZES)
    p.add_argument('--deps', action='append', default=[], help='선행 작업 id. 쉼표로 여러 개')
    p.add_argument('--acceptance')
    p.add_argument('--priority', type=int, default=100)
    p.add_argument('--parent')
    p.add_argument('--max-attempts', type=int, dest='max_attempts')

    p = sub('lease', '리스를 잡아 IN_PROGRESS로(메인, 데몬 없이 손으로 돌릴 때)')
    p.add_argument('task_id')
    p.add_argument('--worker', help='작업자 id(기본 hand-<작업 id>). 서브의 HFLOW_WORKER와 같아야 보고를 받는다')

    p = sub('reclaim', '보고 없이 멈춘 작업 되돌리기(메인, 데몬 없이 손으로 돌릴 때)')
    p.add_argument('task_id')
    p.add_argument('--force', action='store_true', help='리스가 남아 있어도 회수(서브가 끝난 것을 확인한 뒤)')

    p = sub('accept', '제안 승인(메인)')
    p.add_argument('proposal_id')
    p.add_argument('--edit-spec', dest='edit_spec')
    p.add_argument('--scope', action='append')
    p.add_argument('--size', choices=queue_ops.SIZES)
    p.add_argument('--deps', action='append')
    p.add_argument('--acceptance')
    p.add_argument('--no-acceptance', action='store_true', dest='no_acceptance', help='제안의 acceptance를 쓰지 않는다')
    p.add_argument('--priority', type=int)

    p = sub('reject', '제안 반려(메인)')
    p.add_argument('proposal_id')
    p.add_argument('--reason', required=True)

    p = sub('requeue', 'FAILED_FATAL·NEEDS_HUMAN -> PENDING(메인)')
    p.add_argument('task_id')
    p.add_argument('--spec')
    p.add_argument('--scope', action='append')
    p.add_argument('--deps', action='append')
    p.add_argument('--acceptance')
    p.add_argument('--size', choices=queue_ops.SIZES)
    p.add_argument('--decision', help='사람의 결정 요약·경로(NEEDS_HUMAN을 되살릴 때 필요)')

    p = sub('cancel', '작업 취소(메인). --cascade면 후속 PENDING도 함께 취소')
    p.add_argument('task_id')
    p.add_argument('--reason')
    p.add_argument('--cascade', action='store_true', help='후속 PENDING 작업도 취소(설계서 4.5)')

    p = sub('permit', '권한 요청 일회성 허용(메인)')
    p.add_argument('req_id')
    p.add_argument('--once', action='store_true')
    p.add_argument('--scope', action='append', help='경로 요청은 필수. 명령 요청은 빼면 요청 원문 그대로')

    p = sub('deny', '권한 요청 거부(메인)')
    p.add_argument('req_id')
    p.add_argument('--reason', required=True)
    p.add_argument('--human', action='store_true', help='판단할 수 없어 사람에게 넘긴다(작업이 NEEDS_HUMAN이 된다)')

    p = sub('snapshot', '메인 세션 입력용 큐 요약(메인)')
    p.add_argument('--decisions', type=int, default=0, help='판단 이력 최근 N줄을 함께 출력')
    p.add_argument('--all', action='store_true', help='모든 작업 목록 포함')

    p = sub('log', '판단 이력 1줄 기록(메인)')
    p.add_argument('text')
    p.add_argument('--task')

    p = sub('ack', '이벤트 처리를 데몬에 알림(메인)')
    p.add_argument('event_id', type=int)

    p = sub('finish', '종료 보고(서브). DONE 판정은 데몬이 한다')
    p.add_argument('task_id')
    p.add_argument('--summary', required=True)
    p.add_argument('--outputs', action='extend', nargs='+', default=[])
    p.add_argument('--log')

    p = sub('fail', '실패 보고(서브)')
    p.add_argument('task_id')
    p.add_argument('--code', required=True, choices=queue_ops.SUB_CODES)
    p.add_argument('--retryable', action='store_true')
    p.add_argument('--summary', required=True)
    p.add_argument('--log')

    p = sub('handoff', '인계 노트를 남기고 종료(서브)')
    p.add_argument('task_id')
    p.add_argument('--note', required=True)
    p.add_argument('--summary')

    p = sub('human', '결정 문서를 남기고 NEEDS_HUMAN으로(서브, 또는 FAILED_FATAL에서 메인)')
    p.add_argument('task_id')
    p.add_argument('--doc', required=True)
    p.add_argument('--summary', required=True)

    p = sub('propose', '후속 작업 제안(서브)')
    p.add_argument('--from', required=True, dest='from_task')
    p.add_argument('--spec', required=True)
    p.add_argument('--scope', required=True, action='append')
    p.add_argument('--reason', required=True)
    p.add_argument('--type', dest='type_', choices=queue_ops.TYPES, default='EDIT')
    p.add_argument('--size', choices=queue_ops.SIZES, default='M')
    p.add_argument('--deps', action='append', default=[])
    p.add_argument('--acceptance')
    p.add_argument('--priority', type=int, default=100)
    return parser


def current_role(env):
    # HFLOW_TASK가 있는 세션은 작업 서브다. 역할 변수가 빠져도 메인 명령을 쓰지 못한다.
    return 'sub' if env.get('HERDR_CREW_ROLE') == 'sub' or env.get('HFLOW_TASK') else 'main'


def scope_list(values):
    """`--scope`는 glob을 여러 번 쓰거나 JSON 배열 하나로 준다."""
    if values is None:
        return None
    out = []
    for value in values:
        text = value.strip()
        if text.startswith('['):
            try:
                out.extend(json.loads(text))
                continue
            except ValueError:
                pass
        out.append(value)
    return out


def _task_text(task, note=''):
    return ('%s %s%s' % (task['task_id'], task['status'], (' ' + note) if note else '')).strip()


def _short(text, width=60):
    text = ' '.join(str(text or '').split())
    return text if len(text) <= width else text[:width - 1] + '…'


def render_snapshot(snap):
    counts = ' / '.join('%s %d' % (k, v) for k, v in snap['counts'].items() if v) or '작업 없음'
    lines = ['상태: ' + counts]
    lines.append('READY: ' + (', '.join(snap['ready']) or '-'))
    if snap['blocked']:
        lines.append('BLOCKED: ' + ', '.join('%s(%s)' % (b['task_id'], '+'.join(queue_ops.REASON_LABEL[r] for r in b['reasons']))
                                             for b in snap['blocked']))
    for t in snap['in_progress']:
        lines.append('진행 중: %s 작업자=%s 보고=%s %s' % (t['task_id'], t['worker_id'], t['report_kind'] or '-', _short(t['summary'])))
    for t in snap['failed']:
        lines.append('실패: %s %s %s "%s"' % (t['task_id'], t['status'], t['error_code'] or '-', _short(t['summary'])))
    for t in snap['needs_human']:
        lines.append('사람 대기: %s %s "%s"' % (t['task_id'], t['decision_doc'], _short(t['summary'])))
    for p in snap['proposals_open']:
        lines.extend(render_proposal(p).splitlines())
    for r in snap['permission_open']:
        lines.append('권한 요청: %s %s %s %s' % (r['req_id'], r['task_id'], r['action'], json.dumps(r['target'], ensure_ascii=False)))
    if snap['decisions']:
        lines.append('판단 이력:')
        lines.extend('  ' + line for line in snap['decisions'])
    if 'tasks' in snap:
        lines.append('전체:')
        lines.extend('  %s %s p%s %s' % (t['task_id'], t['status'], t['priority'], _short(t['summary'])) for t in snap['tasks'])
    return '\n'.join(lines)


def render_proposal(item):
    """제안 전체. 승인하는 쪽이 범위·acceptance·명세를 보지 않고 넘어갈 수 없게 모두 보인다."""
    return '\n'.join([
        '제안 대기: %s(%s) %s %s · %s' % (item['proposal_id'], item['from_task'], item['type'], item['size_budget'], _short(item['reason'])),
        '  범위: %s' % json.dumps(item['target_scope'], ensure_ascii=False),
        '  acceptance: %s' % (json.dumps(item['acceptance'], ensure_ascii=False) if item['acceptance'] else '-'),
        '  의존: %s · 명세: %s' % (', '.join(item['depends_on']) or '-', item['spec_file'])])


def render_show(task):
    lines = [_task_text(task, '(%s)' % '+'.join(task['derived']['labels']) if task.get('derived', {}).get('labels') else
                        ('(READY)' if task.get('derived') else ''))]
    for key in ('type', 'size_budget', 'priority', 'spec_path', 'target_scope', 'depends_on', 'acceptance', 'summary',
                'error_code', 'outputs', 'decision_doc', 'human_decision', 'detail_log', 'handoff_note', 'worker_id',
                'lease_expires_at', 'attempt', 'max_attempts', 'handoff_count', 'next_attempt_at', 'report_kind', 'artifacts_dir', 'spec_file'):
        value = task.get(key)
        if value not in (None, [], ''):
            lines.append('  %s: %s' % (key, json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict)) else value))
    for event in task.get('events', []):
        lines.append('  [%s] %s %s %s' % (event['ts'], event['actor'], event['type'], json.dumps(event['payload'], ensure_ascii=False) if event['payload'] else ''))
    return '\n'.join(lines)


def _worktree_path(queue, task_id):
    from .worktree import Worktrees, WorktreeError
    try:
        return str(Worktrees(queue).path_for(task_id))
    except (WorktreeError, OSError):
        return '<hflow worktree add가 출력하는 path>'


def run(queue, args, role, env):
    """명령 하나를 실행하고 (데이터, 출력 문장)을 돌려준다."""
    cmd = args.cmd
    task_id = getattr(args, 'task_id', None) or getattr(args, 'from_task', None) or getattr(args, 'task', None)
    worker = env.get('HFLOW_WORKER') or None
    actor = sub_actor(task_id or env.get('HFLOW_TASK') or '?') if role == 'sub' else MAIN

    if cmd == 'init':
        return {'path': str(queue.flow)}, str(queue.flow)
    if cmd == 'path':
        return {'path': str(queue.flow)}, str(queue.flow)
    if cmd == 'show':
        if queue_ops.PROPOSAL_ID.match(args.task_id):
            item = queue.proposal(args.task_id)
            return item, render_proposal(item) + '\n  상태: %s' % item['status']
        if queue_ops.REQUEST_ID.match(args.task_id):
            item = queue.permission_request(args.task_id)
            return item, '\n'.join('%s: %s' % (k, item[k]) for k in ('req_id', 'task_id', 'action', 'status', 'reason', 'target'))
        task = queue.show(args.task_id, args.events)
        return task, render_show(task)
    if cmd == 'add':
        task = queue.add_task(type=args.type_, spec=args.spec, scope=scope_list(args.scope), size=args.size, deps=args.deps,
                              acceptance=args.acceptance, priority=args.priority, parent=args.parent,
                              max_attempts=args.max_attempts, actor=actor)
        return task, _task_text(task)
    if cmd == 'lease':
        worker = args.worker or 'hand-%s' % args.task_id
        task = queue.acquire_lease(args.task_id, worker)
        return task, _task_text(task, '작업자=%s 리스 만료=%s\n서브 환경: HERDR_CREW_ROLE=sub HFLOW_TASK=%s HFLOW_WORKER=%s '
                                      'HFLOW_DIR=%s HFLOW_ROOT=%s' % (
                                          worker, task['lease_expires_at'], task['task_id'], worker, queue.flow,
                                          _worktree_path(queue, task['task_id'])))
    if cmd == 'reclaim':
        task = queue.reclaim(args.task_id, force=args.force)
        note = ''
        if task['status'] == 'FAILED_RETRYABLE':
            note = '백오프 %s까지. 그 뒤 reclaim을 다시 부르면 PENDING이 된다' % (task['next_attempt_at'] or '-')
        return task, _task_text(task, note)
    if cmd == 'accept':
        task = queue.accept(args.proposal_id, edit_spec=args.edit_spec, scope=scope_list(args.scope), size=args.size,
                            deps=args.deps, acceptance=args.acceptance, priority=args.priority, actor=actor,
                            no_acceptance=args.no_acceptance)
        return task, '%s -> %s' % (args.proposal_id, _task_text(task))
    if cmd == 'reject':
        item = queue.reject(args.proposal_id, reason=args.reason, actor=actor)
        return item, '%s %s' % (item['proposal_id'], item['status'])
    if cmd == 'requeue':
        task = queue.requeue(args.task_id, spec=args.spec, scope=scope_list(args.scope), deps=args.deps,
                             acceptance=args.acceptance, size=args.size, decision=args.decision, actor=actor)
        return task, _task_text(task)
    if cmd == 'cancel':
        task = queue.cancel(args.task_id, reason=args.reason, cascade=args.cascade, actor=actor)
        notes = []
        if task['cascaded']:
            notes.append('후속 연쇄 취소 %d건: %s' % (len(task['cascaded']), ', '.join(task['cascaded'])))
        if task['skipped']:
            notes.append('취소하지 못한 후속: ' + ', '.join('%s(%s)' % (d['task_id'], d['status']) for d in task['skipped']))
        if task['dependents']:
            notes.append('후속 %d건이 PENDING으로 남아 BLOCKED(선행 실패)다. 함께 취소하려면 --cascade' % len(task['dependents']))
        return task, _task_text(task, '(%s)' % '; '.join(notes) if notes else '')
    if cmd == 'permit':
        grant = queue.permit(args.req_id, scope=scope_list(args.scope), once=args.once, actor=actor)
        return grant, '%s 허용(1회, %s까지) 범위=%s' % (grant['req_id'], grant['expires_at'], ', '.join(grant['scope']))
    if cmd == 'deny':
        item = queue.deny(args.req_id, reason=args.reason, actor=actor, human=args.human)
        return item, '%s %s' % (item['req_id'], item['status'])
    if cmd == 'snapshot':
        snap = queue.snapshot(decisions=args.decisions, full=args.all)
        return snap, render_snapshot(snap)
    if cmd == 'log':
        entry = queue.log_decision(args.text, task_id=args.task, actor=actor)
        return entry, '기록: ' + entry['text']
    if cmd == 'ack':
        entry = queue.ack(args.event_id, actor=actor)
        return entry, '이벤트 %d까지 처리했다고 기록' % entry['event_id']
    if cmd == 'finish':
        task = queue.finish(args.task_id, summary=args.summary, outputs=args.outputs, log=args.log, actor=actor, worker=worker)
        return task, _task_text(task, '종료 보고 기록(DONE 판정은 데몬이 한다)')
    if cmd == 'fail':
        task = queue.fail(args.task_id, code=args.code, retryable=args.retryable, summary=args.summary, log=args.log,
                          actor=actor, worker=worker)
        return task, _task_text(task, args.code)
    if cmd == 'handoff':
        task = queue.handoff(args.task_id, note=args.note, summary=args.summary, actor=actor, worker=worker)
        return task, _task_text(task, 'CONTEXT_HANDOFF')
    if cmd == 'human':
        task = queue.human(args.task_id, doc=args.doc, summary=args.summary, actor=actor, worker=worker)
        return task, _task_text(task, args.doc)
    if cmd == 'propose':
        item = queue.propose(args.from_task, spec=args.spec, scope=scope_list(args.scope), reason=args.reason,
                             type=args.type_, size=args.size, deps=args.deps, acceptance=args.acceptance,
                             priority=args.priority, actor=actor)
        return item, '%s OPEN (from %s)' % (item['proposal_id'], item['from_task'])
    raise QueueError('UNKNOWN_COMMAND', cmd)


def main(argv=None, env=None, cwd=None, out=None, err=None, clock=None):
    env = os.environ if env is None else env
    out = out or sys.stdout
    err = err or sys.stderr
    parser = build_parser()
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    if args.cmd is None:
        parser.print_help(out)
        return 0
    role = current_role(env)
    try:
        if role == 'sub' and args.cmd in MAIN_ONLY:
            raise RoleError('ROLE_FORBIDDEN', '서브 세션은 `%s`를 쓸 수 없다(메인용 명령)' % args.cmd)
        mine = env.get('HFLOW_TASK')
        target = getattr(args, 'task_id', None) or getattr(args, 'from_task', None) or getattr(args, 'task', None)
        if mine and target and target != mine:
            raise RoleError('TASK_MISMATCH', '이 세션의 작업은 %s다. 다른 작업(%s)은 건드릴 수 없다' % (mine, target))
        if args.cmd in ('lease', 'reclaim'):
            from .queue_daemon import DaemonQueue as opener  # 리스·회수는 데몬 동작이다. 메인이 손으로 쓸 때만 CLI에 연다
        else:
            opener = Queue
        queue = opener.open(cwd=cwd, env=env, clock=clock)
        try:
            data, text = run(queue, args, role, env)
        finally:
            queue.close()
    except QueueError as exc:
        print('ERROR [%s] %s' % (exc.code, exc.message), file=err)
        return exc.exit_code
    except sqlite3.Error as exc:
        print('ERROR [STORAGE] %s' % exc, file=err)
        return 5
    except OSError as exc:
        print('ERROR [STORAGE] %s' % exc, file=err)
        return 5
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2), file=out)
    else:
        print(text, file=out)
    return 0
