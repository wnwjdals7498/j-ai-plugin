from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ledger.adapters import ProjectInfo

from ledger.check import SourceUnavailable
from ledger.documents import PlanDoc, Section, Table
from ledger.errors import AuthError, UnavailableError
from ledger.plane import PlaneError, PlaneLike
from ledger.sections import (
    _H2_RE,
    _heading_key,
    _strip_tags,
    append_html_section,
    html_table_rows,
    replace_html_section,
)
from ledger.spec import TEMPLATE_FOR, UNIT_ITEMS

# 키 길이 12는 flows.py의 유지보수 키 제한 _MAX_KEY_LEN과 같다.
_KEY_RE = re.compile(r"[A-Z0-9]{1,12}")
_PLAN_LABEL_NAME = "계획서"
_PLAN_LABEL_COLOR = "#6b7280"
_PLAN_MODULE_NAME = "계획서"
_PROTO_CYCLE_NAME = "프로토타입"
# Plane v1.5.0 apps/api/plane/db/models/project.py:145 FORBIDDEN_IDENTIFIER_CHARS_PATTERN
# (검사: apps/api/plane/api/serializers/project.py:111). 이름에 하나라도 있으면 HTTP 400.
_PLANE_FORBIDDEN_CHARS_RE = re.compile(r"[&+,:;$^}{*=?@#|'<>.()%!-]")

_TABLE_RE = re.compile(r"<table(?:\s[^>]*)?>(.*?)</table>", re.IGNORECASE | re.DOTALL)
_TR_RE = re.compile(r"<tr(?:\s[^>]*)?>(.*?)</tr>", re.IGNORECASE | re.DOTALL)
_TH_RE = re.compile(r"<th(?:\s[^>]*)?>(.*?)</th>", re.IGNORECASE | re.DOTALL)
_LI_RE = re.compile(r"<li(?:\s[^>]*)?>(.*?)</li>", re.IGNORECASE | re.DOTALL)


def parse_section(key: Optional[str], heading: str, source: str) -> Section:
    blocks = [match.group(1) for match in _TABLE_RE.finditer(source)] or [source]
    tables = []
    for block in blocks:
        header = None
        for row in _TR_RE.finditer(block):
            cells = tuple(_strip_tags(cell.group(1)) for cell in _TH_RE.finditer(row.group(1)))
            if cells:
                header = cells
                break
        tables.append(Table(header, tuple(tuple(row) for row in html_table_rows(block))))
    return Section(
        key,
        heading,
        source,
        _strip_tags(source),
        tuple(tables),
        tuple(tuple(row) for row in html_table_rows(source)),
        tuple(_strip_tags(match.group(1)) for match in _LI_RE.finditer(source)),
    )


def plane_doc(project_id: str, item: Mapping[str, Any]) -> PlanDoc:
    html = item.get("description_html")
    raw = html if isinstance(html, str) else ""
    headings = list(_H2_RE.finditer(raw))
    sections = tuple(
        parse_section(
            _heading_key(match.group(1), is_html=True),
            _strip_tags(match.group(1)),
            raw[match.end() : headings[i + 1].start() if i + 1 < len(headings) else len(raw)],
        )
        for i, match in enumerate(headings)
    )
    return PlanDoc(
        str(item.get("id", "")),
        project_id,
        str(item.get("sequence_id") or ""),
        str(item.get("updated_at") or ""),
        raw,
        sections,
    )


class PlaneDocuments:
    """Plane 작업 항목에서 단위 계획서 컨테이너 HTML을 읽는 UnitDocSource 구현."""

    display_name = "Plane"

    def __init__(self, client: PlaneLike, templates: Optional[Path] = None) -> None:
        self._client = client
        self._templates = templates
        self._scaffold: dict[str, str] = {}
        self._project_ids: Optional[dict[str, str]] = None
        self._item_ids: dict[str, dict[str, str]] = {}

    def _resolve_project_id(self, project_key: str) -> Optional[str]:
        if self._project_ids is None:
            projects = self._client.list_projects()
            self._project_ids = {
                str(p["identifier"]): str(p["id"]) for p in projects if p.get("identifier") and p.get("id")
            }
        return self._project_ids.get(project_key)

    def _resolve_item_id(self, project_id: str, item_name: str) -> Optional[str]:
        if project_id not in self._item_ids:
            items = self._client.list_items(project_id)
            self._item_ids[project_id] = {
                str(it["name"]): str(it["id"]) for it in items if it.get("name") and it.get("id")
            }
        return self._item_ids[project_id].get(item_name)

    def list_project_infos(self) -> list[ProjectInfo]:
        return [
            ProjectInfo(str(p.get("id", "")), str(p["identifier"]), str(p.get("name", "")))
            for p in self._client.list_projects()
            if p.get("identifier")
        ]

    def normalize_title(self, text: str) -> str:
        return plane_project_name(text)

    def valid_key(self, key: str) -> bool:
        return _KEY_RE.fullmatch(key) is not None

    def check_scaffold(self, containers: Sequence[str]) -> None:
        if self._templates is None:
            raise OSError("템플릿 경로 없음")
        self._scaffold = {
            c: (self._templates / "plane" / TEMPLATE_FOR[c]).read_text(encoding="utf-8") for c in containers
        }

    def create_project(self, title: str, key: str) -> ProjectInfo:
        project = self._client.create_project(title, key)
        return ProjectInfo(str(project["id"]), key, title)

    def delete_project(self, project_id: str) -> None:
        self._client.delete_project(project_id)

    def create_plan_scaffold(
        self, project_id: str, containers: Sequence[str], *, start_cycle: bool
    ) -> dict[str, PlanDoc]:
        label = self._client.create_label(project_id, _PLAN_LABEL_NAME, _PLAN_LABEL_COLOR)
        module = self._client.create_module(project_id, _PLAN_MODULE_NAME)
        docs = {
            c: plane_doc(
                project_id, self._client.create_item(project_id, UNIT_ITEMS[c], self._scaffold[c], [str(label["id"])])
            )
            for c in containers
        }
        self._client.add_to_module(project_id, str(module["id"]), [doc.item_id for doc in docs.values()])
        if start_cycle:
            self._client.create_cycle(project_id, _PROTO_CYCLE_NAME)
        return docs

    def require_container(self, project_key: str, container: str) -> PlanDoc:
        from ledger.flows import FlowError

        project = next((p for p in self._client.list_projects() if p.get("identifier") == project_key), None)
        if project is None:
            raise FlowError(f"Plane 프로젝트 없음: {project_key}")
        project_id = str(project["id"])
        name = UNIT_ITEMS[container]
        item = next((it for it in self._client.list_items(project_id) if it.get("name") == name), None)
        if item is None:
            raise FlowError(f"계획서 항목 없음: {name}")
        item = self._client.get_item(project_id, str(item["id"]))
        return plane_doc(project_id, {**item, "description_html": str(item.get("description_html", ""))})

    def _update(self, doc: PlanDoc, html: str) -> PlanDoc:
        item = self._client.update_item_description(doc.project_id, doc.item_id, html, expected_updated_at=doc.revision)
        if not item.get("updated_at"):
            raise PlaneError("Plane 응답에 수정 시각이 없음")
        return plane_doc(
            doc.project_id,
            {
                **item,
                "id": item.get("id", doc.item_id),
                "sequence_id": item.get("sequence_id", doc.number),
                "description_html": item.get("description_html") or html,
            },
        )

    def replace_section(self, doc: PlanDoc, key: str, source: str) -> PlanDoc:
        return self._update(doc, replace_html_section(doc.raw, key, source))

    def append_section(self, doc: PlanDoc, heading: str, source: str) -> PlanDoc:
        return self._update(doc, append_html_section(doc.raw, heading, source))

    def history_ref(self, project_key: str, doc: PlanDoc) -> str:
        if not doc.number or not doc.revision:
            raise PlaneError("Plane 응답에 이력 참조 정보가 없음")
        return f"plane:{project_key}-{doc.number}@{doc.revision}"

    def get_container(self, project_key: str, container: str) -> Optional[PlanDoc]:
        item_name = UNIT_ITEMS.get(container)
        if item_name is None:
            return None
        try:
            project_id = self._resolve_project_id(project_key)
            if project_id is None:
                return None
            item_id = self._resolve_item_id(project_id, item_name)
            if item_id is None:
                return None
            item = self._client.get_item(project_id, item_id)
        except AuthError as exc:
            raise SourceUnavailable(str(exc), kind="auth") from exc
        except UnavailableError as exc:
            raise SourceUnavailable(str(exc), kind="unavailable") from exc
        return plane_doc(project_id, item)


def plane_project_name(text: str) -> str:
    """Plane 프로젝트 이름에 쓸 수 없는 문자를 공백으로 바꾸고 공백을 정리한다."""
    replaced = _PLANE_FORBIDDEN_CHARS_RE.sub(" ", text)
    return re.sub(r"\s+", " ", replaced).strip()
