#!/usr/bin/env python3
"""hflow 런처: 플러그인 폴더를 import 경로에 넣고 hflow.cli를 실행한다."""
import os
import sys
from pathlib import Path

if os.environ.pop('HFLOW_CWD_GUARD', None):   # bin/hflow.cmd가 자기 실행에만 켠 것이다
    os.environ.pop('NoDefaultCurrentDirectoryInExePath', None)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hflow.cli import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main())
