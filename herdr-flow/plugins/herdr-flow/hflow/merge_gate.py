"""병합 관문(설계서 7장). 서브가 `queue finish`로 끝낸 작업을 DONE으로 올릴지 데몬(또는 메인)이 판정한다.

순서: ①범위 검사 ②출력 보정 ③acceptance ④통합(rebase → 재검증 → fast-forward, 한 번에 하나) ⑤DONE·정리.

결과는 `DaemonQueue.mark_done` / `fail_task`로 기록한다. 작업 탓이 아닌 이유로 통합하지 못하면 **보류**하고 상태를
바꾸지 않는다(`GateResult.outcome == 'DEFERRED'`). 보류한 작업은 같은 `MergeGate.run(task_id)`를 다시 부르면 이어진다.

미커밋 변경 처리 방침(워크트리 안)
- 커밋된 이력(`base..HEAD`의 모든 커밋)과 미커밋·미추적 변경을 합쳐 범위를 검사한다. 이름 바꿈·삭제는 옛 경로와 새 경로를 모두 본다.
  중간에 범위 밖을 건드렸다 되돌린 커밋도 위반이다(이력이 통합 브랜치로 들어가기 때문이다).
- 범위 안의 미커밋 변경은 관문이 한 커밋으로 모아 함께 병합한다. 범위 밖이면 SCOPE_VIOLATION이다.
- 서브가 보고한 문서(명세·결정 문서·인계 노트·상세 로그)가 **미추적 파일**이면 위반으로 세지 않는다. 큐 폴더로 복사한 뒤
  워크트리에서 지우고 병합하지 않는다(acceptance가 이 파일들에 기대지 못하게 한다).
- `assume-unchanged`·`skip-worktree`로 숨긴 변경은 검사 전에 풀어서 드러낸다. 무시 규칙(.gitignore)에 걸린 파일은 검사하지 않는다.

사용자의 원본 폴더 보호
- 통합 브랜치가 어느 worktree에도 체크아웃돼 있지 않으면 `update-ref`(옛 값 확인)로만 옮긴다.
- 체크아웃돼 있으면 그 폴더에서 `merge --ff-only`만 쓴다. 미커밋·미추적 변경이 이번 병합이 건드릴 경로와 겹치거나, 병합·rebase가
  도중에 멈춰 있으면 건드리지 않고 보류한다. `reset --hard`·강제 갱신·`checkout --force`는 쓰지 않는다.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess

from collections import namedtuple

from . import filelock, gitutil, scope as scope_mod
from .queue_ops import ARTIFACTS_DIR, FLOW_PREFIX, TransitionError
from .worktree import ARTIFACT_COLUMNS, Worktrees, WorktreeError

AcceptanceResult = namedtuple('AcceptanceResult', 'returncode output timed_out')
CODE_FREE_TYPES = ('RESEARCH', 'PLAN')   # 코드를 바꾸지 않는 유형: outputs/ 아래만 허용하고 acceptance는 건너뛴다
LOG_TAIL = 6000
MAX_LISTED = 50
STRIP_ENV = ('HERDR_CREW_ROLE', 'HFLOW_TASK', 'HFLOW_WORKER')
INTEGRATION_NOTE = 'hflow: %s 병합(fast-forward)'


class GateResult:
    """관문 결과. `outcome`은 DONE | FAILED | DEFERRED."""

    def __init__(self, task_id, outcome, **fields):
        self.task_id = task_id
        self.outcome = outcome
        self.status = None            # 관문 뒤 작업 상태
        self.error_code = None
        self.summary = ''
        self.reason = None            # 보류 사유(DEFERRED)
        self.retryable = None
        self.commit = None            # 통합 브랜치에 들어간 마지막 커밋
        self.base = None              # 병합 직전 통합 브랜치 끝
        self.outputs = []
        self.outputs_corrected = False
        self.acceptance = None        # passed | skipped(코드 무변경 유형) | none(명령 없음) | failed
        self.unblocked = []
        self.log = None               # 저장 형식 경로(`@flow/...`)
        self.cleanup = None
        self.details = []
        self.__dict__.update(fields)

    def to_dict(self):
        return dict(self.__dict__)


class _Stop(Exception):
    def __init__(self, result):
        super().__init__(result.summary)
        self.result = result


class _Run:
    """한 번의 관문 실행 동안 쌓는 기록(로그 파일 내용)."""

    def __init__(self, task):
        self.task = task
        self.lines = []
        self.acceptance = None
        self.preserved = []

    def say(self, text):
        self.lines.append(text)


# ---- acceptance 실행기 --------------------------------------------------------

def _kill_tree(proc):
    try:
        if os.name == 'nt':
            subprocess.run(['taskkill', '/F', '/T', '/PID', str(proc.pid)], capture_output=True, timeout=30)
        else:
            import signal
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


def default_runner(command, cwd, timeout):
    """`command`를 셸로 `cwd`에서 실행한다. 시간이 넘으면 프로세스 트리를 끊는다.

    컨테이너 어댑터는 같은 시그니처 `runner(command, cwd, timeout) -> AcceptanceResult`로 이것을 감싸 바꿔 끼운다.
    """
    env = {k: v for k, v in os.environ.items() if k not in STRIP_ENV}
    kwargs = {'cwd': str(cwd), 'shell': True, 'stdout': subprocess.PIPE, 'stderr': subprocess.STDOUT,
              'stdin': subprocess.DEVNULL, 'env': env}
    if os.name == 'nt':
        kwargs['creationflags'] = getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
    else:
        kwargs['start_new_session'] = True
    proc = subprocess.Popen(command, **kwargs)
    timed_out = False
    try:
        raw, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc)
        try:
            raw, _ = proc.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            raw = b''
    return AcceptanceResult(proc.returncode, (raw or b'').decode('utf-8', errors='replace'), timed_out)


# ---- 관문 ---------------------------------------------------------------------

class MergeGate:
    def __init__(self, queue, cwd=None, runner=None):
        self.q = queue
        self.wt = Worktrees(queue, cwd)
        self.runner = runner or default_runner
        self.p = queue.params
        self.timeout = self.p['GIT_TIMEOUT']

    # ---- 진입점 -------------------------------------------------------------

    def run(self, task_id):
        """종료 보고(FINISH)를 낸 작업 하나를 처리한다. `GateResult`를 돌려준다."""
        task = self.q.task(task_id)
        if task['status'] != 'IN_PROGRESS':
            raise TransitionError('NOT_IN_PROGRESS', '%s는 진행 중이 아니라 병합 관문에 보낼 수 없다(%s)' % (task_id, task['status']))
        if task['report_kind'] != 'FINISH':
            raise TransitionError('NOT_FINISHED', '%s는 종료 보고(finish)가 없다(보고=%s). 관문은 finish한 작업만 처리한다' % (
                task_id, task['report_kind'] or '없음'))
        run = _Run(task)
        try:
            return self._run(task, run)
        except _Stop as stop:
            return stop.result
        except gitutil.GitError as exc:
            run.say('git 오류: %s' % exc)
            try:
                return self._fail(task, run, 'TOOL_ERROR', 'git 오류', {'git': str(exc)[:300]})
            except _Stop as stop:
                return stop.result

    # ---- 본 흐름 ------------------------------------------------------------

    def _run(self, task, run):
        task_id = task['task_id']
        integ = self.wt.integration()
        entry = self.wt.find(task_id)
        if entry is None or not Path(entry['path']).is_dir():
            run.say('worktree가 없다')
            self._fail(task, run, 'TOOL_ERROR', 'worktree 없음')
        path = Path(entry['path'])
        run.say('작업 %s, worktree %s, 통합 브랜치 %s' % (task_id, path, integ))
        expected = self.wt.branch_for(task_id)
        if gitutil.current_branch(path) != expected:
            run.say('worktree가 %s 브랜치가 아니다(분리된 HEAD 포함)' % expected)
            self._fail(task, run, 'TOOL_ERROR', 'worktree 브랜치가 다름')

        previous = self._previous_merge(task)
        if previous:
            run.say('이전 실행에서 이미 병합됐다(%s). DONE 기록만 이어서 한다' % previous['commit'][:10])
            return self._complete(task, run, previous['commit'], previous['base'], previous['outputs'], integ, replay=True)

        run.preserved = self.wt.preserve_artifacts(task_id, path)['files']
        tip = gitutil.rev(self.wt.main, 'refs/heads/' + integ)
        base = gitutil.merge_base(path, 'HEAD', tip)

        # ① 범위 검사 (미커밋 변경 포함)
        self._scope_check(task, run, path, base)
        # ② 출력 일치 검사는 병합 직전의 실제 diff로 한다(_complete). 여기서는 acceptance까지 먼저 본다.
        # ③ 검증
        self._verify(task, run, path, '검증')
        # ④ 통합
        try:
            with filelock.locked(self.q.flow / 'merge.lock', timeout=self.p['MERGE_LOCK_TIMEOUT']):
                commit, merged_base, actual = self._integrate(task, run, path, integ)
        except filelock.LockTimeout as exc:
            self._defer(task, run, 'LOCK_BUSY', str(exc))
        # ⑤ 완료
        return self._complete(task, run, commit, merged_base, actual, integ)

    # ---- ① 범위 ---------------------------------------------------------------

    def _allowed(self, task, rel):
        if not scope_mod.in_scope(rel, task['target_scope']):
            return False
        if task['type'] in CODE_FREE_TYPES:
            outputs_dir = (self.p['OUTPUTS_DIR'] or 'outputs').strip('/')
            return rel == outputs_dir or rel.startswith(outputs_dir + '/')
        return True

    def _scope_check(self, task, run, path, base):
        flagged = gitutil.clear_index_flags(path)
        if flagged:
            run.say('assume-unchanged/skip-worktree로 숨긴 변경 %d건을 드러냈다' % len(flagged))
        dirty = gitutil.status_entries(path)
        documents = {task[c] for c in ARTIFACT_COLUMNS if task[c] and not task[c].startswith(FLOW_PREFIX)}
        exempt = sorted({rel for code, rel in dirty if code == '??' and rel in documents})
        dirty_paths = {rel for _, rel in dirty if rel not in exempt}
        history = gitutil.history_paths(path, base, 'HEAD')
        violations = sorted(rel for rel in (history | dirty_paths) if not self._allowed(task, rel))
        run.say('범위 검사: 커밋 이력 %d경로, 미커밋·미추적 %d경로, 보고 문서(제외) %d건' % (len(history), len(dirty_paths), len(exempt)))
        if violations:
            run.say('범위 밖 변경 %d건(범위=%s%s):' % (len(violations), ', '.join(task['target_scope']),
                                                       ', 산출물 폴더=%s' % (self.p['OUTPUTS_DIR'] or 'outputs') if task['type'] in CODE_FREE_TYPES else ''))
            run.lines.extend('  ' + rel for rel in violations[:MAX_LISTED])
            if len(violations) > MAX_LISTED:
                run.say('  … 외 %d건' % (len(violations) - MAX_LISTED))
            first = violations[0]
            self._fail(task, run, 'SCOPE_VIOLATION', '범위 밖 변경 %d건' % len(violations),
                       {'count': len(violations), 'paths': violations[:MAX_LISTED], 'first': first,
                        'uncommitted': sorted(p for p in violations if p in dirty_paths)[:MAX_LISTED]})
        for rel in exempt:
            try:
                os.remove(str(path / rel))
            except OSError:
                pass
        if exempt:
            run.say('보고 문서 %d건은 큐 폴더에 보존하고 worktree에서 지웠다' % len(exempt))
        if dirty_paths:
            self._git(path, 'add', '-A')
            self._git(path, 'commit', '-q', '--no-verify', '-m', 'hflow: %s 미커밋 변경 수집' % task['task_id'], gate=True)
            run.say('범위 안의 미커밋 변경 %d건을 커밋 하나로 모았다' % len(dirty_paths))

    # ---- ③ 검증 ---------------------------------------------------------------

    def _verify(self, task, run, path, label):
        command = (task['acceptance'] or '').strip()
        if task['type'] in CODE_FREE_TYPES:
            run.acceptance = 'skipped'
            run.say('%s: %s 유형이라 acceptance를 건너뛴다' % (label, task['type']))
            return
        if not command:
            run.acceptance = 'none'
            run.say('%s: acceptance가 없다' % label)
            return
        timeout = self.p['ACCEPTANCE_TIMEOUT']
        run.say('%s: %s' % (label, command))
        try:
            result = self.runner(command, path, timeout)
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            run.say('실행기 오류: %s' % exc)
            self._fail(task, run, 'TOOL_ERROR', 'acceptance 실행기 오류', {'error': str(exc)[:300]})
        tail = (result.output or '')[-LOG_TAIL:]
        if result.timed_out:
            run.acceptance = 'failed'
            run.say('시간 초과(%d초). 출력 끝부분:\n%s' % (timeout, tail))
            self._fail(task, run, 'ACCEPTANCE_FAILED', '검증 시간 초과(%d초)' % timeout, {'timeout': timeout, 'command': command})
        if result.returncode != 0:
            run.acceptance = 'failed'
            run.say('종료 코드 %s. 출력 끝부분:\n%s' % (result.returncode, tail))
            self._fail(task, run, 'ACCEPTANCE_FAILED', '검증 실패(종료 코드 %s)' % result.returncode,
                       {'returncode': result.returncode, 'command': command})
        run.acceptance = 'passed'
        run.say('%s 통과' % label)

    # ---- ④ 통합 ---------------------------------------------------------------

    def _integrate(self, task, run, path, integ):
        main = self.wt.main
        ref = 'refs/heads/' + integ
        rounds = self.p['MERGE_ROUNDS']
        for number in range(1, rounds + 1):
            tip = gitutil.rev(main, ref)
            if tip is None:
                self._fail(task, run, 'TOOL_ERROR', '통합 브랜치를 찾지 못함')
            rebased = False
            if not gitutil.is_ancestor(path, tip, 'HEAD'):
                self._rebase(task, run, path, tip)
                rebased = True
            if rebased:
                self._verify(task, run, path, 'rebase 뒤 재검증')
            head = gitutil.rev(path, 'HEAD')
            if self._fast_forward(task, run, integ, tip, head):
                actual = sorted(gitutil.diff_paths(path, tip, head))
                run.say('통합 브랜치 %s를 %s에서 %s로 fast-forward했다' % (integ, tip[:10], head[:10]))
                return head, tip, actual
            run.say('통합 브랜치가 그새 움직였다. rebase부터 다시 한다(%d/%d)' % (number, rounds))
        self._fail(task, run, 'MERGE_CONFLICT', '통합 브랜치가 계속 바뀜', {'rounds': rounds})

    def _rebase(self, task, run, path, tip):
        result = self._git(path, 'rebase', tip, gate=True, check=False)
        if result.returncode == 0:
            run.say('통합 브랜치 %s 위로 rebase했다' % tip[:10])
            return
        conflicts = gitutil.nul_list(gitutil.run(path, 'diff', '--name-only', '-z', '--diff-filter=U', check=False).stdout)
        gitutil.run(path, 'rebase', '--abort', check=False, timeout=self.timeout)
        run.say('rebase 충돌 %d건:' % len(conflicts))
        run.lines.extend('  ' + rel for rel in conflicts[:MAX_LISTED])
        run.say((result.stderr or result.stdout or '')[-LOG_TAIL:])
        self._fail(task, run, 'MERGE_CONFLICT', '병합 충돌 %d건' % len(conflicts),
                   {'conflicts': conflicts[:MAX_LISTED], 'onto': tip})

    def _fast_forward(self, task, run, integ, old, new):
        """통합 브랜치를 old에서 new로 옮긴다. 옮겼으면 True, 그새 움직였으면 False, 안전하지 않으면 보류한다."""
        if old == new:
            return True
        main = self.wt.main
        ref = 'refs/heads/' + integ
        holder = gitutil.checked_out(main, integ)
        if holder is None:
            result = gitutil.run(main, 'update-ref', '-m', INTEGRATION_NOTE % task['task_id'], ref, new, old, check=False)
            if result.returncode == 0:
                return True
            if gitutil.rev(main, ref) != old:
                return False
            self._defer(task, run, 'INTEGRATION_REFUSED', result.stderr)
        busy = gitutil.busy_operation(holder)
        if busy:
            self._defer(task, run, 'INTEGRATION_BUSY', '통합 브랜치가 체크아웃된 폴더(%s)에서 %s가 진행 중이다' % (holder, busy))
        if gitutil.rev(main, ref) != old:
            return False
        clash = self._clashes(holder, gitutil.diff_paths(holder, old, new))
        if clash:
            self._defer(task, run, 'INTEGRATION_DIRTY',
                        '통합 브랜치가 체크아웃된 폴더(%s)에 이번 병합과 겹치는 미커밋·미추적·무시 파일이 있다: %s' % (
                            holder, ', '.join(clash[:10])), {'paths': clash[:MAX_LISTED]})
        result = gitutil.run(holder, 'merge', '--ff-only', '--no-edit', new, check=False, timeout=self.timeout)
        current = gitutil.rev(main, ref)
        if current == new:
            return True
        if current != old:
            return False
        self._defer(task, run, 'INTEGRATION_REFUSED', result.stderr or result.stdout)

    @staticmethod
    def _clashes(holder, changed):
        """병합이 건드릴 경로(changed)와 사용자의 폴더에 있는 변경·미추적·무시된 파일이 겹치는 경로들."""
        dirty = [rel for _, rel in gitutil.status_entries(holder)]
        exact = {rel.casefold() for rel in dirty}
        parents = set()
        for rel in dirty:
            parts = rel.casefold().split('/')
            parents.update('/'.join(parts[:i]) for i in range(1, len(parts)))
        hit = set()
        for rel in changed:
            key = rel.casefold()
            parts = key.split('/')
            if key in exact or key in parents or any('/'.join(parts[:i]) in exact for i in range(1, len(parts))):
                hit.add(rel)
        hit.update(gitutil.ignored_existing(holder, changed))
        return sorted(hit)

    # ---- ⑤ 완료 ---------------------------------------------------------------

    def _previous_merge(self, task):
        """이 시도에서 이미 통합 브랜치에 들어갔는데 DONE 기록 전에 멈췄다면 그 병합 기록."""
        found = None
        for event in self.q.events(task['task_id']):
            payload = event['payload'] or {}
            if event['type'] == 'transition' and payload.get('to') == 'IN_PROGRESS':
                found = None
            elif event['type'] == 'gate_merged':
                found = payload
        return found

    def _complete(self, task, run, commit, base, actual, integ, replay=False):
        task_id = task['task_id']
        reported = list(task['outputs'] or [])
        corrected = set(reported) != set(actual)
        if corrected and not replay:
            run.say('outputs를 실제 diff로 고쳤다: 보고 %s → 실제 %s' % (reported, actual))
            self.q.note_event(task_id, 'outputs_corrected', {'reported': reported, 'actual': actual})
        if not replay:
            self.q.note_event(task_id, 'gate_merged', {'commit': commit, 'base': base, 'outputs': actual, 'integration': integ})
        done = self.q.mark_done(task_id, outputs=actual)
        result = GateResult(task_id, 'DONE', status=done['status'], commit=commit, base=base, outputs=actual,
                            outputs_corrected=corrected, acceptance=run.acceptance, unblocked=done.get('unblocked', []),
                            summary='병합 완료', details=run.lines, artifacts=run.preserved)
        try:
            self.wt.remove(task_id, force=True)
            result.cleanup = 'removed'
        except (WorktreeError, gitutil.GitError) as exc:
            result.cleanup = 'failed'
            run.say('worktree 정리 실패(DONE에는 영향 없음): %s' % exc)
            self.q.note_event(task_id, 'worktree_cleanup_failed', {'error': str(exc)[:300]})
        result.log = self._write_log(task, run)
        return result

    # ---- 실패·보류 ------------------------------------------------------------

    def _fail(self, task, run, code, summary, extra=None):
        stored = self._write_log(task, run)
        done = self.q.fail_task(task['task_id'], code, summary=summary, log_stored=stored, extra=dict(extra or {}, gate=True))
        raise _Stop(GateResult(task['task_id'], 'FAILED', status=done['status'], error_code=code, summary=summary,
                               retryable=done['status'] == 'FAILED_RETRYABLE', acceptance=run.acceptance, log=stored,
                               details=run.lines, artifacts=run.preserved))

    def _defer(self, task, run, reason, message, extra=None):
        run.say('보류(%s): %s' % (reason, (message or '').strip()))
        stored = self._write_log(task, run)
        self.q.note_event(task['task_id'], 'gate_deferred', dict(extra or {}, reason=reason, message=(message or '').strip()[:300]))
        raise _Stop(GateResult(task['task_id'], 'DEFERRED', status='IN_PROGRESS', reason=reason, summary=(message or '').strip()[:300],
                               acceptance=run.acceptance, log=stored, details=run.lines, artifacts=run.preserved))

    def _write_log(self, task, run):
        rel = '%s/%s/gate-%d.log' % (ARTIFACTS_DIR, task['task_id'], task['attempt'])
        target = self.q.flow / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('\n'.join(run.lines) + '\n', encoding='utf-8')
        return FLOW_PREFIX + rel

    def _git(self, path, *args, gate=False, check=True):
        config = ()
        if gate:
            config = ('core.hooksPath=' + str(self.q.flow / 'no-hooks'), 'commit.gpgsign=false', 'rebase.autoStash=false') + \
                gitutil.ident_config(path)
        return gitutil.run(path, *args, check=check, config=config, timeout=self.timeout)
