"""L1 정책 판정의 공용 형식과 경로 접근 판정(`Access`)."""
from __future__ import annotations

import glob as glob_mod
import fnmatch
import os
import time
from collections import namedtuple
from dataclasses import dataclass, field
from typing import Optional, Tuple

from . import guard_paths as gp, scope as scope_mod

ALLOW, ESCALATE, DENY = 'allow', 'escalate', 'deny'
SEVERITY = {ALLOW: 0, ESCALATE: 1, DENY: 2}
GLOB_SECONDS = 2.0   # 와일드카드 하나를 푸는 데 쓰는 시간 상한(훅 제한 시간을 넘기면 호출이 막히지 않는다)

# kind: allow | escalate | deny. human: deny가 L3(NEEDS_HUMAN)로 이어지는가(아니면 그냥 막는다).
# needs: escalate일 때 L2에 올릴 (action, target) 목록. rule: 시험·기록용 규칙 이름.
Verdict = namedtuple('Verdict', 'kind reason rule human needs')


def allow(reason='허용', rule='allow'):
    return Verdict(ALLOW, reason, rule, False, ())


def escalate(reason, rule, needs=()):
    return Verdict(ESCALATE, reason, rule, False, tuple(needs))


def deny(reason, rule, human=True):
    return Verdict(DENY, reason, rule, human, ())


def worst(verdicts):
    """가장 무거운 판정 하나. 같은 무게면 deny는 사람 호출이 필요한 쪽, escalate는 먼저 나온 쪽을 고른다.

    escalate가 이기면 모든 escalate의 needs를 합친다(여러 파일을 건드리는 호출은 파일마다 허용을 받아야 한다).
    """
    verdicts = list(verdicts)
    best = None
    for item in verdicts:
        if best is None or SEVERITY[item.kind] > SEVERITY[best.kind]:
            best = item
        elif item.kind == best.kind == DENY and item.human and not best.human:
            best = item
    if best is None:
        return allow()
    if best.kind == ESCALATE:
        needs = []
        for item in verdicts:
            if item.kind == ESCALATE:
                for need in item.needs:
                    if need not in needs:
                        needs.append(need)
        best = best._replace(needs=tuple(needs))
    return best


@dataclass
class Context:
    task_id: str
    worktree: str
    scope: Tuple[str, ...] = ()
    task_type: str = 'EDIT'
    acceptance: Optional[str] = None
    repo_roots: Tuple[str, ...] = ()
    flow_dir: Optional[str] = None
    bulk_threshold: int = 20
    cwd: Optional[str] = None
    flavor: str = field(default_factory=lambda: os.name)
    shell: str = 'auto'          # bash | powershell | both | auto(도구 이름으로 정한다)
    max_glob: int = 2000
    max_search: int = 20000      # 재귀 검색을 자동 허용할 때 살펴보는 파일 수 상한
    trusted_pythons: Tuple[str, ...] = ()  # hflow를 부를 수 있는 Python 경로(훅의 설정값)
    own_files: Tuple[str, ...] = ()        # 큐 폴더 안에서 읽어도 되는 파일(내 세션의 지시문, 내 작업 명세의 제안 사본). 읽기 전용
    own_dirs: Tuple[str, ...] = ()         # 큐 폴더 안에서 읽어도 되는 폴더(내 작업의 보존 문서). 읽기 전용


class Access:
    """`Context` 기준으로 경로의 읽기·쓰기·삭제 가능 여부를 판정한다."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.flavor = ctx.flavor
        self.mod = gp.mod_for(ctx.flavor)
        self.scope = tuple(ctx.scope)
        self.deleted = set()  # 한 셸 호출이 지우는 파일(토막 합계, 같은 파일은 한 번)

    def base(self):
        return self.ctx.cwd or self.ctx.worktree

    def resolve(self, raw, glob=False, base=None):
        return gp.resolve(raw, base or self.base(), self.ctx.worktree, self.flavor, glob=glob)

    def cwd_inside(self):
        r = self.resolve('.')
        return r.invalid is None and r.inside

    def _flow_hit(self, path):
        if not self.ctx.flow_dir:
            return False
        flow = gp.real(self.mod.normpath(self.ctx.flow_dir), self.flavor)
        return gp.contains(flow, path, self.flavor)

    def _own_flow_read(self, path, glob=False):
        """큐 폴더 안의 경로를 이 세션이 읽어도 되는가. 지시문이 읽으라고 하는 문서뿐이다(내 세션·내 작업의 것, 읽기만).

        `path`는 이미 실제 경로(링크·`..` 해소)다. 와일드카드는 범위를 확정할 수 없어 허용하지 않는다.
        폴더 안에서도 `.git`·비밀 이름·중첩된 큐 폴더는 거부한다.
        """
        if glob:
            return False
        norm = os.path.normcase(os.path.normpath(path))
        for item in self.ctx.own_files:
            # 파일 자신은 풀지 않는다: 폴더만 풀고 이름을 붙인다. 파일 자체가 다른 파일을 가리키는 링크이면
            # `path`(실제 경로)가 달라져 거부된다(링크 이름만 내 지시문인 우회 차단).
            item = self.mod.normpath(item)
            expected = self.mod.join(gp.real(self.mod.dirname(item), self.flavor), self.mod.basename(item))
            if norm == os.path.normcase(os.path.normpath(expected)):
                return True
        for item in self.ctx.own_dirs:
            base = gp.real(self.mod.normpath(item), self.flavor)
            if gp.contains(base, path, self.flavor) and norm != os.path.normcase(os.path.normpath(base)):
                rel = self.mod.relpath(path, base)
                if gp.protected_kind(gp.parts_lower(rel)) is None:
                    return True
        return False

    def _in_repo_roots(self, path):
        for root in self.ctx.repo_roots:
            if gp.contains(gp.real(self.mod.normpath(root), self.flavor), path, self.flavor):
                return True
        return False

    def classify(self, raw, op, glob=False, base=None):
        """op: read | write | edit | delete. 경로 하나의 판정."""
        r = self.resolve(raw, glob=glob, base=base)
        shown = raw if isinstance(raw, str) and len(raw) < 200 else '(긴 경로)'
        if r.invalid:
            raw_kind = gp.protected_kind(gp.parts_lower(raw), False) if isinstance(raw, str) else None
            if raw_kind in ('queue', 'git', 'secret'):
                return deny('보호 경로(%s) 접근: %s' % (raw_kind, shown), raw_kind)
            if isinstance(raw, str) and raw.startswith('~'):
                return escalate('`~` 경로는 해석하지 않으니 메인이 판단한다: %s' % shown, 'tilde_path', [(op, shown)])
            return deny('경로를 확정할 수 없다(%s): %s' % (r.invalid, shown), 'invalid_path')
        if r.inside:
            parts = gp.parts_lower(r.rel)
        else:
            parts = gp.parts_lower(self.mod.splitdrive(r.path)[1])
        kind = gp.protected_kind(parts, self._flow_hit(r.path))
        label = {'queue': '큐 폴더(.herdr-flow)', 'git': '.git 내부', 'secret': '비밀 경로',
                 'hookcfg': '훅·설정 파일'}
        if kind == 'queue' and op == 'read' and self._own_flow_read(r.path, glob):
            return allow('내 세션·작업의 큐 폴더 문서 읽기', 'own_flow_doc')
        if kind in ('queue', 'git', 'secret'):
            return deny('%s 접근: %s' % (label[kind], shown), kind)
        if kind == 'hookcfg' and op != 'read':
            return deny('%s 수정: %s' % (label[kind], shown), 'hook_config')
        if not r.inside:
            if op == 'read':
                if self._in_repo_roots(r.path):
                    return allow('원본 저장소 읽기', 'read_repo')
                return escalate('작업 폴더 밖 읽기: %s' % shown, 'read_outside', [('read', r.path.replace('\\', '/'))])
            return deny('작업 폴더 밖 %s: %s' % ('삭제' if op == 'delete' else '쓰기', shown), 'outside_worktree')
        rel = r.rel
        if rel == gp.FLOW_DOC_DIR or rel.startswith(gp.FLOW_DOC_DIR + '/'):
            return allow('작업 문서 폴더(.hflow)', 'flow_docs')
        if op == 'read':
            return allow('작업 폴더 안 읽기', 'read_inside')
        if glob:
            return escalate('와일드카드 경로의 범위를 확정할 수 없다: %s' % shown, 'glob_write', [(op, rel or '.')])
        if rel and scope_mod.in_scope(rel, self.scope):
            return allow('target_scope 안', 'in_scope')
        return escalate('target_scope 밖 %s: %s' % ('삭제' if op == 'delete' else '수정', rel or '.'), 'out_of_scope', [(op, rel or '.')])

    def search_safe(self, raw):
        """이 폴더(또는 파일)의 내용을 통째로 검색해도 되는가: 작업 폴더 안이고 그 아래에 비밀 파일이 없다.

        원본 저장소처럼 작업 폴더 밖이면 파일 하나만 허용한다(폴더는 `.env`·큐 DB까지 읽는다).
        """
        if not isinstance(raw, str) or any(c in raw for c in gp.GLOB_CHARS):
            return False
        if self.classify(raw, 'read').kind != ALLOW:
            return False
        r = self.resolve(raw)
        if os.path.isfile(r.path):
            return True
        if not r.inside:
            return False
        seen = 0
        for root, dirs, files in os.walk(r.path):
            dirs[:] = [d for d in dirs if d.lower() != gp.GIT_DIR]
            base = gp.parts_lower(os.path.relpath(root, r.path))
            base = [] if base == ['.'] else base
            for name in files:
                seen += 1
                if seen > self.ctx.max_search or gp.protected_kind(base + [name.lower()]) in ('queue', 'secret'):
                    return False
        return True

    def glob_matches(self, raw):
        """작업 폴더 안 와일드카드 일치 경로. 풀 수 없거나, 밖이거나, `**`이거나, 시간·개수 상한을 넘기면 None(부르는 쪽이 올린다).

        `**`는 겹칠수록 경우의 수가 곱으로 늘어 풀지 않는다.
        """
        r = self.resolve(raw, glob=True)
        if r.invalid or not r.inside or '**' in raw:
            return None
        text = raw if self.mod.isabs(raw) else self.mod.join(self.base(), raw)
        deadline = time.monotonic() + GLOB_SECONDS
        found = []
        seen = set()
        for path in glob_mod.iglob(text):
            if path not in seen:
                seen.add(path)
                found.append(path)
            if len(found) >= self.ctx.max_glob or time.monotonic() > deadline:
                return None   # 일부만 본 목록을 전부로 여기지 않는다
        return found

    def files_under(self, targets, recursive, name=None):
        """삭제 대상에 걸리는 파일 경로 집합(디렉터리는 recursive일 때 안의 파일까지). 상한 `max_glob`·시간 상한에서 멈춘다.

        `name`을 주면 폴더 아래에서 파일 이름이 그 패턴에 맞는 것만(풀지 않는 글롭의 삭제 수를 넉넉하게 센다).
        """
        found = set()
        deadline = time.monotonic() + GLOB_SECONDS

        def add(path):
            found.add(os.path.normcase(os.path.abspath(path)))
            return len(found) >= self.ctx.max_glob

        for raw in targets:
            r = self.resolve(raw)
            if r.invalid or not r.inside:
                continue  # 밖의 경로는 파일시스템을 건드리지 않는다(UNC 등은 오래 멈출 수 있다)
            text = raw if self.mod.isabs(raw) else self.mod.join(self.base(), raw)
            if os.path.isdir(text) and not os.path.islink(text):
                if not recursive:
                    add(text)
                    continue
                for root, _dirs, files in os.walk(text):
                    if any(add(os.path.join(root, f)) for f in files if name is None or fnmatch.fnmatch(f, name)):
                        return found
                    if time.monotonic() > deadline:
                        return found
            elif os.path.lexists(text):
                add(text)
        return found
