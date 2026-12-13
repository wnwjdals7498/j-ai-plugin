#!/usr/bin/env python3
"""hflow 런처: 플러그인 폴더를 import 경로에 넣고 hflow.cli를 실행한다."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hflow.cli import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main())
