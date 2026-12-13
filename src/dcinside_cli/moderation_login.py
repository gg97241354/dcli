"""Local Windows credential storage for the moderation CLI."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import tempfile
import time
from typing import Literal

from .errors import DCInsideError

LOGIN_TTL = 30 * 60
LoginStorage = Literal["temporary", "permanent"]


@dataclass(frozen=True)
class Credentials:
    user_id: str
    password: str = field(repr=False)


@dataclass(frozen=True)
class SavedLogin:
    credentials: Credentials
    storage: LoginStorage


def _dpapi(data: bytes, *, decrypt: bool = False) -> bytes:
    # DPAPI defaults to the current user. Flag 1 forbids interactive prompts.
    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source, target = Blob(len(data), buffer), Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    operation = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    operation.argtypes = [
        ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob),
    ]
    operation.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    if not operation(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        message = "저장한 계정 정보를 복호화하지 못했습니다." if decrypt else "계정 정보를 암호화하지 못했습니다."
        raise DCInsideError(message)
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        if decrypt:
            ctypes.memset(target.data, 0, target.size)
        kernel.LocalFree(target.data)


class ModerationLoginCache:
    def __init__(self, path: Path | None = None):
        if os.name != "nt":
            raise DCInsideError("계정 정보 로컬 저장은 Windows에서만 지원합니다.")
        local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        self.path = path if path is not None else local / "DCInsideCLI" / "moderation-login.dpapi"

    def load(self) -> SavedLogin | None:
        try:
            with self.path.open("rb") as file:
                encrypted = file.read(65_537)
        except FileNotFoundError:
            return None
        except OSError:
            raise DCInsideError("저장한 계정 정보 파일을 읽을 수 없습니다.") from None
        if not encrypted or len(encrypted) > 65_536:
            raise DCInsideError("저장한 계정 정보 파일의 형식이 올바르지 않습니다.")
        try:
            saved = json.loads(_dpapi(encrypted, decrypt=True))
            user_id, password, created = saved["user_id"], saved["password"], saved["created"]
            storage = saved.get("storage", "temporary")
            if not isinstance(user_id, str) or not user_id or not isinstance(password, str) or not password:
                raise ValueError
            if type(created) not in (int, float):
                raise ValueError
            if storage not in ("temporary", "permanent"):
                raise ValueError
        except (ValueError, TypeError, KeyError):
            raise DCInsideError("저장한 계정 정보 파일의 형식이 올바르지 않습니다.") from None
        if storage == "temporary" and not 0 <= time.time() - created < LOGIN_TTL:
            self.forget()
            return None
        return SavedLogin(Credentials(user_id, password), storage)

    def save(self, credentials: Credentials, *, storage: LoginStorage) -> None:
        secret = json.dumps({
            "user_id": credentials.user_id, "password": credentials.password,
            "created": time.time(), "storage": storage,
        }).encode("utf-8")
        encrypted = _dpapi(secret)
        temporary = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.path.parent, suffix=".dpapi.tmp", delete=False) as file:
                temporary = Path(file.name)
                file.write(encrypted)
            temporary.replace(self.path)
        except OSError:
            raise DCInsideError("암호화한 계정 정보를 저장하지 못했습니다.") from None
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def forget(self) -> None:
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            raise DCInsideError("저장한 계정 정보 파일을 지울 수 없습니다.") from None
