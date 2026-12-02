from __future__ import annotations

import hashlib
import html
import json
import re
from collections.abc import Mapping
from dataclasses import replace
from typing import Any, Optional, cast

from ledger.adapters import Marker, StateKind, StateRef
from ledger.documents import PlanDoc
from ledger.migration_target import DecisionSection, DesiredItem, TargetComment, TargetItem
from ledger.plane import PlaneLike
from ledger.plane_tracker import LABEL_COLOR, pick_state
from ledger.statusmap import STATUS_MAP
from ledger.sections import split_html_headings, split_html_sections

_TAG_RE = re.compile(r"<[^>]+>")
_MARKER_ATTRIBUTE_RE = re.compile(r"""data-fl-key\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_VISIBLE_MARKER = "fl:"


def plain_text(source: str) -> str:
    return " ".join(html.unescape(_TAG_RE.sub(" ", source)).split())


def _marker_attribute(key: str) -> str:
    return f'<p data-fl-key="{html.escape(key)}"></p>'


def _visible_marker(key: str) -> str:
    return f"<p>{_VISIBLE_MARKER}{html.escape(key, quote=False)}</p>"


def _same_text(comment: Mapping[str, Any], body: str) -> bool:
    return plain_text(str(comment.get("comment_html", ""))) == plain_text(body)


def _same_marked_text(comment: Mapping[str, Any], body: str, key: str) -> bool:
    """맨 끝 표식만 제거하고 본문 전체를 비교한다."""
    actual = str(comment.get("comment_html", "")).strip()
    marker = re.search(r"<p\b[^>]*>[^<]*</p>\s*$", actual, re.IGNORECASE)
    if marker is None or key not in _marker_keys(marker.group()):
        return False
    return actual[: marker.start()].strip() == body.strip()


def _marker_keys(comment_html: str) -> set[str]:
    """댓글의 원천 키. 속성 표식과, 마지막 글 줄에 보이는 표식을 읽는다."""
    keys = {html.unescape(a or b) for a, b in _MARKER_ATTRIBUTE_RE.findall(comment_html)}
    lines = [text.strip() for text in _TAG_RE.split(comment_html) if text.strip()]
    last = html.unescape(lines[-1]) if lines else ""
    if last.startswith(_VISIBLE_MARKER):
        keys.add(last[len(_VISIBLE_MARKER) :])
    return keys


def plane_target_comment(comment: Mapping[str, Any]) -> TargetComment:
    return TargetComment(str(comment["id"]), frozenset(_marker_keys(str(comment.get("comment_html", "")))), comment)


class PlaneDecisionCodec:
    def decision_body(self, meta: str, detail: str) -> str:
        paragraphs = [meta, *(block for block in detail.replace("\r\n", "\n").split("\n\n") if block.strip())]
        return "".join(f"<p>{html.escape(p, quote=False).replace(chr(10), '<br>')}</p>" for p in paragraphs)

    def plain_text(self, source: str) -> str:
        return plain_text(source)

    def decision_sections(self, doc: PlanDoc) -> dict[str, DecisionSection]:
        headings = split_html_headings(doc.raw)
        bodies = split_html_sections(doc.raw)
        return {
            key: DecisionSection(
                self.plain_text(body),
                self.plain_text(body.split("</p>")[0]),
                " ".join(f"{headings[key]} {self.plain_text(body)}".split()),
            )
            for key, body in bodies.items()
        }


def plane_target_item(item: Mapping[str, Any]) -> TargetItem:
    source, key = item.get("external_source"), item.get("external_id")
    marker = Marker(source, key) if isinstance(source, str) and isinstance(key, str) else None
    return TargetItem(str(item["id"]), marker, bool(source or key), str(item.get("updated_at") or ""), item)


def _json_sha(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode("utf-8")).hexdigest()


class PlaneMigration(PlaneDecisionCodec):
    display_name = "Plane"

    def __init__(self, client: PlaneLike) -> None:
        self.client = client
        self._visible_only = False
        self._project_id = ""
        self._states: list[dict[str, Any]] = []
        self._label_ids: dict[str, str] = {}

    def snapshot(self, project_id: str) -> list[TargetItem]:
        self._project_id = project_id
        items = self.client.list_items(project_id)
        self._states = self.client.list_states(project_id)
        self._label_ids = {str(label["name"]): str(label["id"]) for label in self.client.list_labels(project_id)}
        return [plane_target_item(item) for item in items]

    def resolve_state(self, project_id: str, kind: StateKind) -> StateRef:
        return StateRef(pick_state(self._states, kind), kind)

    def desired(self, record: Mapping[str, Any], state: StateRef) -> DesiredItem:
        _, status_label = STATUS_MAP[record["status"]]
        description = record["description_html"]
        labels = list(record["labels"])
        blocked_by = record.get("blocked_by")
        if blocked_by:
            description = f"<p>차단: {html.escape(', '.join(blocked_by), quote=False)}</p>{description}"
            labels.append("blocked")
        if status_label:
            labels.append(status_label)
        return DesiredItem(
            record["name"],
            description,
            record["status"],
            state,
            tuple(dict.fromkeys(label for label in labels if label.strip())),
            record.get("parent", ""),
        )

    def desired_fingerprint(self, record: Mapping[str, Any], desired: DesiredItem) -> str:
        if record.get("link_to"):
            return _json_sha(record["link_to"])
        return _json_sha([desired.name, desired.body, record["status"], sorted(desired.labels), desired.parent_key])

    def stored_fingerprint(self, item: TargetItem) -> str:
        raw = cast(Mapping[str, Any], item.handle)
        labels = sorted(str(label) for label in raw.get("labels") or [])
        return _json_sha(
            [raw.get("name"), raw.get("description_html") or "", raw.get("state"), labels, raw.get("parent") or None]
        )

    def matches(self, item: TargetItem, desired: DesiredItem, parent_id: Optional[str]) -> bool:
        if (desired.parent_key and parent_id is None) or any(n not in self._label_ids for n in desired.labels):
            return False
        raw = cast(Mapping[str, Any], item.handle)
        return (
            raw.get("name") == desired.name
            and self.plain_text(raw.get("description_html") or "") == self.plain_text(desired.body)
            and raw.get("state") == desired.state.id
            and {str(i) for i in raw.get("labels") or []} == {self._label_ids[n] for n in desired.labels}
            and (raw.get("parent") or None) == parent_id
        )

    def name_matches(self, item: TargetItem, desired: DesiredItem) -> bool:
        return cast(Mapping[str, Any], item.handle).get("name") == desired.name

    def reload(self, item_id: str) -> TargetItem:
        return plane_target_item(self.client.get_item(self._project_id, item_id))

    def _labels(self, names: tuple[str, ...]) -> list[str]:
        for name in names:
            if name not in self._label_ids:
                label = self.client.create_label(self._project_id, name, LABEL_COLOR)
                self._label_ids[name] = str(label["id"])
        return [self._label_ids[name] for name in names]

    def create_item(
        self, project_id: str, desired: DesiredItem, parent_id: Optional[str], marker: Marker
    ) -> TargetItem:
        labels = self._labels(desired.labels)
        return plane_target_item(
            self.client.create_item(
                project_id,
                desired.name,
                desired.body,
                labels,
                parent=parent_id,
                state=desired.state.id,
                external_source=marker.source,
                external_id=marker.key,
            )
        )

    def update_item(self, item: TargetItem, desired: DesiredItem, parent_id: Optional[str]) -> TargetItem:
        fields = {
            "state": desired.state.id,
            "labels": self._labels(desired.labels),
            "parent": parent_id,
            "description_html": desired.body,
        }
        return plane_target_item(self.client.update_item(self._project_id, item.id, fields))

    def attach_marker(self, item: TargetItem, marker: Marker) -> TargetItem:
        return plane_target_item(
            self.client.update_item(
                self._project_id, item.id, {"external_source": marker.source, "external_id": marker.key}
            )
        )

    def with_marker(self, item: TargetItem, marker: Marker) -> TargetItem:
        return replace(item, marker=marker, marked=True)

    def list_comments(self, item_id: str) -> list[TargetComment]:
        return [plane_target_comment(c) for c in self.client.list_comments(self._project_id, item_id)]

    def comment_body(self, at: str, body: str) -> str:
        return f"<p>{at}</p>{body}"

    def comment_matches(self, comment: TargetComment, body: str, key: Optional[str]) -> bool:
        raw = cast(Mapping[str, Any], comment.handle)
        return _same_text(raw, body) if key is None else _same_marked_text(raw, body, key)

    def create_comment(self, item_id: str, body: str, key: str) -> TargetComment:
        marker = _visible_marker(key) if self._visible_only else _marker_attribute(key)
        return plane_target_comment(self.client.create_comment(self._project_id, item_id, body + marker))

    def ensure_comment_marker(self, item_id: str, comment: TargetComment, body: str, key: str) -> TargetComment:
        if key in comment.markers:
            return comment
        updated = plane_target_comment(
            self.client.update_comment(self._project_id, item_id, comment.id, body + _visible_marker(key))
        )
        if key in updated.markers:
            self._visible_only = True
        return updated
