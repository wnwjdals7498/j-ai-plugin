"""파일 및 사용자 메모리 기록 저장 방식."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Optional, Protocol, Sequence, TYPE_CHECKING

from ledger import oscompat
from ledger.errors import SecretFound, WorkError
from ledger.facts import Fact, next_fact_id, parse_facts, upsert_fact
from ledger.history import KINDS, HistoryEntry, append_entry, empty_history, format_entry, parse_history
from ledger.profiles import Instructions, render_instruction, render_search_hint
from ledger.secrets import find_exposures

if TYPE_CHECKING:
    from ledger.settings import RepoSettings


def _line(name: str, value: Optional[str]) -> str:
    text = " ".join((value or "").splitlines()).strip()
    if not text:
        raise WorkError(f"값이 필요함: {name}")
    return text


def require_clean(*texts: str) -> None:
    found = dict.fromkeys(name for text in texts for name in find_exposures(text))
    if found:
        raise SecretFound(f"비밀값 감지: {', '.join(found)}")


class RecordStore(Protocol):
    def add_fact(self, text: str, ref: str, today: date) -> str: ...
    def add_history(self, entry: HistoryEntry) -> str: ...
    def recent_decisions(self, limit: int) -> Optional[list[str]]: ...
    def recent_facts(self, limit: int) -> Optional[list[str]]: ...
    def search_hint(self) -> Optional[str]: ...


class RepoLedgerStore:
    def __init__(self, root: Path):
        self.root = root

    def add_fact(self, text: str, ref: str, today: date) -> str:
        text = _line("내용", text)
        require_clean(text, ref)
        path = self.root / ".ledger" / "facts.md"
        facts = parse_facts(path.read_text(encoding="utf-8")) if path.exists() else []
        fact_id = next_fact_id(facts)
        upsert_fact(path, Fact(fact_id, "Active", today.isoformat(), text, ref))
        return fact_id

    def ensure_history(self) -> None:
        path = self.root / ".ledger" / "history.md"
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            oscompat.write_text_lf(path, empty_history())

    def add_history(self, entry: HistoryEntry) -> str:
        require_clean(entry.date, entry.kind, entry.ref_id, entry.projects, entry.title, entry.detail)
        append_entry(self.root / ".ledger" / "history.md", entry)
        return ""

    def recent_decisions(self, limit: int) -> Optional[list[str]]:
        path = self.root / ".ledger" / "history.md"
        entries = parse_history(path.read_text(encoding="utf-8")) if path.is_file() else []
        decisions = [entry for entry in entries if entry.kind == "decision"]
        return [
            f"- {e.ref_id} {e.title}" for e in sorted(reversed(decisions), key=lambda e: e.date, reverse=True)[:limit]
        ]

    def recent_facts(self, limit: int) -> Optional[list[str]]:
        path = self.root / ".ledger" / "facts.md"
        facts = parse_facts(path.read_text(encoding="utf-8")) if path.is_file() else []
        return [
            f"- {f.fact_id} {' '.join(f.text.splitlines())}"
            for f in sorted(reversed(facts), key=lambda f: f.created, reverse=True)[:limit]
        ]

    def search_hint(self) -> Optional[str]:
        return None


_START = "----- 기록할 내용 시작 -----"
_END = "----- 기록할 내용 끝 -----"


def _safe_field(value: str) -> None:
    if any(c in value for c in "\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029") or value in (_START, _END):
        raise ValueError("기록 필드는 한 줄이어야 함")


def _validate_body(body: str) -> None:
    if any(line.strip() in (_START, _END) for line in body.splitlines()):
        raise ValueError("본문에 기록 경계선을 사용할 수 없음")
    require_clean(body)


def record_notice(
    instructions: Instructions, kind: str, repo: str, fields: Sequence[tuple[str, str]], *, body: Optional[str] = None
) -> str:
    if body is not None:
        _validate_body(body)
    for value in (kind, repo, *(value for _, value in fields)):
        _safe_field(value)
        require_clean(value)
    return "\n".join(
        [
            "forge-ledger: 파일에 쓰지 않았다. 아직 저장되지 않은 기록이다.",
            *(render_instruction(line, kind, repo) for line in instructions.record),
            _START,
            f"종류: {kind}",
            f"저장소: {repo}",
            *(f"{key}: {value}" for key, value in fields),
            *(["본문:", body] if body is not None else []),
            _END,
        ]
    )


class AgentMemoryStore:
    def __init__(
        self, repo_name: str, instructions: Instructions, *, search_line: Optional[str] = None, decision_body: str = ""
    ):
        _safe_field(repo_name)
        require_clean(repo_name)
        self.repo_name = repo_name
        self.instructions = instructions
        _validate_body(decision_body)
        self.decision_body = decision_body
        self._search_line = search_line if search_line is not None else render_search_hint(instructions, repo_name)

    def add_fact(self, text: str, ref: str, today: date) -> str:
        _safe_field(text)
        _safe_field(ref)
        text = _line("내용", text)
        return record_notice(self.instructions, "사실", self.repo_name, [("내용", text), ("근거", ref)])

    def add_history(self, entry: HistoryEntry) -> str:
        require_clean(entry.date, entry.kind, entry.ref_id, entry.projects, entry.title, entry.detail)
        # 파일 이력과 같은 종류 및 필드 형식을 검증한다.
        try:
            format_entry(entry)
        except ValueError:
            fields = ("date", "kind", "ref_id", "projects", "title", "detail")
            field = (
                "kind"
                if entry.kind not in KINDS
                else next((name for name in fields if any(c in getattr(entry, name) for c in "|\n\r")), "entry")
            )
            raise ValueError(f"유효하지 않은 이력 필드: {field}") from None
        return record_notice(
            self.instructions,
            "이력",
            self.repo_name,
            [
                ("날짜", entry.date),
                ("종류", entry.kind),
                ("ID", entry.ref_id),
                ("프로젝트", entry.projects),
                ("제목", entry.title),
                ("상세", entry.detail),
            ],
            body=self.decision_body if entry.kind == "decision" else None,
        )

    def recent_decisions(self, limit: int) -> Optional[list[str]]:
        return None

    def recent_facts(self, limit: int) -> Optional[list[str]]:
        return None

    def search_hint(self) -> Optional[str]:
        return self._search_line


def make_record_store(settings: RepoSettings) -> RecordStore:
    if settings.storage == "agent-memory":
        return AgentMemoryStore(settings.repo.name, settings.instructions, search_line=settings.search_line)
    return RepoLedgerStore(settings.repo.root)
