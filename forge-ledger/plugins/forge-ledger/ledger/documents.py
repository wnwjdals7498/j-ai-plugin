from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol, Sequence

from ledger.adapters import ProjectInfo


@dataclass(frozen=True)
class Table:
    header: Optional[tuple[str, ...]]
    rows: tuple[tuple[str, ...], ...]


@dataclass(frozen=True)
class Section:
    key: Optional[str]
    heading: str
    source: str
    text: str
    tables: tuple[Table, ...]
    rows: tuple[tuple[str, ...], ...]
    list_items: tuple[str, ...]


@dataclass(frozen=True)
class PlanDoc:
    item_id: str
    project_id: str
    number: str
    revision: str
    raw: str
    sections: tuple[Section, ...]

    def section(self, key: str) -> Optional[Section]:
        return next((section for section in reversed(self.sections) if section.key == key), None)


class UnitDocSource(Protocol):
    def get_container(self, project_key: str, container: str) -> Optional[PlanDoc]: ...


class DocumentStore(UnitDocSource, Protocol):
    display_name: str

    def require_container(self, project_key: str, container: str) -> PlanDoc: ...
    def replace_section(self, doc: PlanDoc, key: str, source: str) -> PlanDoc: ...
    def append_section(self, doc: PlanDoc, heading: str, source: str) -> PlanDoc: ...
    def history_ref(self, project_key: str, doc: PlanDoc) -> str: ...


class PlanAdmin(Protocol):
    def list_project_infos(self) -> list[ProjectInfo]: ...
    def normalize_title(self, text: str) -> str: ...
    def valid_key(self, key: str) -> bool: ...
    def check_scaffold(self, containers: Sequence[str]) -> None: ...
    def create_project(self, title: str, key: str) -> ProjectInfo: ...
    def delete_project(self, project_id: str) -> None: ...
    def create_plan_scaffold(
        self, project_id: str, containers: Sequence[str], *, start_cycle: bool
    ) -> dict[str, PlanDoc]: ...


class PlanStore(DocumentStore, PlanAdmin, Protocol): ...
