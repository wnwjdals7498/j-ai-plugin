"""공용 보조 함수: 경로·시간·JSON·설정 폴더. herdr-crew `crew.py`에서 옮겼다."""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
import re

WINDOWS = os.name == 'nt'
TEXT = {'text': True, 'encoding': 'utf-8', 'errors': 'replace'}


def expand(value):
    return Path(os.path.expandvars(str(value))).expanduser()


def same_path(a, b):
    try:
        return os.path.normcase(os.path.realpath(expand(a))) == os.path.normcase(os.path.realpath(expand(b)))
    except (OSError, ValueError):
        return False


def process_name(value):
    name = re.split(r'[\\/]', str(value))[-1].lower()
    return name[:-4] if name.endswith('.exe') else name


def now():
    return dt.datetime.now().astimezone()


def parse_time(value):
    if value is None:
        return None
    try:
        if isinstance(value, (int, float)):
            return dt.datetime.fromtimestamp(value, dt.timezone.utc)
        result = dt.datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return result if result.tzinfo else result.astimezone()
    except (ValueError, OverflowError, OSError):
        return None


def home():
    return Path(os.environ.get('HERDR_CREW_HOME', str(Path.home() / '.config/herdr-crew'))).expanduser()

def read_json(path, default):
    try:
        with path.open(encoding='utf-8') as stream:
            return json.load(stream)
    except (OSError, ValueError):
        return default


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
