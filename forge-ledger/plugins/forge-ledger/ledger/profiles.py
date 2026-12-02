from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any, Mapping, Optional

from . import miniyaml


def profiles_path(env: Mapping[str, str]) -> Optional[Path]:
    explicit = env.get("FORGE_LEDGER_PROFILES_FILE")
    if explicit:
        return Path(explicit)
    xdg = env.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg) / "forge-ledger" / "profiles.yml"
    home = env.get("HOME")
    if home:
        return Path(home) / ".config" / "forge-ledger" / "profiles.yml"
    return None


def read_profile_mapping(env: Mapping[str, str]) -> Optional[dict[str, Any]]:
    path = profiles_path(env)
    if path is None:
        return None
    try:
        path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ValueError("cannot inspect profile file") from exc
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("profile path is not a regular file")
            text = stream.read().decode("utf-8")
    except (OSError, UnicodeError) as exc:
        raise ValueError("cannot read profile file as UTF-8") from exc
    try:
        return miniyaml.loads(text, reject_duplicates=True)
    except miniyaml.MiniYamlError as exc:
        raise ValueError(f"invalid profile file: {exc}") from None
