"""Plane 작업 항목을 도구 중립 데이터로 변환한다."""

from __future__ import annotations

import html
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal, Optional, Protocol, cast

from ledger.errors import ServiceError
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
# 작업 항목 본문은 `<h2>` 틀(제목·목록·문단)로 쓰므로 블록 태그가 끝나는 곳도 줄 바꿈으로 본다.
_BODY_BREAK_RE = re.compile(r"<br\s*/?>|</(?:p|h[1-6]|li|ul|ol|div|blockquote|pre|tr)>", re.IGNORECASE)
_BLOCKER_PREFIX = "차단: "
_PRIORITIES = ("urgent", "high", "medium", "low", "none")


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


def _body_lines(value: str) -> tuple[str, ...]:
    return tuple(html.unescape(_TAG_RE.sub("", _BODY_BREAK_RE.sub("\n", value))).split("\n"))


def body_blocker_keys(description_html: str) -> tuple[str, ...]:
    """본문 어느 줄이든 `차단: A, B` 줄의 키를 순서대로 모은다. 같은 키는 한 번만 담는다."""
    keys: list[str] = []
    for line in _body_lines(description_html):
        stripped = line.strip()
        if not stripped.startswith(_BLOCKER_PREFIX):
            continue
        for key in stripped[len(_BLOCKER_PREFIX) :].split(","):
            key = key.strip()
            if key not in keys:
                keys.append(key)
    return tuple(keys)


def item_priority(item: Mapping[str, Any]) -> str:
    """작업 항목의 `priority`. 값이 없거나 알 수 없으면 `none`이다."""
    value = str(item.get("priority") or "none").lower()
    return value if value in _PRIORITIES else "none"


def _relation_ids(value: object) -> list[str]:
    """관계 응답 한 키의 값에서 상대 작업 항목 id를 뽑는다. 문자열 id와 `{"id": ...}` 항목을 모두 받는다."""
    if not isinstance(value, list):
        return []
    found: list[str] = []
    for entry in value:
        if isinstance(entry, Mapping):
            entry = entry.get("id") or entry.get("issue_id") or entry.get("related_issue")
        if isinstance(entry, str) and entry and entry not in found:
            found.append(entry)
    return found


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


def _by_source(items: Sequence[Mapping[str, Any]]) -> dict[str, list[Mapping[str, Any]]]:
    found: dict[str, list[Mapping[str, Any]]] = {}
    for item in items:
        source_key = item.get("external_id")
        if item.get("external_source") == MIGRATION_SOURCE and source_key:
            found.setdefault(str(source_key), []).append(item)
    return found


def _by_code(prefix: str, items: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """`FL-12` 같은 작업 코드로 항목을 찾는 표. 프로젝트 식별자를 모르면 비어 있다."""
    if not prefix:
        return {}
    return {f"{prefix}-{item['sequence_id']}": item for item in items if item.get("sequence_id")}


def _body_blockers(
    keys: Sequence[str],
    by_source: Mapping[str, Sequence[Mapping[str, Any]]],
    by_code: Mapping[str, Mapping[str, Any]],
    states: Mapping[str, Optional[StateKind]],
) -> tuple[Blocker, ...]:
    """`차단:` 키를 항목으로 풀어 상태를 붙인다. 이전 원천 키를 먼저, 없으면 작업 코드로 찾는다."""
    found = []
    for key in keys:
        matches = list(by_source.get(key, ())) if key else []
        if not matches and key in by_code:
            matches = [by_code[key]]
        found.append(Blocker(key, states.get(str(matches[0].get("state"))) if len(matches) == 1 else None))
    return tuple(found)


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
    def list_relations(self, project_id: str, item_id: str) -> dict[str, Any]: ...
    def create_comment(self, project_id: str, item_id: str, html: str) -> dict[str, Any]: ...


class PlaneTracker:
    display_name = "Plane"
    checks_revision = False

    def __init__(self, client: PlaneWorkClient) -> None:
        self.client = client
        # 관계 API가 한 번 실패하면(404·권한 없음 등) 이 실행에서는 다시 부르지 않고 `차단:` 줄만 쓴다.
        self._relations_unavailable = False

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
        by_source = _by_source(items)
        by_code = _by_code(project.identifier, items)
        result = []
        for item in items:
            kind = states.get(str(item.get("state")))
            if kind not in ("started", "unstarted"):
                continue
            keys = body_blocker_keys(str(item.get("description_html", "")))
            blockers = _body_blockers(keys, by_source, by_code, states) if keys else None
            code = f"{project.identifier}-{item.get('sequence_id', '')}"
            result.append(
                ActiveItem(
                    plane_item_ref(project.id, item, code),
                    cast(Literal["started", "unstarted"], kind),
                    tuple(labels[str(label)] for label in item.get("labels") or [] if str(label) in labels),
                    str(item["id"]) in parents,
                    blockers,
                    item_priority(item),
                )
            )
        return result

    def relation_blockers(self, item: ItemRef) -> tuple[Blocker, ...]:
        fetch = getattr(self.client, "list_relations", None)  # 옛 가짜 객체에는 관계 조회가 없다
        if fetch is None or self._relations_unavailable:
            return ()
        try:
            ids = _relation_ids(fetch(item.project_id, item.id).get("blocked_by"))
        except ServiceError:
            self._relations_unavailable = True
            return ()
        if not ids:
            return ()
        states = {str(s["id"]): state_kind(str(s.get("group", ""))) for s in self.client.list_states(item.project_id)}
        prefix = item.code.rpartition("-")[0]
        blockers = []
        for blocker_id in ids:
            try:
                found = self.client.get_item(item.project_id, blocker_id)
            except ServiceError:
                blockers.append(Blocker(blocker_id, None))  # 상태를 읽지 못하면 끝나지 않은 것으로 본다
                continue
            sequence = found.get("sequence_id")
            ref = f"{prefix}-{sequence}" if prefix and sequence else blocker_id
            blockers.append(Blocker(ref, states.get(str(found.get("state")))))
        return tuple(blockers)

    def item_blockers(self, item: ItemRef) -> Optional[tuple[Blocker, ...]]:
        handle = item.handle if isinstance(item.handle, Mapping) else {}
        keys = body_blocker_keys(str(handle.get("description_html", "")))
        found: list[Blocker] = []
        if keys:
            states = {
                str(s["id"]): state_kind(str(s.get("group", ""))) for s in self.client.list_states(item.project_id)
            }
            items = self.client.list_items(item.project_id)
            prefix = item.code.rpartition("-")[0]
            found.extend(_body_blockers(keys, _by_source(items), _by_code(prefix, items), states))
        known = {b.ref for b in found}
        extra = [b for b in self.relation_blockers(item) if b.ref not in known]
        if not keys and not extra:
            return None
        return (*found, *extra)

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
