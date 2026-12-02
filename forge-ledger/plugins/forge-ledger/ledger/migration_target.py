from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Optional, Protocol

from ledger.adapters import Marker, StateKind, StateRef

from ledger.documents import PlanDoc


@dataclass(frozen=True)
class DecisionSection:
    body_text: str
    lead_text: str
    full_text: str


class DecisionCodec(Protocol):
    def decision_body(self, meta: str, detail: str) -> str: ...
    def plain_text(self, source: str) -> str: ...
    def decision_sections(self, doc: PlanDoc) -> dict[str, DecisionSection]: ...


@dataclass(frozen=True)
class DesiredItem:
    name: str
    body: str
    status: str
    state: StateRef
    labels: tuple[str, ...]
    parent_key: str


@dataclass(frozen=True)
class TargetItem:
    id: str
    marker: Optional[Marker]
    marked: bool
    revision: str
    handle: object = field(compare=False, repr=False)


@dataclass(frozen=True)
class TargetComment:
    id: str
    markers: frozenset[str]
    handle: object = field(compare=False, repr=False)


class MigrationTarget(DecisionCodec, Protocol):
    display_name: str

    def snapshot(self, project_id: str) -> list[TargetItem]: ...
    def reload(self, item_id: str) -> TargetItem: ...
    def resolve_state(self, project_id: str, kind: StateKind) -> StateRef: ...
    def desired(self, record: Mapping[str, Any], state: StateRef) -> DesiredItem: ...
    def desired_fingerprint(self, record: Mapping[str, Any], desired: DesiredItem) -> str: ...
    def stored_fingerprint(self, item: TargetItem) -> str: ...
    def matches(self, item: TargetItem, desired: DesiredItem, parent_id: Optional[str]) -> bool: ...
    def name_matches(self, item: TargetItem, desired: DesiredItem) -> bool: ...
    def create_item(
        self, project_id: str, desired: DesiredItem, parent_id: Optional[str], marker: Marker
    ) -> TargetItem: ...
    def update_item(self, item: TargetItem, desired: DesiredItem, parent_id: Optional[str]) -> TargetItem: ...
    def attach_marker(self, item: TargetItem, marker: Marker) -> TargetItem: ...
    def with_marker(self, item: TargetItem, marker: Marker) -> TargetItem: ...
    def list_comments(self, item_id: str) -> list[TargetComment]: ...
    def comment_body(self, at: str, body: str) -> str: ...
    def comment_matches(self, comment: TargetComment, body: str, key: Optional[str]) -> bool: ...
    def create_comment(self, item_id: str, body: str, key: str) -> TargetComment: ...
    def ensure_comment_marker(self, item_id: str, comment: TargetComment, body: str, key: str) -> TargetComment: ...
