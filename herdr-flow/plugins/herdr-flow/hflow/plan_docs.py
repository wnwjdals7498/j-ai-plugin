"""요구 문서를 구역으로 나눠 `PLAN` 작업으로 등록한다(설계서 10장 "처음 분해", 12장 1단계).

메인은 문서를 통째로 읽지 않는다. 데몬이 코드로 문서를 제목 단위 구역으로 자르고, 구역마다 `PLAN` 작업과 명세 파일을 만든다.
서브(`PLAN`)가 구역 본문을 읽고 `queue propose`로 작업 초안을 올린다. 이 모듈은 자르기와 명세 쓰기, 등록만 한다(LLM 없음).
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import re

from . import db
from .queue_ops import DAEMON, QueueError, ValidationError

INPUT_DIR = '.hflow-input'   # 명세를 두는 저장소 안 폴더. `.herdr-flow`(큐 폴더)는 서브의 읽기가 막혀 있어 쓰지 않는다
HEADING = re.compile(r'^(#{1,6})\s+(.*\S)\s*$')
FENCE = re.compile(r'^\s*(```|~~~)')
MAX_LEVEL = 4


class Section:
    def __init__(self, title, start, end, text):
        self.title, self.start, self.end, self.text = title, start, end, text   # start·end: 1부터 세는 줄 번호(양끝 포함)

    def __len__(self):
        return len(self.text)


def _headings(lines):
    found, fenced = [], False
    for index, line in enumerate(lines):
        if FENCE.match(line):
            fenced = not fenced
        elif not fenced:
            match = HEADING.match(line)
            if match:
                found.append((index, len(match.group(1)), match.group(2)))
    return found


def _cut(lines, offset, level, headings, title):
    """`level` 이하 제목으로 자른다. 머리말(첫 제목 앞)은 따로 한 구역이다."""
    marks = [(i, t) for i, lv, t in headings if lv <= level]
    sections = []
    if not marks or marks[0][0] > 0:
        end = marks[0][0] if marks else len(lines)
        if any(line.strip() for line in lines[:end]):
            sections.append(Section(title if not marks else '머리말', offset + 1, offset + end, '\n'.join(lines[:end])))
    for n, (index, name) in enumerate(marks):
        end = marks[n + 1][0] if n + 1 < len(marks) else len(lines)
        sections.append(Section(name, offset + index + 1, offset + end, '\n'.join(lines[index:end])))
    return sections


def _by_paragraphs(section, limit):
    """제목이 더 없는 큰 구역을 빈 줄에서 자른다. 빈 줄이 없거나 한 줄이 한도를 넘으면 그 자리에서 자른다."""
    raw = section.text.split('\n')
    lines, origin = [], []          # origin: 잘린 줄이 원래 몇 번째 줄(0부터)에서 왔는지
    for index, line in enumerate(raw):
        for k in range(0, max(len(line), 1), limit):
            lines.append(line[k:k + limit])
            origin.append(index)
    pieces = []
    begin = 0
    size = 0
    blank = None

    def emit(end):
        body = lines[begin:end]
        if any(x.strip() for x in body):
            pieces.append(Section('%s (%d)' % (section.title, len(pieces) + 1), section.start + origin[begin],
                                  section.start + origin[end - 1], '\n'.join(body)))

    for i, line in enumerate(lines):
        if i > begin and size + len(line) + 1 > limit:
            cut = blank + 1 if blank is not None and blank + 1 > begin else i
            emit(cut)
            begin = cut
            size = sum(len(x) + 1 for x in lines[begin:i])
            blank = max((k for k in range(begin, i) if not lines[k].strip()), default=None)
        size += len(line) + 1
        if not line.strip():
            blank = i
    emit(len(lines))
    return pieces


def split_markdown(text, limit=12000):
    """문서를 한도(글자 수) 이하의 구역 목록으로 자른다. 제목 단계가 얕은 것부터 시도하고, 그래도 크면 더 깊은 제목, 마지막에 문단."""
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    lines = text.split('\n')
    if not any(line.strip() for line in lines):
        return []
    headings = _headings(lines)
    levels = sorted({lv for _i, lv, _t in headings if lv <= MAX_LEVEL})

    def refine(sections, depth):
        result = []
        for sec in sections:
            if len(sec) <= limit:
                result.append(sec)
                continue
            deeper = [lv for lv in levels if lv > depth]
            inner = _headings(sec.text.split('\n'))
            deeper = [lv for lv in deeper if any(h[1] == lv for h in inner)]
            if deeper:
                parts = _cut(sec.text.split('\n'), sec.start - 1, deeper[0], inner, sec.title)
                if len(parts) > 1 or (parts and parts[0].start != sec.start):
                    result.extend(refine(parts, deeper[0]))
                    continue
            result.extend(_by_paragraphs(sec, limit))
        return result

    if levels:
        top = levels[0]
        return refine(_cut(lines, 0, top, headings, '문서'), top)
    return _by_paragraphs(Section('문서', 1, len(lines), text), limit)


def size_for(section):
    """구역 크기로 정하는 `size_budget`(컨텍스트 예산). 모델 성능 등급과는 무관하다."""
    chars = len(section)
    return 'S' if chars < 4000 else ('M' if chars < 9000 else 'L')


SPEC = """# {task_title}

원본 문서: `{doc}` (줄 {start}~{end}) · 구역 {index}/{total}: {title}

## 할 일
이 구역만 읽고 **작업 목록 초안**을 `queue propose`로 올린다. 직접 구현하지 않는다.
- 제안 하나는 한 세션(`size_budget`)에서 끝낼 수 있는 크기다. 크면 쪼갠다.
- 각 제안: `--spec <명세 파일>` `--scope <수정 범위 glob>` `--reason "60자 이내"` `--type` `--size` `--deps <선행 제안·작업>` `--acceptance <검증 명령>`.
- 명세 파일은 저장소 안에 새로 쓴다(커밋하지 않아도 된다). 서로 범위가 겹치지 않게 나눈다.
- 구역 밖의 일이거나 모호하면 제안 대신 `queue human`으로 결정을 요청한다.
- 끝나면 `queue finish`(`--outputs` 없이)로 보고한다.

## 구역 본문(원문)

{body}
"""


def _slug(name):
    base = re.sub(r'[^A-Za-z0-9]+', '-', Path(name).stem).strip('-').lower()
    return (base or 'doc')[:24]


def register(queue, doc_path, limit=None, priority=100):
    """문서를 읽어 구역별 `PLAN` 작업과 명세 파일을 만든다. 등록한 내용(작업 id 목록 등)을 돌려준다."""
    path = Path(doc_path)
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ValidationError('DOC_UNREADABLE', '문서를 읽을 수 없다: %s' % exc)
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        raise ValidationError('DOC_NOT_UTF8', '문서가 UTF-8이 아니다: %s' % path.name)
    limit = limit or queue.params['PLAN_SECTION_CHARS']
    sections = split_markdown(text, limit)
    if not sections:
        raise ValidationError('DOC_EMPTY', '문서가 비어 있다: %s' % path.name)
    digest = hashlib.sha1(data).hexdigest()[:6]
    slug = '%s-%s' % (_slug(path.name), digest)
    folder = Path(queue.root) / INPUT_DIR / slug
    db.ensure_dir(Path(queue.root) / INPUT_DIR)
    outputs = queue.params['OUTPUTS_DIR'].strip('/')
    folder.mkdir(parents=True, exist_ok=True)
    tasks = []
    for index, section in enumerate(sections, 1):
        spec_file = folder / ('plan-%02d.md' % index)
        title = 'PLAN %s #%d' % (slug, index)
        spec_file.write_text(SPEC.format(task_title=title, doc=path.name, start=section.start, end=section.end, index=index,
                                         total=len(sections), title=section.title, body=section.text.strip('\n')),
                             encoding='utf-8', newline='\n')
        rel = spec_file.relative_to(Path(queue.root)).as_posix()
        scope = '%s/%s/plan-%02d/**' % (outputs, slug, index) if outputs else '%s/plan-%02d/**' % (slug, index)
        task = queue.add_task(type='PLAN', spec=rel, scope=[scope], size=size_for(section), priority=priority, actor=DAEMON)
        tasks.append({'task_id': task['task_id'], 'title': section.title, 'lines': [section.start, section.end], 'size': task['size_budget']})
    queue.note_event(None, 'DOCUMENT_REGISTERED', {'doc': path.name, 'slug': slug, 'sections': len(sections),
                                                    'tasks': [t['task_id'] for t in tasks]})
    return {'doc': path.name, 'slug': slug, 'folder': str(folder), 'tasks': tasks}


__all__ = ['split_markdown', 'register', 'size_for', 'Section', 'QueueError']
