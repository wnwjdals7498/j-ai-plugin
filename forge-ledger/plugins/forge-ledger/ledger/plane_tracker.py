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
# 작업 항목 본문은 `<h2>` 틀(제목·목록·문단·표)로 쓰므로 블록 태그는 여는 곳도 닫는 곳도 줄 경계로 본다.
_BODY_BREAK_RE = re.compile(
    r"<br\s*/?>|</?(?:p|li|ul|ol|div|blockquote|pre|tr|td|th|table|thead|tbody|section|article|h[1-6])\b[^>]*>",
    re.IGNORECASE,
)
# 선행으로 읽지 않는 곳: 제목(절 이름), 코드 블록, 그리고 `차단:`으로 시작하는 코드 조각(예시 문구)
_BODY_SKIP_RE = re.compile(r"<(h[1-6]|pre)\b[^>]*>.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
_CODE_RE = re.compile(r"<code\b[^>]*>(.*?)</code\s*>", re.IGNORECASE | re.DOTALL)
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


def _drop_example_code(match: re.Match[str]) -> str:
    inner = html.unescape(_TAG_RE.sub("", match.group(1))).strip()
    # 지운 자리에 표지를 남겨, 뒤따르는 `차단:` 문구가 줄 머리로 당겨져 선행으로 읽히지 않게 한다.
    return "\u0000" if inner.startswith(_BLOCKER_PREFIX.strip()) else match.group(0)


def _body_lines(value: str) -> tuple[str, ...]:
    text = _CODE_RE.sub(_drop_example_code, _BODY_SKIP_RE.sub("\n", value))
    return tuple(html.unescape(_TAG_RE.sub("", _BODY_BREAK_RE.sub("\n", text))).split("\n"))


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
    """관계 응답 한 키의 값에서 상대 작업 항목 id를 뽑는다. 문자열 id와 객체 항목을 모두 받는다.

    객체의 `id`는 관계 행 자신의 id일 수 있으므로 상대 항목을 가리키는 `related_issue`·`issue_id`를 먼저 본다.
    """
    if not isinstance(value, list):
        return []
    found: list[str] = []
    for entry in value:
        if isinstance(entry, Mapping):
            entry = entry.get("related_issue") or entry.get("issue_id") or entry.get("id")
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


def _state_kinds(states: Sequence[Mapping[str, Any]]) -> dict[str, Optional[StateKind]]:
    return {str(s["id"]): state_kind(str(s.get("group", ""))) for s in states}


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


def _body_entries(
    keys: Sequence[str],
    by_source: Mapping[str, Sequence[Mapping[str, Any]]],
    by_code: Mapping[str, Mapping[str, Any]],
    states: Mapping[str, Optional[StateKind]],
) -> list[tuple[Optional[str], Blocker]]:
    """`차단:` 키를 항목으로 풀어 (항목 id, 선행)으로 만든다. 이전 원천 키를 먼저, 없으면 작업 코드로 찾는다.

    항목을 하나로 정하지 못하면 id는 `None`이고 상태는 알 수 없다.
    """
    found: list[tuple[Optional[str], Blocker]] = []
    for key in keys:
        matches = list(by_source.get(key, ())) if key else []
        if not matches and key in by_code:
            matches = [by_code[key]]
        if len(matches) == 1:
            found.append((str(matches[0]["id"]), Blocker(key, states.get(str(matches[0].get("state"))))))
        else:
            found.append((None, Blocker(key, None)))
    return found


def _body_blockers(
    keys: Sequence[str],
    by_source: Mapping[str, Sequence[Mapping[str, Any]]],
    by_code: Mapping[str, Mapping[str, Any]],
    states: Mapping[str, Optional[StateKind]],
) -> tuple[Blocker, ...]:
    return tuple(blocker for _, blocker in _body_entries(keys, by_source, by_code, states))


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
        # 한 번의 실행 안에서 프로젝트별 상태·이미 읽은 항목을 다시 쓴다(선행마다 같은 호출을 되풀이하지 않는다).
        self._states: dict[str, dict[str, Optional[StateKind]]] = {}
        self._items: dict[str, dict[str, Mapping[str, Any]]] = {}
        self._listed: set[str] = set()

    def _states_of(self, project_id: str) -> dict[str, Optional[StateKind]]:
        if project_id not in self._states:
            self._states[project_id] = _state_kinds(self.client.list_states(project_id))
        return self._states[project_id]

    def _all_items(self, project_id: str) -> list[Mapping[str, Any]]:
        if project_id not in self._listed:
            self._remember_items(project_id, self.client.list_items(project_id))
        return list(self._items[project_id].values())

    def _remember_items(self, project_id: str, items: Sequence[Mapping[str, Any]]) -> None:
        self._items[project_id] = {str(item["id"]): item for item in items}
        self._listed.add(project_id)

    def current_user_id(self) -> str:
        return self.client.whoami_id()

    def find_item(self, code: str) -> ItemRef:
        project_id, item = self.client.resolve_code(code)
        return plane_item_ref(project_id, item, code)

    def reload(self, item: ItemRef) -> ItemRef:
        fresh = self.client.get_item(item.project_id, item.id)
        self._items.setdefault(item.project_id, {})[item.id] = fresh
        return plane_item_ref(item.project_id, fresh, item.code)

    def find_project(self, key: str) -> Optional[ProjectInfo]:
        for project in self.client.list_projects():
            if project.get("identifier") == key:
                return ProjectInfo(str(project["id"]), str(project["identifier"]), str(project.get("name", "")))
        return None

    def list_active_items(self, project: ProjectInfo) -> list[ActiveItem]:
        items = self.client.list_items(project.id)
        states = _state_kinds(self.client.list_states(project.id))
        self._remember_items(project.id, items)
        self._states[project.id] = states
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

    def _relation_entries(self, item: ItemRef) -> list[tuple[str, Blocker]]:
        """관계 API의 `blocked_by`를 (상대 항목 id, 선행)으로. 읽지 못하면 이 실행에서는 관계를 쓰지 않는다."""
        fetch = getattr(self.client, "list_relations", None)  # 옛 가짜 객체에는 관계 조회가 없다
        if fetch is None or self._relations_unavailable:
            return []
        try:
            ids = _relation_ids(fetch(item.project_id, item.id).get("blocked_by"))
            states = self._states_of(item.project_id) if ids else {}
        except ServiceError:
            self._relations_unavailable = True
            return []
        known = self._items.setdefault(item.project_id, {})
        prefix = item.code.rpartition("-")[0]
        entries = []
        for blocker_id in ids:
            found = known.get(blocker_id)
            if found is None:
                try:
                    found = known[blocker_id] = self.client.get_item(item.project_id, blocker_id)
                except ServiceError:
                    entries.append((blocker_id, Blocker(blocker_id, None)))  # 읽지 못하면 끝나지 않은 것으로 본다
                    continue
            sequence = found.get("sequence_id")
            ref = f"{prefix}-{sequence}" if prefix and sequence else blocker_id
            entries.append((blocker_id, Blocker(ref, states.get(str(found.get("state"))))))
        return entries

    def relation_blockers(self, item: ItemRef) -> tuple[Blocker, ...]:
        return tuple(blocker for _, blocker in self._relation_entries(item))

    def item_blockers(self, item: ItemRef) -> Optional[tuple[Blocker, ...]]:
        handle = item.handle if isinstance(item.handle, Mapping) else {}
        keys = body_blocker_keys(str(handle.get("description_html", "")))
        entries: list[tuple[Optional[str], Blocker]] = []
        if keys:
            items = self._all_items(item.project_id)
            prefix = item.code.rpartition("-")[0]
            entries.extend(
                _body_entries(keys, _by_source(items), _by_code(prefix, items), self._states_of(item.project_id))
            )
        entries.extend(self._relation_entries(item))
        merged: list[Blocker] = []
        seen: set[str] = set()
        for blocker_id, blocker in entries:  # 같은 항목은 본문 키와 관계가 달라도 한 번만 센다
            if blocker_id is not None:
                if blocker_id in seen:
                    continue
                seen.add(blocker_id)
            merged.append(blocker)
        return tuple(merged) if merged else None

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
            # 읽어 둔 항목 상태가 낡았다. 이 항목을 버리고 목록은 다음에 다시 읽는다.
            self._items.get(item.project_id, {}).pop(item.id, None)
            self._listed.discard(item.project_id)
