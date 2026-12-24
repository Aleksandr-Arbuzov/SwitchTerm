"""Шифрование паролей через Windows DPAPI (CryptProtectData).

Пароль привязывается к текущему пользователю Windows и не хранится в открытом виде.
На не-Windows системах (для тестов) используется простое base64-кодирование.
"""
import base64
import ctypes
import sys
from ctypes import wintypes

PREFIX = "dpapi:"


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def encrypt_text(plain: str) -> str:
    if not plain:
        return ""
    raw = plain.encode("utf-8")
    if not sys.platform.startswith("win"):
        return PREFIX + "b64:" + base64.b64encode(raw).decode("ascii")

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(raw, len(raw))
    blob_in = DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = DATA_BLOB()

    if not crypt32.CryptProtectData(ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)):
        raise ctypes.WinError()
    try:
        enc = ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)
    return PREFIX + base64.b64encode(enc).decode("ascii")


def decrypt_text(token: str) -> str:
    if not token:
        return ""
    if not token.startswith(PREFIX):
        # старый формат или plain — возвращаем как есть
        return token
    payload = token[len(PREFIX):]
    if payload.startswith("b64:"):
        return base64.b64decode(payload[4:]).decode("utf-8")
    if not sys.platform.startswith("win"):
        return ""

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    raw = base64.b64decode(payload)
    buf = ctypes.create_string_buffer(raw, len(raw))
    blob_in = DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = DATA_BLOB()

    if not crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)):
        # Зашифровано другим пользователем Windows
        return ""
    try:
        dec = ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)
    return dec.decode("utf-8")
