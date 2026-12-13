"""테스트 공용: 플러그인 폴더를 import 경로에 넣고 경로 상수를 둔다."""
from pathlib import Path
import sys

TESTS = Path(__file__).resolve().parent
PLUGIN = TESTS.parent / 'plugins' / 'herdr-flow'
if str(PLUGIN) not in sys.path:
    sys.path.insert(0, str(PLUGIN))

from hflow import proc as spawn  # noqa: E402  시험이 프로세스를 만드는 유일한 통로(콘솔 창 방지)


def contain_children():
    """Windows: 이 시험 프로세스를 KILL_ON_JOB_CLOSE 작업 개체에 넣는다. 시험이 강제로 끝나도(종료·중단) 분리해 띄운 데몬 등
    자손이 남지 않는다. 이미 안에 있거나 Windows가 아니면 아무것도 하지 않는다. 반환: 적용했으면 True."""
    import os
    if os.name != 'nt' or os.environ.get('HFLOW_TEST_CONTAINED'):
        return False
    import ctypes
    from ctypes import wintypes

    class IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in ('ReadOperationCount', 'WriteOperationCount', 'OtherOperationCount',
                                                           'ReadTransferCount', 'WriteTransferCount', 'OtherTransferCount')]

    class BasicLimits(ctypes.Structure):
        _fields_ = [('PerProcessUserTimeLimit', ctypes.c_int64), ('PerJobUserTimeLimit', ctypes.c_int64),
                    ('LimitFlags', wintypes.DWORD), ('MinimumWorkingSetSize', ctypes.c_size_t),
                    ('MaximumWorkingSetSize', ctypes.c_size_t), ('ActiveProcessLimit', wintypes.DWORD),
                    ('Affinity', ctypes.c_size_t), ('PriorityClass', wintypes.DWORD), ('SchedulingClass', wintypes.DWORD)]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [('BasicLimitInformation', BasicLimits), ('IoInfo', IoCounters), ('ProcessMemoryLimit', ctypes.c_size_t),
                    ('JobMemoryLimit', ctypes.c_size_t), ('PeakProcessMemoryUsed', ctypes.c_size_t),
                    ('PeakJobMemoryUsed', ctypes.c_size_t)]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    kernel.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        return False
    info = ExtendedLimits()
    info.BasicLimitInformation.LimitFlags = 0x2000            # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):   # JobObjectExtendedLimitInformation
        return False
    if not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess()):
        return False
    os.environ['HFLOW_TEST_CONTAINED'] = '1'                  # 자식 시험 프로세스는 다시 만들지 않는다
    globals()['_JOB'] = job                                   # 핸들을 프로세스가 끝날 때까지 쥐고 있어야 한다
    return True


def visible_console_windows():
    """보이는 최상위 창 중 콘솔 창(전통 콘솔·Windows Terminal)의 핸들 집합."""
    import ctypes
    from ctypes import wintypes
    user = ctypes.WinDLL('user32', use_last_error=True)
    found = set()
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def each(hwnd, _):
        if user.IsWindowVisible(hwnd):
            name = ctypes.create_unicode_buffer(256)
            user.GetClassNameW(hwnd, name, 256)
            if name.value in ('ConsoleWindowClass', 'CASCADIA_HOSTING_WINDOW_CLASS'):
                found.add(hwnd)
        return True
    user.EnumWindows(callback_type(each), 0)
    return found


contain_children()
