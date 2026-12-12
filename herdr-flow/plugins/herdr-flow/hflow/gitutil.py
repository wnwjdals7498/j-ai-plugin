"""git 실행 보조(worktree·병합 관문 공용). 표준 라이브러리만 쓴다.

모든 호출은 대화형 입력·편집기·서명을 끄고, 상위 훅이 물려준 `GIT_DIR` 류 환경 변수를 지운 환경에서 돈다.
경로 목록은 항상 `-z`로 받아 한글·공백·따옴표가 든 이름도 그대로 다룬다.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

from .util import TEXT

STRIP_ENV = ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY', 'GIT_COMMON_DIR', 'GIT_PREFIX')
IDENT = ('user.name=hflow', 'user.email=hflow@localhost')
BRANCH_PREFIX = 'hflow/'


class GitError(Exception):
    def __init__(self, args, returncode, stderr):
        self.args_list = list(args)
        self.returncode = returncode
        self.stderr = (stderr or '').strip()
        super().__init__('git %s 실패(%s): %s' % (' '.join(self.args_list[:3]), returncode, self.stderr[:300]))


def git_binary():
    return shutil.which('git') or 'git'


def _env(extra=None):
    env = {k: v for k, v in os.environ.items() if k not in STRIP_ENV}
    env.update({'GIT_TERMINAL_PROMPT': '0', 'GIT_EDITOR': 'true', 'GIT_SEQUENCE_EDITOR': 'true', 'LC_ALL': 'C',
                'GIT_OPTIONAL_LOCKS': '0'})
    env.update(extra or {})
    return env


def run(cwd, *args, check=True, timeout=120, config=(), input=None, env=None):
    """`git -C <cwd> [-c k=v ...] <args>`를 실행해 CompletedProcess를 돌려준다. `check`면 실패 시 GitError."""
    cmd = [git_binary()]
    for item in config:
        cmd += ['-c', item]
    cmd += ['-C', str(cwd)] + [str(a) for a in args]
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=timeout, env=_env(env), input=input, **TEXT)
    except subprocess.TimeoutExpired:
        raise GitError(args, 'timeout', '%d초 안에 끝나지 않았다' % timeout)
    except OSError as exc:
        raise GitError(args, 'os', str(exc))
    if check and result.returncode != 0:
        raise GitError(args, result.returncode, result.stderr or result.stdout)
    return result


def out(cwd, *args, **kwargs):
    return run(cwd, *args, **kwargs).stdout.strip()


def nul_list(text):
    return [item for item in text.split('\0') if item]


# ---- 저장소·worktree ---------------------------------------------------------

def worktrees(cwd, timeout=60):
    """`git worktree list --porcelain`을 해석한다. 첫 항목이 원본(main) worktree다."""
    entries, current = [], None
    for raw in run(cwd, 'worktree', 'list', '--porcelain', timeout=timeout).stdout.splitlines():
        if not raw.strip():
            current = None
            continue
        key, _, value = raw.partition(' ')
        if key == 'worktree':
            current = {'path': Path(value), 'head': None, 'branch': None, 'bare': False, 'detached': False,
                       'prunable': False, 'locked': False}
            entries.append(current)
        elif current is not None:
            if key == 'HEAD':
                current['head'] = value
            elif key == 'branch':
                current['branch'] = value[len('refs/heads/'):] if value.startswith('refs/heads/') else value
            elif key in ('bare', 'detached', 'prunable', 'locked'):
                current[key] = True
    return entries


def main_worktree(cwd, timeout=60):
    entries = worktrees(cwd, timeout)
    if not entries:
        raise GitError(['worktree', 'list'], 1, 'worktree 목록이 비었다')
    return entries[0]['path']


def rev(cwd, ref):
    """ref가 가리키는 커밋 해시. 없으면 None."""
    result = run(cwd, 'rev-parse', '--verify', '--quiet', ref + '^{commit}', check=False)
    return result.stdout.strip() if result.returncode == 0 and result.stdout.strip() else None


def branch_exists(cwd, branch):
    return rev(cwd, 'refs/heads/' + branch) is not None


def checked_out(cwd, branch):
    """브랜치가 체크아웃된 worktree 경로. 어디에도 없으면 None."""
    for entry in worktrees(cwd):
        if entry['branch'] == branch:
            return entry['path']
    return None


def current_branch(cwd):
    result = run(cwd, 'symbolic-ref', '--quiet', '--short', 'HEAD', check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def is_ancestor(cwd, ancestor, descendant):
    return run(cwd, 'merge-base', '--is-ancestor', ancestor, descendant, check=False).returncode == 0


def merge_base(cwd, a, b):
    return out(cwd, 'merge-base', a, b)


def git_dir(cwd):
    return Path(out(cwd, 'rev-parse', '--absolute-git-dir'))


def busy_operation(cwd):
    """병합·rebase·cherry-pick 같은 작업이 도중에 멈춰 있으면 그 이름, 아니면 None."""
    gdir = git_dir(cwd)
    for name, label in (('MERGE_HEAD', 'merge'), ('CHERRY_PICK_HEAD', 'cherry-pick'), ('REVERT_HEAD', 'revert'),
                        ('rebase-merge', 'rebase'), ('rebase-apply', 'rebase'), ('BISECT_LOG', 'bisect')):
        if (gdir / name).exists():
            return label
    return None


def ident_config(cwd):
    """커밋·rebase에 쓸 작성자가 없으면 임시 작성자를 -c로 넘길 설정을 돌려준다."""
    have_name = run(cwd, 'config', '--get', 'user.name', check=False).stdout.strip()
    have_mail = run(cwd, 'config', '--get', 'user.email', check=False).stdout.strip()
    return () if have_name and have_mail else IDENT


# ---- 변경 목록 -----------------------------------------------------------------

def status_entries(cwd):
    """미커밋 변경과 미추적 파일: [(코드, 경로)]. 이름 바꿈은 옛 경로·새 경로를 따로 낸다. 무시된 파일은 뺀다."""
    text = run(cwd, 'status', '--porcelain=v1', '-z', '--no-renames', '--untracked-files=all').stdout
    result = []
    for item in nul_list(text):
        if len(item) > 3 and item[2] == ' ':
            result.append((item[:2], item[3:]))
    return result


def diff_paths(cwd, a, b):
    """`a`와 `b` 사이에서 달라진 경로 집합(이름 바꿈은 옛 경로·새 경로 모두, 삭제 포함)."""
    return set(nul_list(run(cwd, 'diff', '--name-only', '-z', '--no-renames', '--no-ext-diff', a, b).stdout))


def history_paths(cwd, base, head):
    """`base..head`의 모든 커밋이 건드린 경로의 합집합(중간에 건드렸다 되돌린 것도 포함, 병합 커밋은 부모마다)."""
    text = run(cwd, 'log', '-m', '--name-only', '--format=', '-z', '--no-renames', '--no-ext-diff', '%s..%s' % (base, head)).stdout
    return set(nul_list(text))


def clear_index_flags(cwd):
    """`assume-unchanged`·`skip-worktree`로 숨긴 변경을 드러낸다. 풀어 준 경로 목록을 돌려준다."""
    flagged = []
    for item in nul_list(run(cwd, 'ls-files', '-v', '-z').stdout):
        if len(item) > 2 and item[0] in 'hSs':
            flagged.append(item[2:])
    if flagged:
        run(cwd, 'update-index', '--no-assume-unchanged', '--no-skip-worktree', '-z', '--stdin', input='\0'.join(flagged) + '\0')
    return flagged


def ignored_existing(cwd, paths, chunk=200):
    """`paths` 중 무시 규칙에 걸려 이미 존재하는 미추적 파일(덮어쓰면 사용자 파일이 사라진다)."""
    found = []
    items = sorted(paths)
    for start in range(0, len(items), chunk):
        part = items[start:start + chunk]
        text = run(cwd, '--literal-pathspecs', 'ls-files', '--others', '--ignored', '--exclude-standard', '-z', '--', *part).stdout
        found.extend(nul_list(text))
    return found
