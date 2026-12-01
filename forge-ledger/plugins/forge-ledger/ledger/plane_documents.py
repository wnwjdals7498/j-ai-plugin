from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping, Optional

from ledger.check import SourceUnavailable
from ledger.documents import PlanDoc, Section, Table
from ledger.errors import AuthError, UnavailableError
from ledger.plane import PlaneLike
from ledger.sections import _H2_RE, _heading_key, _strip_tags, html_table_rows
from ledger.spec import UNIT_ITEMS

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
        str(item.get("sequence_id", "")),
        str(item.get("updated_at", "")),
        raw,
        sections,
    )


class PlaneDocuments:
    """Plane 작업 항목에서 단위 계획서 컨테이너 HTML을 읽는 UnitDocSource 구현."""

    def __init__(self, client: PlaneLike, templates: Optional[Path] = None) -> None:
        self._client = client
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
