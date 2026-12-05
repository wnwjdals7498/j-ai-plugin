"""운영체제 차이를 한 곳에서 알려 준다. 다른 모듈은 `from ledger import oscompat` 뒤 `oscompat.IS_NT`로 읽는다."""

from __future__ import annotations

import os

IS_NT: bool = os.name == "nt"
BINARY_FLAG: int = getattr(os, "O_BINARY", 0)
