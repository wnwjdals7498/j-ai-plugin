"""Windows 본인 전용 DACL(D93). advapi32를 ctypes로 부르고, `icacls`는 쓰지 않는다.

상속을 끊은(protected) DACL에 현재 사용자 SID 한 항목만 전체 권한을 준다. 폴더는 새 파일·하위 폴더가 물려받는다.
SID는 현재 프로세스 토큰에서 얻는다. Windows가 아니면 세 함수 모두 `OSError("Windows 전용")`을 낸다.
"""

from __future__ import annotations

import sys

FOLDER_SDDL = "D:P(A;OICI;FA;;;{sid})"
FILE_SDDL = "D:P(A;;FA;;;{sid})"
_NOT_WINDOWS = "Windows 전용"

if sys.platform == "win32":  # pragma: no cover - Windows 전용(GitHub Actions)
    import ctypes
    from ctypes import wintypes

    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _TOKEN_QUERY = 0x0008
    _TOKEN_USER_CLASS = 1  # TOKEN_INFORMATION_CLASS.TokenUser
    _SE_FILE_OBJECT = 1
    _DACL_SECURITY_INFORMATION = 0x00000004
    _PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
    _SDDL_REVISION_1 = 1
    _SE_DACL_PROTECTED = 0x1000
    _ACCESS_ALLOWED_ACE_TYPE = 0
    _ACL_SIZE_INFORMATION_CLASS = 2  # ACL_INFORMATION_CLASS.AclSizeInformation
    _ACE_SID_OFFSET = 8  # ACCESS_ALLOWED_ACE: ACE_HEADER(4) + ACCESS_MASK(4) 뒤가 SID

    class _SidAndAttributes(ctypes.Structure):
        _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]

    class _AclSizeInformation(ctypes.Structure):
        _fields_ = [
            ("AceCount", wintypes.DWORD),
            ("AclBytesInUse", wintypes.DWORD),
            ("AclBytesFree", wintypes.DWORD),
        ]

    class _AceHeader(ctypes.Structure):
        _fields_ = [("AceType", ctypes.c_ubyte), ("AceFlags", ctypes.c_ubyte), ("AceSize", wintypes.WORD)]

    _kernel32.GetCurrentProcess.argtypes = []
    _kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p
    _advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    _advapi32.OpenProcessToken.restype = wintypes.BOOL
    _advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _advapi32.GetTokenInformation.restype = wintypes.BOOL
    _advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    _advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
    _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.ULONG),
    ]
    _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    _advapi32.GetSecurityDescriptorDacl.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.BOOL),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.BOOL),
    ]
    _advapi32.GetSecurityDescriptorDacl.restype = wintypes.BOOL
    _advapi32.GetSecurityDescriptorControl.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.WORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    _advapi32.GetSecurityDescriptorControl.restype = wintypes.BOOL
    _advapi32.SetNamedSecurityInfoW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.c_int,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    _advapi32.SetNamedSecurityInfoW.restype = wintypes.DWORD
    _advapi32.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.c_int,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD
    _advapi32.GetAclInformation.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.c_int]
    _advapi32.GetAclInformation.restype = wintypes.BOOL
    _advapi32.GetAce.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)]
    _advapi32.GetAce.restype = wintypes.BOOL

    def _last_error() -> OSError:
        return ctypes.WinError(ctypes.get_last_error())

    def _sid_text(sid: int) -> str:
        text = ctypes.c_void_p()
        if not _advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text)):
            raise _last_error()
        try:
            if not text.value:
                raise OSError("SID를 문자열로 바꿀 수 없음")
            return ctypes.wstring_at(text.value)
        finally:
            _kernel32.LocalFree(text)

    def current_user_sid() -> str:
        token = wintypes.HANDLE()
        if not _advapi32.OpenProcessToken(_kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)):
            raise _last_error()
        try:
            size = wintypes.DWORD()
            _advapi32.GetTokenInformation(token, _TOKEN_USER_CLASS, None, 0, ctypes.byref(size))
            buffer = ctypes.create_string_buffer(size.value)
            if not _advapi32.GetTokenInformation(token, _TOKEN_USER_CLASS, buffer, size, ctypes.byref(size)):
                raise _last_error()
            sid = ctypes.cast(buffer, ctypes.POINTER(_SidAndAttributes)).contents.Sid
            if not sid:
                raise OSError("현재 사용자 SID를 얻을 수 없음")
            return _sid_text(int(sid))
        finally:
            _kernel32.CloseHandle(token)

    def set_private(path: str, *, is_dir: bool) -> None:
        sddl = (FOLDER_SDDL if is_dir else FILE_SDDL).format(sid=current_user_sid())  # SID가 없으면 바꾸지 않는다
        descriptor = ctypes.c_void_p()
        if not _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, _SDDL_REVISION_1, ctypes.byref(descriptor), None
        ):
            raise _last_error()
        try:
            present, defaulted, dacl = wintypes.BOOL(), wintypes.BOOL(), ctypes.c_void_p()
            if not _advapi32.GetSecurityDescriptorDacl(
                descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)
            ):
                raise _last_error()
            if not present.value or not dacl.value:
                raise OSError("DACL을 만들 수 없음")
            code = _advapi32.SetNamedSecurityInfoW(
                path,
                _SE_FILE_OBJECT,
                _DACL_SECURITY_INFORMATION | _PROTECTED_DACL_SECURITY_INFORMATION,
                None,
                None,
                dacl,
                None,
            )
            if code:
                raise ctypes.WinError(code)
        finally:
            _kernel32.LocalFree(descriptor)

    def _dacl_state(path: str) -> tuple[bool, list[str]]:
        """(상속을 끊었는가, 항목별 SID). 허용이 아닌 항목은 "?", DACL이 없으면(모두 허용) "*"로 적는다."""
        dacl, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
        code = _advapi32.GetNamedSecurityInfoW(
            path,
            _SE_FILE_OBJECT,
            _DACL_SECURITY_INFORMATION,
            None,
            None,
            ctypes.byref(dacl),
            None,
            ctypes.byref(descriptor),
        )
        if code:
            raise ctypes.WinError(code)
        try:
            control, revision = wintypes.WORD(), wintypes.DWORD()
            if not _advapi32.GetSecurityDescriptorControl(descriptor, ctypes.byref(control), ctypes.byref(revision)):
                raise _last_error()
            protected = bool(control.value & _SE_DACL_PROTECTED)
            if not dacl.value:
                return protected, ["*"]
            info = _AclSizeInformation()
            if not _advapi32.GetAclInformation(
                dacl, ctypes.byref(info), ctypes.sizeof(info), _ACL_SIZE_INFORMATION_CLASS
            ):
                raise _last_error()
            entries: list[str] = []
            for index in range(int(info.AceCount)):
                ace = ctypes.c_void_p()
                if not _advapi32.GetAce(dacl, index, ctypes.byref(ace)) or not ace.value:
                    raise _last_error()
                header = ctypes.cast(ace, ctypes.POINTER(_AceHeader)).contents
                if int(header.AceType) != _ACCESS_ALLOWED_ACE_TYPE:
                    entries.append("?")
                    continue
                entries.append(_sid_text(ace.value + _ACE_SID_OFFSET))
            return protected, entries
        finally:
            _kernel32.LocalFree(descriptor)

    def is_private(path: str) -> bool:
        """상속을 끊었고, 항목이 하나이며, 그 항목이 현재 사용자 SID의 허용 항목인가."""
        protected, entries = _dacl_state(path)
        return protected and entries == [current_user_sid()]

else:

    def current_user_sid() -> str:
        raise OSError(_NOT_WINDOWS)

    def set_private(path: str, *, is_dir: bool) -> None:
        raise OSError(_NOT_WINDOWS)

    def is_private(path: str) -> bool:
        raise OSError(_NOT_WINDOWS)
