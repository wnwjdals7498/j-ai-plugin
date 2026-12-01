from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol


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
