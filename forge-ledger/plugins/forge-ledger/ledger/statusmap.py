"""원천 상태를 PM 도구의 상태 그룹과 라벨로 바꾼다. 이전(`migrate apply`)과 작업 명령이 함께 쓴다."""

from __future__ import annotations

from typing import Optional

# 상태 → (상태 그룹, 함께 다는 라벨). 앞의 여섯은 Work·Item, `Done`·`Active`·`폐기`는 백로그에도 쓴다.
STATUS_MAP: dict[str, tuple[str, Optional[str]]] = {
    "Planned": ("unstarted", None),
    "In Progress": ("started", None),
    "Done": ("completed", None),
    "Paused": ("unstarted", "paused"),
    "Failed": ("canceled", "failed"),
    "Skipped": ("canceled", "skipped"),
    "Active": ("backlog", None),
    "폐기": ("canceled", None),
}
