"""Run the unit tests on the Windows CI job, leaving out modules that cannot run on Windows."""

from __future__ import annotations

import argparse
import fnmatch
import sys
import unittest
from collections.abc import Sequence
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent

# 모듈 이름 → Windows에서 빼는 이유. 줄을 더할 때는 이유를 함께 적는다.
EXCLUDED: dict[str, str] = {
    "tests.test_baseline": (
        "동결 시험: Unix 전용 time.tzset을 부르고, 하위 프로세스 환경을 PATH·LANG·LC_*로 좁혀 SYSTEMROOT가 없다"
    ),
    "tests.test_unmatched_baseline": (
        "동결 시험(W12): YAML 큰따옴표 안에 임시 폴더 경로를 넣어 Windows 경로의 백슬래시가 이스케이프로 읽힌다"
    ),
}


def _module_names(directory: Path, package: str) -> list[str]:
    """`unittest discover -s tests -t .`가 모으는 시험 모듈 이름(패키지 안만, test*.py)."""
    names: list[str] = []
    for entry in sorted(directory.iterdir(), key=lambda path: path.name):
        if entry.is_file():
            if fnmatch.fnmatch(entry.name, "test*.py") and entry.stem.isidentifier():
                names.append(f"{package}.{entry.stem}")
        elif (entry / "__init__.py").is_file():
            names.extend(_module_names(entry, f"{package}.{entry.name}"))
    return names


def main(argv: Sequence[str], *, loader: Optional[unittest.TestLoader] = None) -> int:
    """Run every test module except EXCLUDED; return 0 when all pass."""
    argparse.ArgumentParser(description="Windows CI 단위 시험(제외 목록을 뺀 전체)").parse_args(argv)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    names = [name for name in _module_names(ROOT / "tests", "tests") if name not in EXCLUDED]
    suite = (loader or unittest.TestLoader()).loadTestsFromNames(names)
    result = unittest.TextTestRunner().run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
