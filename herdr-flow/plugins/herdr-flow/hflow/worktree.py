"""작업별 git worktree 관리(설계서 6장·8.1·7장 5번).

- 저장소 **밖** 폴더 `<WORKTREE_ROOT>/<task id>`에, 통합 브랜치 최신 커밋에서 갈라진 브랜치 `hflow/<task id>`로 만든다.
- 재시도는 깨끗한 새 worktree에서 시작한다. 예외는 `CONTEXT_HANDOFF`로, 같은 worktree를 이어 쓴다.
- `CONTEXT_KILLED`로 끝난 worktree는 지우지 않고 `<task id>.kept-N`으로 옮겨 조사용으로 보존한다.
- worktree를 지우기 전에 결정 문서·인계 노트·명세·상세 로그를 큐 폴더(`artifacts/<task id>/files/`)로 복사해 둔다.
- 상태는 git이 가진 worktree 목록에서만 읽는다(따로 저장하지 않는다). 이 모듈은 `WORKTREE_ROOT` 밖의 worktree는 건드리지 않는다.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil

from . import gitutil
from .queue_ops import ARTIFACTS_DIR, FLOW_PREFIX, TASK_ID, QueueError

ARTIFACT_COLUMNS = ('spec_path', 'decision_doc', 'handoff_note', 'detail_log')
LOCAL_DIR = '.hflow'   # worktree 안의 작업 문서 폴더. 안의 .gitignore(`*`)가 git에서 숨겨 `git add -A`로 커밋되지 않는다
NAME = re.compile(r'^(T-\d+)(?:\.kept-(\d+))?$')


class WorktreeError(QueueError):
    exit_code = 3


class Worktrees:
    def __init__(self, queue, cwd=None):
        self.q = queue
        self.params = queue.params
        self.timeout = queue.params['GIT_TIMEOUT']
        try:
            self.main = gitutil.main_worktree(cwd or queue.root, self.timeout)
        except gitutil.GitError as exc:
            raise WorktreeError('NOT_GIT', 'git 저장소가 아니다: %s' % exc)
        self._root = None

    # ---- 설정 ---------------------------------------------------------------

    @property
    def root(self):
        """worktree를 두는 폴더. 설정(`WORKTREE_ROOT`)이 없으면 저장소 옆 `<저장소 이름>.hflow-wt`다."""
        if self._root is None:
            configured = self.params['WORKTREE_ROOT']
            if configured:
                path = Path(os.path.expandvars(configured)).expanduser()
                if not path.is_absolute():
                    path = self.main.parent / path
            else:
                path = self.main.parent / (self.main.name + '.hflow-wt')
            real, repo = _real(path), _real(self.main)
            if real == repo or real.startswith(repo + os.sep):
                raise WorktreeError('WORKTREE_INSIDE_REPO', 'worktree 폴더는 저장소 밖이어야 한다: %s' % path)
            self._root = path
        return self._root

    def integration(self):
        """통합 브랜치 이름: 설정값, 없으면 main, 없으면 master."""
        wanted = self.params['INTEGRATION_BRANCH']
        candidates = [wanted] if wanted else ['main', 'master']
        for name in candidates:
            if gitutil.branch_exists(self.main, name):
                return name
        raise WorktreeError('NO_INTEGRATION_BRANCH', '통합 브랜치가 없다(%s). HFLOW_INTEGRATION_BRANCH로 정한다' % ', '.join(candidates))

    def path_for(self, task_id, kept=None):
        return self.root / (task_id if kept is None else '%s.kept-%d' % (task_id, kept))

    @staticmethod
    def branch_for(task_id, kept=None):
        return gitutil.BRANCH_PREFIX + (task_id if kept is None else '%s-kept-%d' % (task_id, kept))

    # ---- 조회 ---------------------------------------------------------------

    def entries(self):
        """이 모듈이 만든 worktree: [{task_id, kind(active|kept), path, branch, head, kept}]."""
        base = _real(self.root)
        found = []
        for entry in gitutil.worktrees(self.main, self.timeout)[1:]:
            real = _real(entry['path'])
            if os.path.dirname(real) != base:
                continue
            match = NAME.match(os.path.basename(entry['path'].as_posix().rstrip('/')))
            if not match:
                continue
            found.append({'task_id': match.group(1), 'kind': 'kept' if match.group(2) else 'active',
                          'kept': int(match.group(2)) if match.group(2) else None, 'path': str(entry['path']),
                          'branch': entry['branch'], 'head': entry['head'], 'prunable': entry['prunable']})
        return found

    def find(self, task_id):
        for entry in self.entries():
            if entry['task_id'] == task_id and entry['kind'] == 'active' and not entry['prunable']:
                return entry
        return None

    def list(self):
        base = gitutil.rev(self.main, 'refs/heads/' + self.integration())
        items = []
        for entry in self.entries():
            item = dict(entry)
            if entry['prunable'] or not Path(entry['path']).is_dir():
                item.update(dirty=None, ahead=None)
            else:
                item['dirty'] = bool(self._dirty(entry['task_id'], entry['path']))
                count = gitutil.out(entry['path'], 'rev-list', '--count', '%s..HEAD' % base, check=False)
                item['ahead'] = int(count) if count.isdigit() else None
            items.append(item)
        return sorted(items, key=lambda i: (i['task_id'], i['kept'] or 0))

    # ---- 만들기 -------------------------------------------------------------

    def add(self, task_id):
        """작업의 worktree를 준비한다(IN_PROGRESS인 작업만). 같은 작업이 `CONTEXT_HANDOFF`로 이어지면 기존 것을 재사용한다."""
        self._task_id(task_id)
        task = self.q.task(task_id)
        if task['status'] != 'IN_PROGRESS':
            raise WorktreeError('NOT_IN_PROGRESS', '%s는 진행 중이 아니라 worktree를 만들 수 없다(%s). 먼저 리스를 잡는다' % (task_id, task['status']))
        integration = self.integration()
        self._run('worktree', 'prune')
        existing = self.find(task_id)
        resume = task['error_code'] == 'CONTEXT_HANDOFF' and task['handoff_count'] > 0
        if existing and resume and Path(existing['path']).is_dir():
            return self._info(task, existing['path'], existing['branch'], integration, reused=True)
        replaced = None
        if existing:
            if task['error_code'] == 'CONTEXT_KILLED':
                replaced = 'kept'
                self.keep(task_id, reason='CONTEXT_KILLED 뒤 재시도', _entry=existing)
            else:
                replaced = 'removed'
                self.remove(task_id, force=True)
        path, branch = self.path_for(task_id), self.branch_for(task_id)
        if path.exists():
            raise WorktreeError('PATH_EXISTS', 'git이 모르는 폴더가 이미 있다. 직접 확인한다: %s' % path)
        self._free_branch(branch, integration)
        base = gitutil.rev(self.main, 'refs/heads/' + integration)
        self.root.mkdir(parents=True, exist_ok=True)
        self._run('worktree', 'add', '-q', '-b', branch, str(path), base)
        copied = self._seed(task, path)
        info = self._info(task, str(path), branch, integration, reused=False, base=base)
        info.update(replaced=replaced, spec_copied=copied['spec_copied'], note_restored=copied['note_restored'])
        self.q.note_event(task_id, 'worktree_added', {'path': str(path), 'branch': branch, 'base': base, 'replaced': replaced})
        return info

    def _free_branch(self, branch, integration):
        """같은 이름의 낡은 브랜치(worktree 없이 남은 것)를 치운다. 병합 안 된 커밋이 있으면 이름만 바꿔 남긴다."""
        if not gitutil.branch_exists(self.main, branch):
            return
        if gitutil.checked_out(self.main, branch):
            raise WorktreeError('BRANCH_IN_USE', '%s가 다른 worktree에 체크아웃돼 있다' % branch)
        if gitutil.is_ancestor(self.main, 'refs/heads/' + branch, 'refs/heads/' + integration):
            self._run('branch', '-D', branch)
        else:
            self._run('branch', '-m', branch, '%s-kept-%d' % (branch, self._next_kept(branch)))

    def _next_kept(self, branch):
        number = 1
        while gitutil.branch_exists(self.main, '%s-kept-%d' % (branch, number)):
            number += 1
        return number

    def _seed(self, task, path):
        """작업 문서 폴더(`.hflow/`, git이 무시)를 만들고 명세를 넣는다.

        명세가 커밋돼 있으면 worktree에 이미 있으니 그대로 쓰고, 원본 폴더에만 있으면 `.hflow/spec/<원래 경로>`로 복사한다
        (원래 경로에 두면 서브가 `git add -A`로 커밋해 범위 위반이 된다). 인계 재개는 보존해 둔 노트를 되돌려 놓는다.
        """
        local = path / LOCAL_DIR
        local.mkdir(exist_ok=True)
        if not (local / '.gitignore').exists():
            (local / '.gitignore').write_text('*\n', encoding='utf-8')
        result = {'spec_copied': False, 'note_restored': False, 'spec_file': None}
        spec = task['spec_path']
        if spec and spec.startswith(FLOW_PREFIX):   # 승인된 제안의 명세: 큐 폴더 사본을 작업 문서 폴더로 가져온다
            source = self.q.spec_file(spec)
            if source.is_file():
                target = local / 'spec' / spec[len(FLOW_PREFIX):]
                _copy(source, target)
                result.update(spec_copied=True, spec_file=str(target))
        elif spec and (path / spec).is_file():
            result['spec_file'] = str(path / spec)
        elif spec and (self.main / spec).is_file():
            _copy(self.main / spec, local / 'spec' / spec)
            result.update(spec_copied=True, spec_file=str(local / 'spec' / spec))
        note = task['handoff_note']
        if note and task['error_code'] == 'CONTEXT_HANDOFF' and not (path / note).exists():
            saved = self._saved(task['task_id']) / note
            if saved.is_file():
                _copy(saved, path / note)
                result['note_restored'] = True
        return result

    def _info(self, task, path, branch, integration, reused, base=None):
        task_id = task['task_id']
        spec = task['spec_path']
        rel = spec[len(FLOW_PREFIX):] if spec and spec.startswith(FLOW_PREFIX) else spec
        spec_file = [p for p in (Path(path) / rel, Path(path) / LOCAL_DIR / 'spec' / rel) if p.is_file()] if rel else []
        return {'spec_file': str(spec_file[0]) if spec_file else None, 'local_dir': str(Path(path) / LOCAL_DIR),'task_id': task_id, 'path': str(path), 'branch': branch, 'integration': integration, 'reused': reused,
                'base': base or gitutil.merge_base(path, 'HEAD', 'refs/heads/' + integration),
                'env': {'HERDR_CREW_ROLE': 'sub', 'HFLOW_TASK': task_id, 'HFLOW_WORKER': task['worker_id'] or '',
                        'HFLOW_ROOT': str(path), 'HFLOW_DIR': str(self.q.flow)}}

    # ---- 정리·보존 ----------------------------------------------------------

    def preserve_artifacts(self, task_id, path=None):
        """결정 문서·인계 노트·명세·상세 로그를 큐 폴더로 복사한다. 복사한 것과 건너뛴 것을 돌려준다."""
        self._task_id(task_id)
        task = self.q.task(task_id)
        if path is None:
            entry = self.find(task_id)
            path = entry['path'] if entry else None
        saved = self._saved(task_id)
        result = {'dir': str(saved), 'files': [], 'skipped': []}
        if path is None:
            return result
        base = _real(path)
        for column in ARTIFACT_COLUMNS:
            rel = task[column]
            if not rel or rel.startswith(FLOW_PREFIX):
                continue
            source = Path(path) / rel
            if column == 'spec_path' and not source.is_file():
                source = Path(path) / LOCAL_DIR / 'spec' / rel        # 원본 폴더에서 복사해 둔 명세
            real = _real(source)
            if not (real == base or real.startswith(base + os.sep)):
                result['skipped'].append({'path': rel, 'why': '작업 폴더 밖을 가리키는 링크'})
            elif not source.is_file():
                result['skipped'].append({'path': rel, 'why': '파일 없음'})
            else:
                _copy(source, saved / rel)
                result['files'].append(rel)
        if result['files']:
            self.q.note_event(task_id, 'artifacts_preserved', {'dir': 'artifacts/%s/files' % task_id, 'files': result['files']})
        return result

    def _saved(self, task_id):
        return self.q.flow / ARTIFACTS_DIR / task_id / 'files'

    def remove(self, task_id, force=False):
        """worktree를 지운다. 보존할 문서는 먼저 큐 폴더로 복사한다. 변경이 남아 있으면 `force` 없이는 거부한다.

        브랜치는 통합 브랜치에 병합됐거나 `force`일 때만 지운다.
        """
        self._task_id(task_id)
        entry = self.find(task_id)
        if entry is None:
            raise WorktreeError('NOT_FOUND', '%s의 worktree가 없다' % task_id)
        path = entry['path']
        if Path(path).is_dir():
            if not force and self._dirty(task_id, path):
                raise WorktreeError('DIRTY', '%s에 미커밋 변경이 있다. 확인한 뒤 --force로 지운다' % path)
            preserved = self.preserve_artifacts(task_id, path)
            self._run('worktree', 'remove', '--force', path)
        else:
            preserved = {'dir': str(self._saved(task_id)), 'files': [], 'skipped': []}
            self._run('worktree', 'prune')
        integration = self.integration()
        branch_deleted = False
        if entry['branch'] and gitutil.branch_exists(self.main, entry['branch']):
            if force or gitutil.is_ancestor(self.main, 'refs/heads/' + entry['branch'], 'refs/heads/' + integration):
                self._run('branch', '-D', entry['branch'])
                branch_deleted = True
        self.q.note_event(task_id, 'worktree_removed', {'path': path, 'branch': entry['branch'], 'branch_deleted': branch_deleted})
        return {'task_id': task_id, 'path': path, 'branch': entry['branch'], 'branch_deleted': branch_deleted, 'artifacts': preserved}

    def keep(self, task_id, reason=None, _entry=None):
        """조사용으로 보존한다: worktree를 `<task id>.kept-N`으로 옮기고 브랜치 이름도 바꾼다."""
        self._task_id(task_id)
        entry = _entry or self.find(task_id)
        if entry is None:
            raise WorktreeError('NOT_FOUND', '%s의 worktree가 없다' % task_id)
        self.preserve_artifacts(task_id, entry['path'])
        number = 1
        while self.path_for(task_id, number).exists() or gitutil.branch_exists(self.main, self.branch_for(task_id, number)):
            number += 1
        target, branch = self.path_for(task_id, number), self.branch_for(task_id, number)
        self._run('worktree', 'move', entry['path'], str(target))
        if entry['branch']:
            self._run('branch', '-m', entry['branch'], branch)
        self.q.note_event(task_id, 'worktree_kept', {'path': str(target), 'branch': branch, 'reason': reason})
        return {'task_id': task_id, 'path': str(target), 'branch': branch, 'reason': reason}

    # ---- 보조 ---------------------------------------------------------------

    def _dirty(self, task_id, path):
        """미커밋 변경 목록. 작업 문서(명세·결정 문서·노트·로그)가 미추적 파일로 있는 것은 변경으로 세지 않는다."""
        try:
            task = self.q.task(task_id)
        except QueueError:
            task = {}
        documents = {task.get(column) for column in ARTIFACT_COLUMNS if task.get(column)}
        return [(code, rel) for code, rel in gitutil.status_entries(path) if not (code == '??' and rel in documents)]

    @staticmethod
    def _task_id(task_id):
        if not TASK_ID.match(str(task_id)):
            raise WorktreeError('BAD_TASK_ID', '작업 id 형식이 아니다: %s' % task_id)

    def _run(self, *args):
        try:
            return gitutil.run(self.main, *args, timeout=self.timeout)
        except gitutil.GitError as exc:
            raise WorktreeError('GIT_FAILED', str(exc))


def _real(path):
    return os.path.normcase(os.path.realpath(str(path)))


def _copy(source, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(str(source), str(dest))
