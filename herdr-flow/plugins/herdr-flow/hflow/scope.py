"""작업 범위(`target_scope`) glob 판정: 경로 일치, 범위 겹침, 범위 포함.

문법: `/`로 칸을 나눈다. 칸 안에서 `*`(0글자 이상), `?`(1글자), `[abc]`·`[a-z]`·`[!abc]`.
칸이 `**` 하나뿐이면 칸 0개 이상과 맞는다. 끝이 `/`면 `/**`를 붙인다. `\\`는 `/`로 바꾼다.

- `matches`·`in_scope`·`uncovered`: 경로가 범위 안인지(병합 관문의 범위 검사). 대소문자를 구분한다.
- `overlaps`: 두 범위가 같은 경로를 동시에 고를 수 있는지(READY 판정의 범위 충돌).
  판정이 애매하면 겹친다고 본다. 대소문자는 구분하지 않는다(Windows 파일시스템).
- `covers`: 안쪽 범위가 바깥 범위에 모두 들어가는지. 애매하면 들어가지 않는다고 본다.
"""
from __future__ import annotations

from functools import lru_cache

MAX_SET = 0x110000


class ScopeError(ValueError):
    pass


# ---- 정규화 ----------------------------------------------------------------

def _segments(text):
    return [part for part in text.replace('\\', '/').split('/') if part not in ('', '.')]


def normalize_path(path):
    """비교용 경로: `/` 구분, 빈 칸·`.` 제거. 상위 이동(`..`)이나 절대 경로는 거부한다."""
    text = str(path).strip()
    if not text or '\0' in text:
        raise ScopeError('빈 경로')
    if text.replace('\\', '/').startswith('/') or (len(text) > 1 and text[1] == ':'):
        raise ScopeError('절대 경로는 쓸 수 없다: ' + text)
    segs = _segments(text)
    if not segs:
        raise ScopeError('빈 경로: ' + text)
    if '..' in segs:
        raise ScopeError('`..`는 쓸 수 없다: ' + text)
    return '/'.join(segs)


def normalize_pattern(pattern):
    text = str(pattern).strip()
    trailing = text.replace('\\', '/').endswith('/')
    result = normalize_path(text)
    return result + '/**' if trailing else result


def normalize_scope(patterns):
    """범위 목록을 검사해 정규화한다(중복 제거, 순서 유지)."""
    if isinstance(patterns, str) or not isinstance(patterns, (list, tuple)):
        raise ScopeError('범위는 glob 문자열 목록이어야 한다')
    result = []
    for pattern in patterns:
        if not isinstance(pattern, str):
            raise ScopeError('범위 항목은 문자열이어야 한다: %r' % (pattern,))
        norm = normalize_pattern(pattern)
        if norm not in result:
            result.append(norm)
    if not result:
        raise ScopeError('범위가 비어 있다')
    return result


# ---- 칸(segment) 단위 글자 토큰 ---------------------------------------------
# 토큰: ('*',) | (set, negated)  — 한 글자 토큰은 (구간 목록, 부정 여부)로 통일한다.

def _one(ch):
    return (((ord(ch), ord(ch)),), False)


ANY_CHAR = ((), True)


@lru_cache(maxsize=4096)
def _tokens(seg):
    toks = []
    i = 0
    while i < len(seg):
        c = seg[i]
        if c == '*':
            while i < len(seg) and seg[i] == '*':
                i += 1
            toks.append(('*',))
        elif c == '?':
            toks.append(ANY_CHAR)
            i += 1
        elif c == '[':
            j = i + 1
            neg = False
            if j < len(seg) and seg[j] in '!^':
                neg = True
                j += 1
            start = j
            if j < len(seg) and seg[j] == ']':
                j += 1
            while j < len(seg) and seg[j] != ']':
                j += 1
            if j >= len(seg):
                toks.append(_one('['))
                i += 1
            else:
                toks.append((_ranges(seg[start:j]), neg))
                i = j + 1
        else:
            toks.append(_one(c))
            i += 1
    return tuple(toks)


def _ranges(body):
    out = []
    i = 0
    while i < len(body):
        if i + 2 < len(body) and body[i + 1] == '-':
            lo, hi = ord(body[i]), ord(body[i + 2])
            if lo <= hi:
                out.append((lo, hi))
            i += 3
        else:
            out.append((ord(body[i]), ord(body[i])))
            i += 1
    return tuple(out)


def _merge(ranges):
    merged = []
    for lo, hi in sorted(ranges):
        if merged and lo <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    return merged


def _covered(inner, outer):
    """구간 목록 inner의 모든 점이 outer 구간 합집합에 들어가는가."""
    merged = _merge(outer)
    return all(any(lo >= olo and hi <= ohi for olo, ohi in merged) for lo, hi in inner)


def _tok_has(tok, ch):
    ranges, neg = tok
    hit = any(lo <= ord(ch) <= hi for lo, hi in ranges)
    return hit != neg


def _tok_intersect(a, b):
    (ra, na), (rb, nb) = a, b
    if not na and not nb:
        return any(alo <= bhi and blo <= ahi for alo, ahi in ra for blo, bhi in rb)
    if na and nb:
        return True
    pos, neg = (rb, ra) if na else (ra, rb)
    return not _covered(pos, neg)


def _tok_subset(inner, outer):
    (ri, ni), (ro, no) = inner, outer
    if not ni and not no:
        return _covered(ri, ro)
    if not ni and no:
        return not any(ilo <= ohi and olo <= ihi for ilo, ihi in ri for olo, ohi in ro)
    if ni and no:
        return _covered(ro, ri)
    return False


# ---- 칸 단위 판정 ----------------------------------------------------------

def _seg_match(seg, text):
    toks = _tokens(seg)
    memo = {}

    def go(a, b):
        key = (a, b)
        if key in memo:
            return memo[key]
        if a == len(toks):
            result = b == len(text)
        elif toks[a] == ('*',):
            result = go(a + 1, b) or (b < len(text) and go(a, b + 1))
        else:
            result = b < len(text) and _tok_has(toks[a], text[b]) and go(a + 1, b + 1)
        memo[key] = result
        return result

    return go(0, 0)


@lru_cache(maxsize=8192)
def _seg_intersect(sa, sb):
    """두 칸 패턴이 함께 맞는 비어 있지 않은 문자열이 있는가."""
    ta, tb = _tokens(sa), _tokens(sb)
    memo = {}

    def go(i, j, used):
        key = (i, j, used)
        if key in memo:
            return memo[key]
        a = ta[i] if i < len(ta) else None
        b = tb[j] if j < len(tb) else None
        if a is None and b is None:
            result = used
        elif a == ('*',):
            result = go(i + 1, j, used) or (b is not None and go(i, j + 1, True))
        elif b == ('*',):
            result = go(i, j + 1, used) or (a is not None and go(i + 1, j, True))
        elif a is None or b is None:
            result = False
        else:
            result = _tok_intersect(a, b) and go(i + 1, j + 1, True)
        memo[key] = result
        return result

    return go(0, 0, False)


@lru_cache(maxsize=8192)
def _seg_covers(outer, inner):
    """칸 패턴 inner가 맞는 모든 문자열을 outer도 맞는가(모르면 False)."""
    to, ti = _tokens(outer), _tokens(inner)
    memo = {}

    def go(a, b):
        key = (a, b)
        if key in memo:
            return memo[key]
        if a == len(to):
            result = b == len(ti)
        elif to[a] == ('*',):
            result = go(a + 1, b) or (b < len(ti) and go(a, b + 1))
        else:
            result = (b < len(ti) and ti[b] != ('*',) and _tok_subset(ti[b], to[a]) and go(a + 1, b + 1))
        memo[key] = result
        return result

    return go(0, 0)


# ---- 경로 단위 판정 --------------------------------------------------------

def _walk(ps, qs, step):
    """`**`를 0칸 이상으로 보는 두 칸 열의 공통 탐색. step(p, q)가 칸 비교다."""
    memo = {}

    def go(i, j):
        key = (i, j)
        if key in memo:
            return memo[key]
        if i == len(ps) and j == len(qs):
            result = True
        elif i < len(ps) and ps[i] == '**':
            result = go(i + 1, j) or (j < len(qs) and go(i, j + 1))
        elif j < len(qs) and qs[j] == '**':
            result = go(i, j + 1) or (i < len(ps) and go(i + 1, j))
        else:
            result = i < len(ps) and j < len(qs) and step(ps[i], qs[j]) and go(i + 1, j + 1)
        memo[key] = result
        return result

    return go(0, 0)


def matches(pattern, path):
    """경로 하나가 패턴에 맞는가. 잘못된 경로(`..`, 절대 경로)는 맞지 않는다."""
    try:
        segs = _segments(normalize_path(path))
        pats = _segments(normalize_pattern(pattern))
    except ScopeError:
        return False
    memo = {}

    def go(i, j):
        key = (i, j)
        if key in memo:
            return memo[key]
        if i == len(pats):
            result = j == len(segs)
        elif pats[i] == '**':
            result = go(i + 1, j) or (j < len(segs) and go(i, j + 1))
        else:
            result = j < len(segs) and _seg_match(pats[i], segs[j]) and go(i + 1, j + 1)
        memo[key] = result
        return result

    return go(0, 0)


def in_scope(path, patterns):
    return any(matches(pattern, path) for pattern in patterns)


def uncovered(paths, patterns):
    """범위 밖인 경로만 골라 돌려준다(병합 관문 1단계: 비어 있으면 통과)."""
    return [path for path in paths if not in_scope(path, patterns)]


def patterns_overlap(a, b):
    pa = _segments(normalize_pattern(a).casefold())
    pb = _segments(normalize_pattern(b).casefold())
    return _walk(pa, pb, _seg_intersect)


def overlaps(scope_a, scope_b):
    """두 범위(패턴 목록)가 같은 경로를 동시에 고를 수 있는가."""
    return any(patterns_overlap(a, b) for a in scope_a for b in scope_b)


def pattern_covers(outer, inner):
    po = _segments(normalize_pattern(outer))
    pi = _segments(normalize_pattern(inner))
    memo = {}

    def go(i, j):
        key = (i, j)
        if key in memo:
            return memo[key]
        if i == len(po):
            result = j == len(pi)
        elif po[i] == '**':
            result = go(i + 1, j) or (j < len(pi) and go(i, j + 1))
        elif j < len(pi) and pi[j] == '**':
            result = False
        else:
            result = j < len(pi) and _seg_covers(po[i], pi[j]) and go(i + 1, j + 1)
        memo[key] = result
        return result

    return go(0, 0)


def covers(outer_scope, inner_scope):
    """inner_scope의 모든 패턴이 outer_scope의 어느 패턴 하나에 들어가는가."""
    return all(any(pattern_covers(o, i) for o in outer_scope) for i in inner_scope)
