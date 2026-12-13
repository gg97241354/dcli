"""Windows 파일 저장 대화상자."""

import ctypes
from ctypes import wintypes
import os
from pathlib import Path

from .errors import DCInsideError


class OpenFileName(ctypes.Structure):
    _fields_ = [
        ("lStructSize", wintypes.DWORD),
        ("hwndOwner", wintypes.HWND),
        ("hInstance", wintypes.HINSTANCE),
        ("lpstrFilter", wintypes.LPCWSTR),
        ("lpstrCustomFilter", wintypes.LPWSTR),
        ("nMaxCustFilter", wintypes.DWORD),
        ("nFilterIndex", wintypes.DWORD),
        ("lpstrFile", wintypes.LPWSTR),
        ("nMaxFile", wintypes.DWORD),
        ("lpstrFileTitle", wintypes.LPWSTR),
        ("nMaxFileTitle", wintypes.DWORD),
        ("lpstrInitialDir", wintypes.LPCWSTR),
        ("lpstrTitle", wintypes.LPCWSTR),
        ("Flags", wintypes.DWORD),
        ("nFileOffset", wintypes.WORD),
        ("nFileExtension", wintypes.WORD),
        ("lpstrDefExt", wintypes.LPCWSTR),
        ("lCustData", wintypes.LPARAM),
        ("lpfnHook", ctypes.c_void_p),
        ("lpTemplateName", wintypes.LPCWSTR),
        ("pvReserved", ctypes.c_void_p),
        ("dwReserved", wintypes.DWORD),
        ("FlagsEx", wintypes.DWORD),
    ]


def ask_text_destination(default_name: str) -> Path | None:
    if os.name != "nt":
        raise DCInsideError("TXT 저장 창은 Windows에서 사용할 수 있습니다.")
    common_dialog = ctypes.WinDLL("comdlg32")
    save = common_dialog.GetSaveFileNameW
    save.argtypes = [ctypes.POINTER(OpenFileName)]
    save.restype = wintypes.BOOL
    error_code = common_dialog.CommDlgExtendedError
    error_code.argtypes = []
    error_code.restype = wintypes.DWORD

    file_name = ctypes.create_unicode_buffer(default_name, 32_768)
    file_filter = ctypes.create_unicode_buffer("텍스트 파일 (*.txt)\0*.txt\0")
    dialog = OpenFileName(
        lStructSize=ctypes.sizeof(OpenFileName),
        lpstrFilter=ctypes.cast(file_filter, wintypes.LPCWSTR),
        nFilterIndex=1,
        lpstrFile=ctypes.cast(file_name, wintypes.LPWSTR),
        nMaxFile=len(file_name),
        lpstrTitle="완장 호출용 텍스트 저장",
        lpstrDefExt="txt",
        # OFN_EXPLORER | OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR | OFN_OVERWRITEPROMPT
        Flags=0x00080000 | 0x00000800 | 0x00000008 | 0x00000002,
    )
    if save(ctypes.byref(dialog)):
        return Path(file_name.value)
    if code := error_code():
        raise DCInsideError(f"Windows 저장 창을 열 수 없습니다 (0x{code:04x}).")
    return None
