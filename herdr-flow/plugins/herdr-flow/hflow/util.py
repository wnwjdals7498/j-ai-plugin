"""공용 보조 함수: 경로·시간·JSON·설정 폴더. herdr-crew `crew.py`에서 옮겼다."""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
import re
import subprocess

from . import proc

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


def process_start(pid):
    """프로세스가 시작된 시각을 나타내는 토큰. PID는 다시 쓰이므로 죽이기 전에 이 값이 같은지 본다. 알 수 없으면 ''."""
    try:
        pid = int(pid)
        if WINDOWS:
            import ctypes
            from ctypes import wintypes
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            kernel.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
            kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
            handle = kernel.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return ''
            try:
                times = [wintypes.FILETIME() for _ in range(4)]
                if not kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
                    return ''
                return str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
            finally:
                kernel.CloseHandle(handle)
        stat = Path('/proc/%d/stat' % pid)
        if stat.exists():
            return stat.read_text(encoding='utf-8', errors='replace').rsplit(')', 1)[1].split()[19]
        out = proc.run(['ps', '-o', 'lstart=', '-p', str(pid)], capture_output=True, timeout=10, **TEXT).stdout
        return re.sub(r'\s+', '-', out.strip())
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return ''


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
