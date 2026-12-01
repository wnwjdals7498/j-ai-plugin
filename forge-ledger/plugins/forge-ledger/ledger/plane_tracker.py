"""Plane 작업 항목을 도구 중립 데이터로 변환한다."""

from __future__ import annotations

import html
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal, Optional, Protocol, cast

from ledger.adapters import (
    MIGRATION_SOURCE,
    ActiveItem,
    Blocker,
    Comment,
    ItemChange,
    ItemRef,
    ProjectInfo,
    StateKind,
    StateRef,
)

LABEL_COLOR = "#6b7280"
_BREAK_RE = re.compile(r"<br\s*/?>|</p>", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]*>")


def state_kind(group: str) -> Optional[StateKind]:
    if group == "cancelled":
        return "canceled"
    if group in ("backlog", "unstarted", "started", "completed"):
        return cast(StateKind, group)
    return None


def pick_state(states: Sequence[Mapping[str, Any]], kind: str) -> str:
    group = "cancelled" if kind == "canceled" else kind
    for state in states:
        if state.get("group") == group:
            return str(state["id"])
    raise ValueError(f"Plane에 상태 그룹이 없음: {group}")


def _lines(value: str) -> tuple[str, ...]:
    return tuple(html.unescape(_TAG_RE.sub("", _BREAK_RE.sub("\n", value))).split("\n"))


def plane_item_ref(project_id: str, item: Mapping[str, Any], code: str = "") -> ItemRef:
    return ItemRef(
        str(item["id"]),
        project_id,
        code,
        str(item.get("name", "")),
        str(item.get("state")),
        tuple(str(value) for value in item.get("assignees") or []),
        str(item.get("updated_at", "")),
        item,
    )


class PlaneWorkClient(Protocol):
    def whoami_id(self) -> str: ...
    def resolve_code(self, code: str) -> tuple[str, dict[str, Any]]: ...
    def get_item(self, project_id: str, item_id: str) -> dict[str, Any]: ...
    def list_projects(self) -> list[dict[str, Any]]: ...
    def list_items(self, project_id: str) -> list[dict[str, Any]]: ...
    def list_states(self, project_id: str) -> list[dict[str, Any]]: ...
    def list_labels(self, project_id: str) -> list[dict[str, Any]]: ...
    def create_label(self, project_id: str, name: str, color: str) -> dict[str, Any]: ...
    def update_item(self, project_id: str, item_id: str, fields: dict[str, Any]) -> dict[str, Any]: ...
    def list_comments(self, project_id: str, item_id: str) -> list[dict[str, Any]]: ...
    def create_comment(self, project_id: str, item_id: str, html: str) -> dict[str, Any]: ...


class PlaneTracker:
    display_name = "Plane"
    checks_revision = False

    def __init__(self, client: PlaneWorkClient) -> None:
        self.client = client

    def current_user_id(self) -> str:
        return self.client.whoami_id()

    def find_item(self, code: str) -> ItemRef:
        project_id, item = self.client.resolve_code(code)
        return plane_item_ref(project_id, item, code)

    def reload(self, item: ItemRef) -> ItemRef:
        return plane_item_ref(item.project_id, self.client.get_item(item.project_id, item.id), item.code)

    def find_project(self, key: str) -> Optional[ProjectInfo]:
        for project in self.client.list_projects():
            if project.get("identifier") == key:
                return ProjectInfo(str(project["id"]), str(project["identifier"]), str(project.get("name", "")))
        return None

    def list_active_items(self, project: ProjectInfo) -> list[ActiveItem]:
        items = self.client.list_items(project.id)
        states = {str(s["id"]): state_kind(str(s.get("group", ""))) for s in self.client.list_states(project.id)}
        labels = {str(label["id"]): str(label["name"]) for label in self.client.list_labels(project.id)}
        parents = {str(item.get("parent")) for item in items if item.get("parent")}
        by_source: dict[str, list[Mapping[str, Any]]] = {}
        for item in items:
            source_key = item.get("external_id")
            if item.get("external_source") == MIGRATION_SOURCE and source_key is not None:
                by_source.setdefault(str(source_key), []).append(item)
        result = []
        for item in items:
            kind = states.get(str(item.get("state")))
            if kind not in ("started", "unstarted"):
                continue
            first = next((line.strip() for line in _lines(str(item.get("description_html", ""))) if line.strip()), "")
            blockers = None
            if first.startswith("차단: "):
                found = []
                for key in first[len("차단: ") :].split(","):
                    key = key.strip()
                    matches = by_source.get(key, []) if key else []
                    found.append(Blocker(key, states.get(str(matches[0].get("state"))) if len(matches) == 1 else None))
                blockers = tuple(found)
            code = f"{project.identifier}-{item.get('sequence_id', '')}"
            result.append(
                ActiveItem(
                    plane_item_ref(project.id, item, code),
                    cast(Literal["started", "unstarted"], kind),
                    tuple(labels[str(label)] for label in item.get("labels") or [] if str(label) in labels),
                    str(item["id"]) in parents,
                    blockers,
                )
            )
        return result

    def list_comments(self, item: ItemRef) -> list[Comment]:
        return [
            Comment(
                str(c.get("id", "")),
                str(c.get("actor", "")),
                str(c.get("created_at", "")),
                _lines(str(c.get("comment_html", ""))),
            )
            for c in self.client.list_comments(item.project_id, item.id)
        ]

    def add_comment(self, item: ItemRef, lines: Sequence[str]) -> str:
        body = "".join(f"<p>{html.escape(line, quote=False)}</p>" for line in lines)
        return str(self.client.create_comment(item.project_id, item.id, body)["id"])

    def resolve_state(self, project_id: str, kind: StateKind) -> StateRef:
        return StateRef(pick_state(self.client.list_states(project_id), kind), kind)

    def apply_change(self, item: ItemRef, change: ItemChange) -> None:
        handle = cast(dict[str, Any], item.handle)
        available = self.client.list_labels(item.project_id)
        by_name = {str(label["name"]): str(label["id"]) for label in available}
        old = [str(label) for label in handle.get("labels") or []]
        remove = {by_name[name] for name in change.remove_labels if name in by_name}
        new = [label for label in old if label not in remove]
        for name in change.add_labels:
            if name not in by_name:
                by_name[name] = str(self.client.create_label(item.project_id, name, LABEL_COLOR)["id"])
            if by_name[name] not in new:
                new.append(by_name[name])
        fields: dict[str, Any] = {"state": change.state.id}
        if set(new) != set(old):
            fields["labels"] = new
        if change.assignee_ids is not None:
            fields["assignees"] = list(change.assignee_ids)
        if len(fields) > 1 or str(handle.get("state")) != change.state.id:
            self.client.update_item(item.project_id, item.id, fields)
