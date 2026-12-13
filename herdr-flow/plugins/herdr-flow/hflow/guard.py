"""L1 훅 실행부: 훅 입력 해석 → 정책 판정 → L2(메인 일회성 허용) 대기 → L3(결정 문서 + NEEDS_HUMAN) → 호스트별 출력.

**적용 대상은 데몬 모드 서브 세션(환경 변수 `HFLOW_TASK`)과 데몬이 띄운 메인(`HFLOW_ROLE=daemon-main`)뿐이다.** 그 밖의 세션은
아무것도 바꾸지 않고 통과한다. 메인에게는 파일 쓰기 도구의 위치 제한만 건다(권한 규칙 `--allowedTools`와 겹치는 2차 방어).
적용 대상에서는 fail-closed다: 입력 해석 실패, 예외, 큐 DB 접근 실패, 진행 중이 아닌 작업은 모두 도구 호출을 막는다.
막을 때는 종료 코드 2와 stderr 사유를 쓴다(Claude Code·Codex 모두 이 형식을 차단으로 읽는다).
"""
from __future__ import annotations

import json
import os
import re
import time
from collections import namedtuple
from pathlib import Path

from . import context, db, guard_secrets, policy
from .guard_shell import normalize
from .guard_types import ALLOW, DENY, ESCALATE, Context, deny
from .plan_docs import INPUT_DIR
from .queue_daemon import DaemonQueue
from .queue_ops import DAEMON, FLOW_PREFIX, HUMAN_PREFIX

Outcome = namedtuple('Outcome', 'code stdout stderr')

HOSTS = ('claude', 'codex', 'agy')
HOOK_TIMEOUT = 600       # hooks.json의 timeout(초). 호스트 기본값과 같다. 대기 시간은 이보다 짧아야 한다.
WAIT_MARGIN = 30         # 훅 제한 시간 전에 끝내기 위한 여유(초)
POLL_SECONDS = 1.0
PROBE_TOOL = '__hflow_guard_probe__'
PROBE_MARK = 'HFLOW-GUARD-PROBE-OK'
MAIN_ROLE = 'daemon-main'
SESSION_RE = re.compile(r'^[A-Za-z0-9_-]{1,40}$')
NOTICE_REPEAT = 3        # 같은 안내를 도구 호출 몇 번까지 붙이는가
NOTICE_MAX_CHARS = 3000
MAIN_WRITE_TOOLS = ('write', 'edit', 'multiedit', 'notebookedit', 'apply_patch')


def passthrough():
    return Outcome(0, '', '')


def block(message):
    return Outcome(2, '', 'herdr-flow 보안 훅: %s\n' % message)


def allow_output(host, reason):
    if host == 'claude':
        body = {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'allow',
                                       'permissionDecisionReason': 'herdr-flow L1: %s' % reason}}
        return Outcome(0, json.dumps(body, ensure_ascii=False) + '\n', '')
    return Outcome(0, '', '')  # Codex는 출력 없는 성공이 통과다


def applies(env):
    """이 세션에 훅을 적용하는가: 데몬 모드 서브(`HFLOW_TASK`)와 데몬이 띄운 메인."""
    return bool(env.get('HFLOW_TASK')) or env.get('HFLOW_ROLE') == MAIN_ROLE


def main_write_dirs(flow, root):
    """데몬 메인이 파일 도구로 쓸 수 있는 폴더: 사용자 보고서와 새 명세·결정 문서."""
    return (Path(flow) / 'reports', Path(root) / INPUT_DIR)


def _enforce_main(raw, env):
    try:
        payload = json.loads(raw)
        tool, tool_input = payload['tool_name'].lower(), payload.get('tool_input') or {}
        target = tool_input.get('file_path') or tool_input.get('notebook_path')
    except (TypeError, ValueError, KeyError, AttributeError):
        return block('훅 입력 형식이 맞지 않는다(tool_name·tool_input)')
    if tool not in MAIN_WRITE_TOOLS:
        return passthrough()  # 그 밖의 도구는 권한 규칙이 정한다
    root, flow = env.get('HFLOW_ROOT'), env.get('HFLOW_DIR')
    if root and flow and isinstance(target, str) and target:
        base = payload.get('cwd') if isinstance(payload.get('cwd'), str) and payload.get('cwd') else root
        full = os.path.normcase(os.path.realpath(os.path.join(base, target)))
        for folder in main_write_dirs(flow, root):
            allowed = os.path.normcase(os.path.realpath(str(folder)))
            if full.startswith(allowed + os.sep):
                return passthrough()
    return block('데몬 메인은 보고서 폴더와 `%s/`의 파일만 쓸 수 있다' % INPUT_DIR)


def wait_seconds(params):
    return max(1, min(int(params['MAIN_PERMISSION_WAIT']), HOOK_TIMEOUT - WAIT_MARGIN))


def run(host, raw, env=None, *, opener=None, sleep=time.sleep, monotonic=time.monotonic, poll=POLL_SECONDS):
    """훅 한 번을 처리해 Outcome을 돌려준다. 적용 대상에서는 어떤 예외도 차단으로 바뀐다."""
    env = os.environ if env is None else env
    if not applies(env):
        return passthrough()
    try:
        if not env.get('HFLOW_TASK'):
            outcome = _enforce_main(raw, env)
        else:
            outcome = _enforce(host, raw, env, opener or DaemonQueue.open, sleep, monotonic, poll)
    except BaseException as exc:  # noqa: B902 - 훅이 죽어도 허용으로 새지 않게 한다
        return block('내부 오류(%s)로 도구 호출을 막았다' % type(exc).__name__)
    return _relay(outcome, host, raw, env)


# ---- 데몬과의 연락: transcript 경로 알리기, 컨텍스트 안내 붙이기 -------------------------------------

def _session_folder(env):
    flow, session = env.get('HFLOW_DIR'), env.get('HFLOW_SESSION')
    if not (flow and session and SESSION_RE.match(session)):
        return None
    folder = Path(flow) / context.RUNS_DIR / session
    return folder if folder.is_dir() else None


def _write_text(path, text):
    tmp = path.with_name('%s.%d.tmp' % (path.name, os.getpid()))
    tmp.write_text(text, encoding='utf-8')
    os.replace(str(tmp), str(path))


def _take_notice(folder):
    """데몬이 써 둔 안내(최대 NOTICE_REPEAT번까지). 없으면 None."""
    try:
        notice = json.loads((folder / context.NOTICE_FILE).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    text = notice.get('text') if isinstance(notice, dict) else None
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        seen = int((folder / context.NOTICE_SEEN).read_text(encoding='utf-8').strip() or 0)
    except (OSError, ValueError):
        seen = 0
    if seen >= NOTICE_REPEAT:
        return None
    _write_text(folder / context.NOTICE_SEEN, str(seen + 1))
    return text.strip()[:NOTICE_MAX_CHARS]


def _with_context(outcome, text):
    """허용·통과 출력에 `additionalContext`를 더한다(PreToolUse: 도구 결과 옆에 시스템 알림으로 들어간다)."""
    body = json.loads(outcome.stdout) if outcome.stdout.strip() else {}
    special = body.setdefault('hookSpecificOutput', {})
    special.setdefault('hookEventName', 'PreToolUse')
    special['additionalContext'] = text
    return Outcome(outcome.code, json.dumps(body, ensure_ascii=False) + '\n', outcome.stderr)


def _relay(outcome, host, raw, env):
    """훅 입력의 `transcript_path`를 데몬에 남기고(컨텍스트 실측용), 데몬이 써 둔 안내를 붙인다.

    판정(outcome)을 바꾸는 일은 없다: 여기서 무슨 일이 나도 원래 결과를 그대로 돌려준다. 막은 호출에는 안내를 붙이지 않는다.
    """
    try:
        folder = _session_folder(env)
        if folder is None:
            return outcome
        payload = json.loads(raw)
        path = payload.get('transcript_path') if isinstance(payload, dict) else None
        if isinstance(path, str) and path.endswith('.jsonl'):
            target = folder / context.TRANSCRIPT_FILE
            try:
                known = target.read_text(encoding='utf-8')
            except OSError:
                known = None
            if known != path:
                _write_text(target, path)
        if outcome.code != 0 or host != 'claude':
            return outcome
        text = _take_notice(folder)
        return _with_context(outcome, text) if text else outcome
    except Exception:  # noqa: BLE001
        return outcome


def _enforce(host, raw, env, opener, sleep, monotonic, poll):
    if host not in HOSTS:
        return block('알 수 없는 호스트(%s)' % host)
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return block('훅 입력을 JSON으로 읽지 못했다')
    if not isinstance(payload, dict) or not isinstance(payload.get('tool_name'), str) or not isinstance(payload.get('tool_input', {}), dict):
        return block('훅 입력 형식이 맞지 않는다(tool_name·tool_input)')
    if payload['tool_name'] == PROBE_TOOL and env.get('HFLOW_GUARD_PROBE') == '1':
        return block(PROBE_MARK)
    if host == 'agy':
        return block('agy는 이 훅으로 강제할 수 없다(데몬 모드 서브로 배정할 수 없는 호스트)')
    cwd = payload.get('cwd') if isinstance(payload.get('cwd'), str) and payload.get('cwd') else None
    queue = opener(cwd=cwd, env=env)
    try:
        return _decide(host, payload, env, queue, cwd, sleep, monotonic, poll)
    finally:
        queue.close()


def _closed(task, worker):
    """이 세션이 더 이상 도구를 쓸 수 없는 이유(쓸 수 있으면 None).

    종료 보고 뒤에는 병합 관문이 이 작업 폴더를 검사·병합하므로 상태가 아직 IN_PROGRESS여도 막는다.
    """
    if task['status'] != 'IN_PROGRESS' or (worker and task.get('worker_id') != worker):
        return '작업 %s이(가) 진행 중이 아니거나 이 세션의 것이 아니다(%s)' % (task['task_id'], task['status'])
    if task.get('report_kind'):
        return '작업 %s은(는) 이미 종료 보고(%s)를 냈다. 세션을 끝낸다' % (task['task_id'], task['report_kind'])
    return None


def own_flow_reads(env, task, queue):
    """서브가 큐 폴더 안에서 읽어도 되는 것: (파일 목록, 폴더 목록). 지시문이 가리키는 문서뿐이다.

    - 내 세션의 지시문 `runs/<HFLOW_SESSION>/prompt.md`(herdr 백엔드는 이 파일을 읽으라고 지시한다)
    - 내 작업의 보존 문서 폴더 `artifacts/<작업>/files/`(결정 문서·인계 노트·지난 로그)
    - 내 작업 명세가 큐 폴더의 제안 사본(`@flow/proposals/...`)이면 그 파일
    다른 세션·작업, DB, 보고서, 데몬 로그는 들어 있지 않다. 쓰기는 이 목록과 무관하게 막힌다.
    """
    flow = Path(queue.flow)
    files, dirs = [], []
    session = env.get('HFLOW_SESSION')
    if session and SESSION_RE.match(session):
        files.append(str(flow / context.RUNS_DIR / session / 'prompt.md'))
    dirs.append(str(flow / 'artifacts' / task['task_id'] / 'files'))
    spec = task.get('spec_path')
    if isinstance(spec, str) and spec.startswith(FLOW_PREFIX):
        proposals = os.path.realpath(str(flow / 'proposals'))
        target = os.path.realpath(str(queue.spec_file(spec)))
        if os.path.normcase(target).startswith(os.path.normcase(proposals) + os.sep):
            files.append(str(queue.spec_file(spec)))
    return tuple(files), tuple(dirs)


def build_context(payload, env, queue, host, cwd):
    task_id = env['HFLOW_TASK']
    task = queue.task(task_id)
    if _closed(task, env.get('HFLOW_WORKER')):
        return None, task
    flow = Path(queue.flow)
    roots = (str(flow.parent),) if flow.name == db.DIR_NAME else ()
    own_files, own_dirs = own_flow_reads(env, task, queue)
    ctx = Context(
        task_id=task_id, worktree=str(queue.root), scope=tuple(task['target_scope']), task_type=task['type'],
        acceptance=task.get('acceptance'), repo_roots=roots, flow_dir=str(flow),
        bulk_threshold=int(queue.params['BULK_DELETE_THRESHOLD']), cwd=cwd or str(queue.root),
        shell='both' if host == 'codex' else 'auto',
        trusted_pythons=tuple(p for p in (env.get('HFLOW_PYTHON'), env.get('CLAUDE_PLUGIN_OPTION_PYTHON_PATH')) if p),
        own_files=own_files, own_dirs=own_dirs)
    return ctx, task


def _decide(host, payload, env, queue, cwd, sleep, monotonic, poll):
    ctx, task = build_context(payload, env, queue, host, cwd)
    if ctx is None:
        return block('%s. 더 이상 도구를 쓸 수 없다' % _closed(task, env.get('HFLOW_WORKER')))
    verdict = policy.decide(policy.Call(payload['tool_name'], payload.get('tool_input', {})), ctx)
    if verdict.kind == ALLOW:
        return allow_output(host, verdict.reason)
    if verdict.kind == ESCALATE:
        return _level2(host, queue, env, ctx, verdict, payload, sleep, monotonic, poll)
    if verdict.kind == DENY and verdict.human:
        return _level3(queue, ctx, verdict, payload)
    return block('%s [규칙 %s]' % (verdict.reason, verdict.rule))


# ---- L2: 메인의 일회성 허용 ---------------------------------------------------

def _level2(host, queue, env, ctx, verdict, payload, sleep, monotonic, poll):
    task_id = ctx.task_id
    deadline = monotonic() + wait_seconds(queue.params)
    pending = []
    for action, target in verdict.needs:
        if queue.consume_permit(task_id, action=action, target=target):
            continue
        req = queue.request_permission(task_id, action=action, target=target, reason=verdict.reason[:200])
        pending.append((req, action, target))
    while pending:
        waiting = []
        for req, action, target in pending:
            status = queue.permission_request(req)
            if status['status'] == 'PERMITTED':
                if not queue.consume_permit(task_id, action=action, target=target):
                    return block('메인이 허용했지만 허용 토큰이 없다(만료되었거나 범위가 맞지 않는다): %s %s' % (action, target[:200]))
            elif status['status'] == 'DENIED' and str(status.get('decision_reason') or '').startswith(HUMAN_PREFIX):
                return _level3(queue, ctx, deny(status['decision_reason'], 'l2_human'), payload)
            elif status['status'] == 'DENIED':
                return block('메인이 거부했다(%s): %s' % (req, status.get('decision_reason') or verdict.reason))
            else:
                waiting.append((req, action, target))
        pending = waiting
        if not pending:
            break
        remaining = deadline - monotonic()
        if remaining <= 0:
            for req, _action, _target in pending:
                queue.expire_request(req)
            return block('메인 판단을 %d초 기다렸지만 응답이 없어 거부한다(%s)' % (wait_seconds(queue.params), verdict.reason))
        sleep(min(poll, remaining))
    closed = _closed(queue.task(task_id), env.get('HFLOW_WORKER'))  # 기다리는 동안 보고·실패했을 수 있다
    if closed:
        return block(closed)
    return allow_output(host, 'L2 일회성 허용: ' + verdict.reason)


# ---- L3: 결정 문서 + NEEDS_HUMAN -----------------------------------------------

def _summarize_call(payload):
    tool = payload.get('tool_name')
    tool_input = payload.get('tool_input') or {}
    detail = ''
    if isinstance(tool_input, dict):
        for key in ('command', 'cmd', 'file_path', 'notebook_path', 'path', 'url', 'query', 'pattern'):
            if isinstance(tool_input.get(key), str):
                detail = normalize(tool_input[key])[:300]
                break
    return '%s: %s' % (tool, guard_secrets.redact(detail)) if detail else str(tool)


def _decision_doc(ctx, verdict, payload, dependents):
    folder = Path(ctx.worktree) / '.hflow' / 'decisions'
    folder.mkdir(parents=True, exist_ok=True)
    name = '%s-L1.md' % ctx.task_id
    n = 1
    while (folder / name).exists():
        n += 1
        name = '%s-L1-%d.md' % (ctx.task_id, n)
    text = '\n'.join([
        '# %s L1 보안 훅 거부' % ctx.task_id, '',
        '## 배경',
        '- 도구 호출: `%s`' % _summarize_call(payload).replace('`', "'"),
        '- 적용 규칙: `%s`' % verdict.rule,
        '- 사유: %s' % verdict.reason, '',
        '## 결정할 질문',
        '작업 %s에 이 행동 없이 계속하게 할 것인가?' % ctx.task_id, '',
        '## 선택지',
        '1. 작업 명세·`target_scope`를 고쳐 같은 작업을 다시 등록한다(`requeue`). 영향: 이 행동 없이 처음부터 다시 돈다.',
        '2. 이 행동이 꼭 필요하면 사람이 직접 한 뒤 다시 등록한다. 영향: 사람 손이 필요하고, 서브의 거부 규칙은 그대로다.',
        '3. 작업을 취소한다. 영향: 아래 막히는 작업도 선행 실패로 남는다(`cancel --cascade`면 함께 취소).', '',
        '## 막히는 작업',
        '\n'.join('- %s (%s)' % (d['task_id'], d['status']) for d in dependents) or '- 없음', '',
        '## 추천안',
        '거부 목록에 걸린 행동은 L2(메인)가 아니라 사람이 정한다. 작업이 왜 이 행동을 하려 했는지 `.hflow/logs`와 이력을 보고, '
        '필요 없으면 1번으로 명세를 고쳐 다시 등록하는 것을 권한다.', ''])
    path = folder / name
    path.write_text(text, encoding='utf-8')
    return path


def _level3(queue, ctx, verdict, payload):
    note = ''
    if queue.task(ctx.task_id).get('report_kind'):
        return block('%s [규칙 %s] 종료 보고 뒤의 호출이라 막기만 한다' % (verdict.reason, verdict.rule))
    try:
        path = _decision_doc(ctx, verdict, payload, queue.dependents(ctx.task_id))
        rel = os.path.relpath(str(path), ctx.worktree).replace('\\', '/')
        queue.human(ctx.task_id, doc=rel, summary=('L1 거부: %s' % verdict.rule)[:queue.params['SUMMARY_MAX']], actor=DAEMON)
        note = '작업 %s을(를) NEEDS_HUMAN으로 기록했다(결정 문서 %s). 지금 하던 일을 멈추고 세션을 종료하라.' % (ctx.task_id, rel)
    except Exception as exc:  # 기록에 실패해도 호출은 막는다
        note = 'NEEDS_HUMAN 기록에 실패했다(%s). 호출은 막혔으니 `hflow queue human`으로 직접 보고하라.' % type(exc).__name__
    return block('%s [규칙 %s] %s' % (verdict.reason, verdict.rule, note))
