"""재생용 고정 자료를 읽는 도우미."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from typing import Optional

FIXTURES = Path(__file__).parent / "fixtures" / "plane_real"


def load_snapshot(directory: Path) -> Optional[tuple[dict, dict]]:
    if not directory.is_dir():
        return None
    return (
        json.loads((directory / "snapshot.json").read_text(encoding="utf-8")),
        json.loads((directory / "expected.json").read_text(encoding="utf-8")),
    )


def require_fixture(case: unittest.TestCase, kind: str) -> tuple[dict, dict]:
    data = load_snapshot(FIXTURES)
    if data is None:
        case.skipTest("고정 자료 없음")
    assert data is not None
    if kind in data[1]["missing"]:
        case.skipTest(f"missing: {kind}")
    return data


def require_synthetic_fixture(kind: str) -> tuple[dict, dict]:
    data = load_snapshot(Path(__file__).parent / "fixtures" / "plane_synthetic")
    assert data is not None, "합성 자료 없음"
    assert data[0]["source"] == "synthetic"
    assert data[1]["counts"][kind] > 0
    return data


class ReplayPlane:
    def __init__(self, snapshot: dict) -> None:
        self.snapshot = snapshot

    def list_projects(self) -> list:
        return self.snapshot["projects"]

    def list_items(self, project_id: str) -> list:
        return self.snapshot["items"].get(project_id, [])

    def list_states(self, project_id: str) -> list:
        return self.snapshot["states"].get(project_id, [])

    def list_labels(self, project_id: str) -> list:
        return self.snapshot["labels"].get(project_id, [])

    def list_comments(self, project_id: str, item_id: str) -> list:
        return self.snapshot["comments"].get(item_id, [])

    def get_item(self, project_id: str, item_id: str) -> dict:
        return next(item for item in self.list_items(project_id) if str(item["id"]) == item_id)
