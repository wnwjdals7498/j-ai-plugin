from __future__ import annotations

import os
import sys
import tempfile
import uuid
from pathlib import Path

_PLUGIN_ROOT = str(Path(__file__).resolve().parent.parent / "plugins" / "forge-ledger")
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)

os.environ["FORGE_LEDGER_PROFILES_FILE"] = str(
    Path(tempfile.gettempdir()) / f"forge-ledger-{uuid.uuid4().hex}" / "profiles.yml"
)
