from __future__ import annotations

import html
import re

from ledger.documents import PlanDoc
from ledger.migration_target import DecisionSection
from ledger.sections import split_html_headings, split_html_sections

_TAG_RE = re.compile(r"<[^>]+>")


class PlaneDecisionCodec:
    def decision_body(self, meta: str, detail: str) -> str:
        paragraphs = [meta, *(block for block in detail.replace("\r\n", "\n").split("\n\n") if block.strip())]
        return "".join(f"<p>{html.escape(p, quote=False).replace(chr(10), '<br>')}</p>" for p in paragraphs)

    def plain_text(self, source: str) -> str:
        return " ".join(html.unescape(_TAG_RE.sub(" ", source)).split())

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
