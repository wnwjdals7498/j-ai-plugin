"""테스트 공용: 플러그인 폴더를 import 경로에 넣고 경로 상수를 둔다."""
from pathlib import Path
import sys

TESTS = Path(__file__).resolve().parent
PLUGIN = TESTS.parent / 'plugins' / 'herdr-flow'
if str(PLUGIN) not in sys.path:
    sys.path.insert(0, str(PLUGIN))
