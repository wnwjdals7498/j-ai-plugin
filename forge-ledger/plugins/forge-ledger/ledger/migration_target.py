from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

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
