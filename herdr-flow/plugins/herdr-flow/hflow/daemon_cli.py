"""데몬 모드 사용자 진입점: `hflow daemon start|stop|status|run-once`, `hflow start <문서>`, `hflow decide`, `hflow status`.

사용자(또는 사용자가 연 대화형 세션)가 쓰는 명령이다. 서브 세션(`HERDR_CREW_ROLE=sub`·`HFLOW_TASK`)은 쓸 수 없다.
종료 코드: 0 정상, 2 입력 오류·대상 없음, 3 현재 상태에서 불가(이미 돌고 있음 등), 4 이 세션은 쓸 수 없음, 5 저장소·실행 오류.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from . import container, daemon as daemon_mod, db, plan_docs, proc
from .queue_daemon import DaemonQueue
from .queue_ops import QueueError, RoleError, TransitionError, ValidationError
from .util import process_start

LOG_FILE = 'daemon.log'


def _forbid_sub(env):
    if env.get('HERDR_CREW_ROLE') == 'sub' or env.get('HFLOW_TASK'):
        raise RoleError('ROLE_FORBIDDEN', '서브 세션은 데몬 모드 명령을 쓸 수 없다')


def _say(out, text=''):
    print(text, file=out, flush=True)   # 파이프로 받아도 바로 보이게


# ---- hflow daemon ------------------------------------------------------------------------

def build_daemon_parser():
    parser = argparse.ArgumentParser(prog='hflow daemon', description='제어 데몬(저장소당 하나): 배정·리스·병합 관문·재시도·메인 호출')
    subs = parser.add_subparsers(dest='cmd', metavar='<명령>')
    start = subs.add_parser('start', help='데몬을 시작한다(기본은 백그라운드)')
    start.add_argument('--foreground', action='store_true', help='이 터미널에서 돌린다(Ctrl+C로 끝낸다)')
    start.add_argument('--max-ticks', type=int, default=None, help='시험·진단용: 이 횟수만 돌고 끝낸다')
    stop = subs.add_parser('stop', help='데몬을 멈춘다(살아 있는 세션은 끝내고 작업은 다음 시작 때 회수한다)')
    stop.add_argument('--wait', type=float, default=30.0, help='멈출 때까지 기다리는 초(넘으면 강제 종료)')
    status = subs.add_parser('status', help='데몬과 큐의 현황')
    status.add_argument('--json', action='store_true')
    once = subs.add_parser('run-once', help='지금 할 수 있는 일이 없어질 때까지 이 터미널에서 한 번 돌린다(진단·수동 실행)')
    once.add_argument('--max-ticks', type=int, default=10000, help='최대 바퀴 수(1이면 한 바퀴만)')
    return parser


def _logger(out):
    def log(text):
        print('%s %s' % (time.strftime('%H:%M:%S'), text), file=out, flush=True)
    return log


def _spawn_background(env, cwd, flow):
    """분리된 자식 프로세스로 `hflow daemon start --foreground`를 띄운다."""
    from .guard_hosts import python_command
    python = python_command(env) or [sys.executable]
    script = str(Path(__file__).resolve().parent.parent / 'scripts' / 'hflow.py')
    db.ensure_dir(flow)
    log = open(str(Path(flow) / LOG_FILE), 'ab')
    try:
        # DETACHED_PROCESS를 쓰지 않는다: 콘솔이 없는 데몬의 콘솔 자식(git·claude 등)마다 보이는 창이 생긴다(proc.py 설명)
        child = proc.spawn_detached(list(python) + [script, 'daemon', 'start', '--foreground'], cwd=str(cwd), env=env,
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    finally:
        log.close()
    return child.pid


def run_daemon(args, env, cwd, out, err):
    flow = db.flow_dir(cwd, env)
    if args.cmd == 'start':
        if daemon_mod.is_running(flow):
            _say(out, '데몬이 이미 돌고 있다(%s). `hflow daemon status`로 본다.' % flow)
            return 0
        if not args.foreground:
            pid = _spawn_background(env, cwd or Path.cwd(), flow)
            for _ in range(100):
                if daemon_mod.is_running(flow):
                    _say(out, '데몬을 시작했다(pid %d). 기록: %s' % (pid, Path(flow) / LOG_FILE))
                    return 0
                time.sleep(0.1)
            raise QueueError('DAEMON_START_FAILED', '데몬이 시작되지 않았다. %s를 본다' % (Path(flow) / LOG_FILE))
        return _foreground(env, cwd, flow, args.max_ticks, out)
    if args.cmd == 'stop':
        if not daemon_mod.is_running(flow):
            _say(out, '데몬이 돌고 있지 않다.')
            return 0
        (Path(flow) / daemon_mod.STOP_FILE).write_text('stop\n', encoding='utf-8')
        deadline = time.monotonic() + args.wait
        while time.monotonic() < deadline:
            if not daemon_mod.is_running(flow):
                _say(out, '데몬을 멈췄다.')
                return 0
            time.sleep(0.2)
        state = _read_state(flow)
        pid = state.get('pid')
        # PID 재사용으로 남의 프로세스를 죽이지 않는다
        if pid and state.get('pid_token') and process_start(pid) == state['pid_token']:
            _kill_pid(pid)
            time.sleep(0.5)
        _say(out, '데몬이 제때 멈추지 않아 강제로 끝냈다(pid %s).' % pid if not daemon_mod.is_running(flow) else '데몬을 끝내지 못했다(pid %s).' % pid)
        return 0 if not daemon_mod.is_running(flow) else 5
    if args.cmd == 'status':
        return _print_status(args.json, env, cwd, out)
    if args.cmd == 'run-once':
        return _run_once(env, cwd, flow, args.max_ticks, out, err)
    build_daemon_parser().print_help(out)
    return 0


def _foreground(env, cwd, flow, max_ticks, out):
    import signal
    from contextlib import suppress
    with daemon_mod.daemon_lock(flow):
        d = daemon_mod.Daemon(cwd, env, threaded_gates=True, log=_logger(out))
        with suppress(OSError):
            os.remove(str(Path(flow) / daemon_mod.STOP_FILE))
        if hasattr(signal, 'SIGTERM'):
            def terminate(*_args):
                raise KeyboardInterrupt()
            try:
                signal.signal(signal.SIGTERM, terminate)
            except ValueError:
                pass   # 메인 스레드가 아니다(시험·임베드). 중단은 STOP_FILE로 한다
        _say(out, '데몬 시작: 백엔드=%s 저장소=%s' % (d.backend.name, d.q.root))
        try:
            d.run(max_ticks=max_ticks)
        except KeyboardInterrupt:
            _say(out, '중단 신호를 받았다.')
        finally:
            d.shutdown()
            d.q.close()
            with suppress(OSError):
                os.remove(str(Path(flow) / daemon_mod.STOP_FILE))
        _say(out, '데몬을 끝냈다.')
    return 0


def _run_once(env, cwd, flow, max_ticks, out, err):
    try:
        lock = daemon_mod.daemon_lock(flow)
        lock.__enter__()
    except daemon_mod.DaemonRunning as exc:
        raise TransitionError('DAEMON_RUNNING', str(exc))
    d = None
    try:
        d = daemon_mod.Daemon(cwd, env, log=_logger(out))
        d.recover()
        ticks = 0
        while ticks < max_ticks:
            d.tick()
            ticks += 1
            if d.idle() and ticks > 1:
                break
            time.sleep(d.p['DAEMON_TICK'])
        _say(out, '%d바퀴 돌았다. 남은 세션 %d개.' % (ticks, len(d.runs)))
        counts = d.q.snapshot()['counts']
        _say(out, '작업: ' + ' '.join('%s=%d' % (k, v) for k, v in counts.items() if v))
    finally:
        if d:
            d.shutdown()
            d.q.close()
        lock.__exit__(None, None, None)
    return 0


def _kill_pid(pid):
    proc.kill_tree(pid, group=False)


def _read_state(flow):
    try:
        return json.loads((Path(flow) / daemon_mod.STATE_FILE).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


# ---- 현황 --------------------------------------------------------------------------------

def _session_item(row, run):
    """세션 한 줄. 컨텍스트는 데몬이 마지막으로 잰 값(`ctx_pct`)이거나, 잴 수 없는 이유(`ctx_note`)다."""
    return {'session_id': row['session_id'], 'role': row['role'], 'task_id': row['task_id'], 'started_at': row['started_at'],
            'ctx_pct': run.get('ctx_pct') if run.get('ctx_pct') is not None else row.get('peak_ctx_pct'),
            'ctx_note': run.get('ctx_note')}


def _sandbox_info(queue, flow, state, sandbox=None):
    """격리 상태: 데몬이 돌고 있으면 데몬이 적은 값, 아니면 지금 설정으로 런타임을 직접 확인한 값(꺼져 있으면 off)."""
    if state.get('sandbox') and daemon_mod.is_running(flow):
        return state['sandbox']
    if sandbox is None and queue.params.get('CONTAINER'):
        sandbox = container.Sandbox(queue.params)
    if sandbox is None:
        return {'state': 'off'}
    sandbox.refresh(force=True)
    return dict(sandbox.describe(), checked_now=True)


def collect_status(queue, flow, sandbox=None):
    """데몬 상태 파일 + 큐 스냅샷을 합친 현황."""
    state = _read_state(flow)
    snap = queue.snapshot()
    sessions = queue.sessions(open_only=True)
    needs_human = []
    for item in snap['needs_human']:
        task = queue.task(item['task_id'])
        from .prompts import preserved
        needs_human.append({'task_id': item['task_id'], 'summary': item['summary'], 'decision_doc': preserved(queue, item['task_id'], task['decision_doc']) or task['decision_doc'],
                            'has_decision': bool(task['human_decision'])})
    return {
        'daemon': {'running': daemon_mod.is_running(flow), 'pid': state.get('pid'), 'started_at': state.get('started_at'),
                   'updated_at': state.get('updated_at')},
        'counts': snap['counts'], 'ready': snap['ready'], 'blocked': snap['blocked_reasons'],
        'in_progress': snap['in_progress'], 'failed': snap['failed'], 'needs_human': needs_human,
        'proposals_open': snap['proposals_open'],
        'proposals_unhandled': daemon_mod.unhandled_ids([p['proposal_id'] for p in snap['proposals_open']], state.get('proposal_offers', {}),
                                                        queue.params['MAIN_MAX_RETRY']),
        'parked': state.get('parked', {}), 'permission_open': snap['permission_open'],
        'sandbox': _sandbox_info(queue, flow, state, sandbox),
        'waiting': state.get('waiting', {}), 'waiting_detail': state.get('waiting_detail', {}), 'holds': state.get('holds', {}), 'gate_defer': state.get('gate_defer', {}), 'stuck': state.get('stuck', []),
        'sessions': [_session_item(s, state.get('runs', {}).get(s['session_id'], {})) for s in sessions],
        'reports': state.get('reports', [])[-3:], 'errors': state.get('errors', [])[-3:],
    }


def render_sandbox(box):
    state = box.get('state', 'off')
    if state == 'container':
        return '격리: 컨테이너(%s, 이미지 %s, 네트워크 %s) — acceptance를 가둬 실행한다' % (box.get('runtime'), box.get('image'), box.get('network'))
    if state == 'refused':
        return '격리: 컨테이너를 쓸 수 없어 병합 관문의 acceptance를 보류한다(CONTAINER_STRICT=yes) — %s' % box.get('reason')
    if state == 'fallback':
        return '격리: 컨테이너를 쓸 수 없어 acceptance를 호스트에서 비격리로 실행 중(CONTAINER_STRICT=no) — %s' % box.get('reason')
    return '격리: 꺼짐 — acceptance는 호스트에서 실행된다(선택 기능 CONTAINER, 기본 꺼짐)'


def render_status(info):
    lines = []
    daemon = info['daemon']
    lines.append('데몬: ' + ('실행 중(pid %s)' % daemon['pid'] if daemon['running'] else '멈춰 있음 (`hflow daemon start`)'))
    lines.append('작업: ' + (' '.join('%s=%d' % (k, v) for k, v in info['counts'].items() if v) or '없음'))
    lines.append(render_sandbox(info.get('sandbox') or {}))
    if info['ready']:
        lines.append('실행 가능: ' + ', '.join(info['ready']))
    if info['blocked']:
        lines.append('막힘: ' + ' '.join('%s=%d' % kv for kv in info['blocked'].items()))
    for item in info['in_progress']:
        lines.append('진행 중: %s %s%s' % (item['task_id'], item['summary'] or '', ' (종료 보고 %s, 관문 대기)' % item['report_kind'] if item['report_kind'] else ''))
    for item in info['failed']:
        lines.append('실패: %s %s %s (시도 %s)' % (item['task_id'], item['status'], item['error_code'] or '', item['attempt']))
    for item in info['needs_human']:
        lines.append('사람 결정 대기: %s %s%s → `hflow decide %s`' % (item['task_id'], item['summary'] or '', ' (결정 입력됨, 메인이 반영 중)' if item['has_decision'] else '', item['task_id']))
    for tid, reason in info['waiting'].items():
        detail = (info.get('waiting_detail') or {}).get(tid)
        lines.append('배정 대기: %s (%s)%s' % (tid, reason, ' — %s' % detail if detail and reason in ('NO_CANDIDATE', 'ALL_DISABLED', 'AGENT_SETTINGS') else ''))
    for key, hold in (info.get('holds') or {}).items():
        lines.append('기다리는 중: %s %s — %s → 할 일: %s' % (key, hold['reason'], hold.get('detail', ''), hold.get('action') or '-'))
    for key, item in (info.get('parked') or {}).items():
        lines.append('사람이 눌러야 함: %s (%s) → %s' % (key, item.get('reason'), item.get('action') or '-'))
    for tid in info['stuck']:
        lines.append('병합 관문 보류: %s (사용자 조치 필요) · 보류 %d회' % (tid, info['gate_defer'].get(tid, 0)))
    if info['proposals_open']:
        lines.append('열린 제안: %d건' % len(info['proposals_open']))
    for pid in info.get('proposals_unhandled') or []:
        lines.append('처리되지 않은 제안: %s — 메인이 정해진 횟수만큼 다뤘으나 결정하지 않았다 → 사람이 `hflow queue accept %s` 또는 `reject %s --reason ...`' % (pid, pid, pid))
    for item in info['permission_open']:
        lines.append('권한 요청 대기: %s %s %s' % (item['req_id'], item['action'], item['target']))
    for sess in info['sessions']:
        if sess.get('ctx_note'):
            ctx = ' · 컨텍스트 측정 불가(%s)' % sess['ctx_note']
        elif sess.get('ctx_pct') is not None:
            ctx = ' · 컨텍스트 %s%%' % sess['ctx_pct']
        else:
            ctx = ' · 컨텍스트 측정 대기'
        lines.append('세션: %s %s %s%s' % (sess['session_id'], sess['role'], sess['task_id'] or '', ctx))
    for path in info['reports']:
        lines.append('최근 보고서: %s' % path)
    for item in info['errors']:
        lines.append('데몬 오류: %s %s' % (item['ts'], item['text']))
    return '\n'.join(lines)


def _print_status(as_json, env, cwd, out):
    queue = DaemonQueue.open(cwd=cwd, env=env)
    try:
        info = collect_status(queue, queue.flow)
    finally:
        queue.close()
    print(json.dumps(info, ensure_ascii=False, indent=2) if as_json else render_status(info), file=out)
    return 0


# ---- hflow start / decide / status ------------------------------------------------------------

def build_start_parser():
    parser = argparse.ArgumentParser(prog='hflow start', description='요구 문서를 구역별 PLAN 작업으로 등록하고 데몬을 시작한다')
    parser.add_argument('doc', help='요구 문서(UTF-8 마크다운)')
    parser.add_argument('--section-chars', type=int, default=None, help='구역 하나의 최대 글자 수(기본 PLAN_SECTION_CHARS)')
    parser.add_argument('--priority', type=int, default=100)
    parser.add_argument('--no-daemon', action='store_true', help='등록만 하고 데몬은 시작하지 않는다')
    parser.add_argument('--json', action='store_true')
    return parser


def run_start(args, env, cwd, out, clock=None):
    queue = DaemonQueue.open(cwd=cwd, env=env, clock=clock)
    try:
        result = plan_docs.register(queue, args.doc, args.section_chars, args.priority)
        flow = queue.flow
    finally:
        queue.close()
    started = False
    if not args.no_daemon and not daemon_mod.is_running(flow):
        _spawn_background(env, cwd or Path.cwd(), flow)
        started = True
    if args.json:
        print(json.dumps(dict(result, daemon_started=started), ensure_ascii=False, indent=2), file=out)
    else:
        _say(out, '%s를 %d개 구역으로 나눠 PLAN 작업으로 등록했다.' % (result['doc'], len(result['tasks'])))
        for task in result['tasks']:
            _say(out, '  %s [%s] %s (줄 %d~%d)' % (task['task_id'], task['size'], task['title'], task['lines'][0], task['lines'][1]))
        _say(out, '데몬: ' + ('시작했다' if started else ('이미 돌고 있다' if not args.no_daemon else '시작하지 않았다(`hflow daemon start`)')))
    return 0


def build_decide_parser():
    parser = argparse.ArgumentParser(prog='hflow decide', description='사람의 결정이 필요한 작업(NEEDS_HUMAN)을 보고 결정을 입력한다')
    parser.add_argument('task_id', nargs='?', help='작업 id. 없으면 대기 목록')
    parser.add_argument('decision', nargs='?', help='결정 내용(500자 이내). 길면 --file')
    parser.add_argument('--file', help='결정 내용을 담은 파일')
    parser.add_argument('--show', action='store_true', help='결정 문서 본문을 보여 준다')
    parser.add_argument('--json', action='store_true')
    return parser


def run_decide(args, env, cwd, out, clock=None):
    queue = DaemonQueue.open(cwd=cwd, env=env, clock=clock)
    try:
        info = collect_status(queue, queue.flow)
        waiting = {item['task_id']: item for item in info['needs_human']}
        if not args.task_id:
            if args.json:
                print(json.dumps({'needs_human': info['needs_human'], 'reports': info['reports']}, ensure_ascii=False, indent=2), file=out)
                return 0
            if not waiting:
                _say(out, '결정을 기다리는 작업이 없다.')
            for item in waiting.values():
                _say(out, '%s  %s%s' % (item['task_id'], item['summary'] or '', '  [결정 입력됨]' if item['has_decision'] else ''))
                _say(out, '    결정 문서: %s' % item['decision_doc'])
                _say(out, '    결정하려면: hflow decide %s "<결정>"' % item['task_id'])
            for path in info['reports']:
                _say(out, '보고서: %s' % path)
            return 0
        if args.task_id not in waiting:
            raise ValidationError('NOT_WAITING', '%s는 사람의 결정을 기다리는 작업이 아니다' % args.task_id)
        item = waiting[args.task_id]
        if args.show or (args.decision is None and not args.file):
            doc = item['decision_doc']
            try:
                _say(out, Path(doc if os.path.isabs(doc) else Path(queue.root) / doc).read_text(encoding='utf-8'))
            except OSError as exc:
                raise ValidationError('DOC_UNREADABLE', '결정 문서를 읽을 수 없다: %s' % exc)
            return 0
        if args.file:
            try:
                text = Path(args.file).read_text(encoding='utf-8').strip()
            except OSError as exc:
                raise ValidationError('FILE_UNREADABLE', '파일을 읽을 수 없다: %s' % exc)
        else:
            text = args.decision
        queue.receive_human_decision(args.task_id, text)
    finally:
        queue.close()
    _say(out, '%s의 결정을 기록했다. 메인 세션이 반영해 작업을 다시 시작한다.' % args.task_id)
    return 0


def build_status_parser():
    parser = argparse.ArgumentParser(prog='hflow status', description='데몬 모드 현황(작업·세션·사람 대기·보고서)')
    parser.add_argument('--json', action='store_true')
    return parser


# ---- 진입 ---------------------------------------------------------------------------------

def _main(kind, argv, env, cwd, out, err, clock=None):
    env = os.environ if env is None else env
    out = out or sys.stdout
    err = err or sys.stderr
    parser = {'daemon': build_daemon_parser, 'start': build_start_parser, 'decide': build_decide_parser, 'status': build_status_parser}[kind]()
    args = parser.parse_args(list(argv))
    try:
        _forbid_sub(env)
        if kind == 'daemon':
            return run_daemon(args, env, cwd, out, err)
        if kind == 'start':
            return run_start(args, env, cwd, out, clock)
        if kind == 'decide':
            return run_decide(args, env, cwd, out, clock)
        return _print_status(args.json, env, cwd, out)
    except daemon_mod.DaemonRunning as exc:
        print('ERROR [DAEMON_RUNNING] %s' % exc, file=err)
        return 3
    except QueueError as exc:
        print('ERROR [%s] %s' % (exc.code, exc.message), file=err)
        return exc.exit_code
    except (OSError, ValueError) as exc:
        print('ERROR [STORAGE] %s' % exc, file=err)
        return 5


def main_daemon(argv=None, env=None, cwd=None, out=None, err=None):
    return _main('daemon', sys.argv[1:] if argv is None else argv, env, cwd, out, err)


def main_start(argv=None, env=None, cwd=None, out=None, err=None, clock=None):
    return _main('start', sys.argv[1:] if argv is None else argv, env, cwd, out, err, clock)


def main_decide(argv=None, env=None, cwd=None, out=None, err=None, clock=None):
    return _main('decide', sys.argv[1:] if argv is None else argv, env, cwd, out, err, clock)


def main_status(argv=None, env=None, cwd=None, out=None, err=None):
    return _main('status', sys.argv[1:] if argv is None else argv, env, cwd, out, err)
