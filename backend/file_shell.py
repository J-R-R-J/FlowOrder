"""Windows 文件关联与图标读取。

预览普通文件时，前端需要显示“默认应用的图标 + 文件名”。这里只使用
标准库 + ctypes：

- ``default_app()`` 读取注册表里的默认打开程序（优先 UserChoice）；
- ``icon_png()`` 用 Shell 的 ``SHGetFileInfoW`` 拿到文件/关联程序图标，
  再通过 GDI 转成 PNG。非 Windows 或读取失败时返回 None，由前端降级
  为扩展名徽标，绝不让预览拖垮整个应用。
"""

from __future__ import annotations

import ctypes
import os
import re
import struct
import sys
import zlib
from ctypes import wintypes
from functools import lru_cache
from pathlib import Path
from typing import Any

MAX_ICON_SIZE = 128


class _SHFILEINFOW(ctypes.Structure):
    _fields_ = [
        ("hIcon", wintypes.HICON),
        ("iIcon", ctypes.c_int),
        ("dwAttributes", wintypes.DWORD),
        ("szDisplayName", wintypes.WCHAR * 260),
        ("szTypeName", wintypes.WCHAR * 80),
    ]


class _ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


class _BITMAP(ctypes.Structure):
    _fields_ = [
        ("bmType", wintypes.LONG),
        ("bmWidth", wintypes.LONG),
        ("bmHeight", wintypes.LONG),
        ("bmWidthBytes", wintypes.LONG),
        ("bmPlanes", wintypes.WORD),
        ("bmBitsPixel", wintypes.WORD),
        ("bmBits", ctypes.c_void_p),
    ]


class _RGBQUAD(ctypes.Structure):
    _fields_ = [
        ("rgbBlue", ctypes.c_ubyte),
        ("rgbGreen", ctypes.c_ubyte),
        ("rgbRed", ctypes.c_ubyte),
        ("rgbReserved", ctypes.c_ubyte),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", _RGBQUAD * 1)]


def _png(width: int, height: int, rgba: bytes) -> bytes:
    stride = width * 4
    raw = b"".join(
        b"\x00" + rgba[y * stride : (y + 1) * stride] for y in range(height)
    )

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def _load_libraries() -> tuple[Any, Any, Any] | None:
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    except OSError:
        return None

    shell32.SHGetFileInfoW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(_SHFILEINFOW),
        wintypes.UINT,
        wintypes.UINT,
    ]
    shell32.SHGetFileInfoW.restype = ctypes.c_void_p
    user32.GetIconInfo.argtypes = [wintypes.HICON, ctypes.POINTER(_ICONINFO)]
    user32.GetIconInfo.restype = wintypes.BOOL
    user32.DestroyIcon.argtypes = [wintypes.HICON]
    user32.DestroyIcon.restype = wintypes.BOOL
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    gdi32.GetObjectW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p]
    gdi32.GetObjectW.restype = ctypes.c_int
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.GetDIBits.argtypes = [
        wintypes.HDC,
        wintypes.HBITMAP,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
        ctypes.POINTER(_BITMAPINFO),
        wintypes.UINT,
    ]
    gdi32.GetDIBits.restype = ctypes.c_int
    return user32, gdi32, shell32


_LIBS = _load_libraries()


def _icon_size(gdi32: Any, hbm: int) -> tuple[int, int] | None:
    bitmap = _BITMAP()
    if not gdi32.GetObjectW(hbm, ctypes.sizeof(_BITMAP), ctypes.byref(bitmap)):
        return None
    width = int(bitmap.bmWidth)
    height = int(bitmap.bmHeight)
    if width <= 0 or height <= 0 or width > MAX_ICON_SIZE or height > MAX_ICON_SIZE:
        return None
    return width, height


def _read_icon_pixels(
    user32: Any, gdi32: Any, hbm: int, width: int, height: int
) -> bytearray | None:
    screen = user32.GetDC(None)
    if not screen:
        return None
    memory = gdi32.CreateCompatibleDC(screen)
    if not memory:
        user32.ReleaseDC(None, screen)
        return None
    old = gdi32.SelectObject(memory, hbm)
    try:
        header = _BITMAPINFO()
        header.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        header.bmiHeader.biWidth = width
        header.bmiHeader.biHeight = -height
        header.bmiHeader.biPlanes = 1
        header.bmiHeader.biBitCount = 32
        header.bmiHeader.biCompression = 0
        buffer = ctypes.create_string_buffer(width * height * 4)
        got = gdi32.GetDIBits(
            memory, hbm, 0, height, buffer, ctypes.byref(header), 0
        )
        return bytearray(buffer.raw) if got == height else None
    finally:
        gdi32.SelectObject(memory, old)
        gdi32.DeleteDC(memory)
        user32.ReleaseDC(None, screen)


def _ensure_alpha(data: bytearray) -> None:
    if any(data[index] for index in range(3, len(data), 4)):
        return
    for index in range(3, len(data), 4):
        data[index] = 255


def _swap_bgra(data: bytearray) -> None:
    # GDI 返回 BGRA；PNG 使用 RGBA。
    for index in range(0, len(data), 4):
        data[index], data[index + 2] = data[index + 2], data[index]


def _icon_to_png(user32: Any, gdi32: Any, hicon: int) -> bytes | None:
    info = _ICONINFO()
    if not user32.GetIconInfo(hicon, ctypes.byref(info)):
        return None
    try:
        if not info.hbmColor:
            return None
        size = _icon_size(gdi32, info.hbmColor)
        if size is None:
            return None
        width, height = size
        data = _read_icon_pixels(user32, gdi32, info.hbmColor, width, height)
        if data is None:
            return None
        _ensure_alpha(data)
        _swap_bgra(data)
        return _png(width, height, bytes(data))
    finally:
        if info.hbmColor:
            gdi32.DeleteObject(info.hbmColor)
        if info.hbmMask:
            gdi32.DeleteObject(info.hbmMask)


def _icon_from_shell(path: str, *, use_file_attributes: bool = False) -> bytes | None:
    if _LIBS is None:
        return None
    user32, gdi32, shell32 = _LIBS
    info = _SHFILEINFOW()
    flags = 0x000000100  # SHGFI_ICON
    if use_file_attributes:
        flags |= 0x000000010  # SHGFI_USEFILEATTRIBUTES
    try:
        result = shell32.SHGetFileInfoW(
            str(path),
            0x00000080,  # FILE_ATTRIBUTE_NORMAL
            ctypes.byref(info),
            ctypes.sizeof(info),
            flags,
        )
    except (OSError, ValueError):
        return None
    if not result or not info.hIcon:
        return None
    try:
        return _icon_to_png(user32, gdi32, info.hIcon)
    finally:
        user32.DestroyIcon(info.hIcon)


def _resolve_indirect(value: str) -> str:
    """解析 Windows 的 ``@{包?ms-resource://...}`` 资源引用。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if not text.startswith("@"):
        return text
    if sys.platform != "win32":
        return ""
    try:
        shlwapi = ctypes.WinDLL("shlwapi", use_last_error=True)
        shlwapi.SHLoadIndirectString.argtypes = [
            wintypes.LPCWSTR,
            wintypes.LPWSTR,
            wintypes.UINT,
            ctypes.c_void_p,
        ]
        shlwapi.SHLoadIndirectString.restype = ctypes.c_long
        buffer = ctypes.create_unicode_buffer(2048)
        result = shlwapi.SHLoadIndirectString(text, buffer, 2048, None)
        if result == 0:
            return buffer.value.strip()
    except (OSError, ValueError):
        pass
    return ""


def _uwp_value(key: Any, names: tuple[str, ...]) -> str:
    import winreg

    for value_name in names:
        try:
            value = _resolve_indirect(
                str(winreg.QueryValueEx(key, value_name)[0] or "")
            )
        except OSError:
            continue
        if value:
            return value
    return ""


def _uwp_name(key: Any) -> str:
    return _uwp_value(key, ("ApplicationName", "ApplicationDescription"))


def _uwp_icon(key: Any) -> str:
    return _uwp_value(key, ("ApplicationIcon", ""))


def _uwp_metadata(prog_id: str) -> tuple[str, str]:
    """读取 UWP 关联的显示名和图标文件（照片、电影和电视等）。"""
    if sys.platform != "win32" or not prog_id:
        return "", ""
    import winreg

    name = ""
    icon = ""
    for subkey in ("Application", "DefaultIcon"):
        try:
            with winreg.OpenKey(
                winreg.HKEY_CLASSES_ROOT, rf"{prog_id}\{subkey}"
            ) as key:
                if subkey == "Application":
                    name = _uwp_name(key)
                icon = _uwp_icon(key)
        except OSError:
            continue
        if name and icon:
            break
    return name, icon


def _app_icon(app: dict[str, str]) -> bytes | None:
    icon_file = str(app.get("icon") or "")
    if icon_file:
        icon_path = Path(icon_file)
        try:
            if icon_path.is_file() and icon_path.suffix.lower() == ".png":
                return icon_path.read_bytes()
        except OSError:
            pass
    executable = str(app.get("executable") or "")
    if executable:
        data = _icon_from_shell(executable)
        if data:
            return data
    return None


@lru_cache(maxsize=256)
def icon_png(path: str) -> bytes | None:
    """返回文件默认应用的图标（PNG）；失败返回 None。"""
    target = Path(path)
    if not target.is_file():
        return None
    if target.suffix.lower() in {".exe", ".com", ".ico", ".lnk"}:
        return _icon_from_shell(str(target))
    data = _app_icon(default_app(target.suffix))
    if data:
        return data
    # 没有默认程序时退回资源管理器里的文件类型图标。
    return _icon_from_shell(f"floworder{target.suffix}", use_file_attributes=True)


def _registry_command(prog_id: str) -> str:
    import winreg

    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_CLASSES_ROOT):
        try:
            with winreg.OpenKey(root, rf"{prog_id}\shell\open\command") as key:
                value, _ = winreg.QueryValueEx(key, "")
                if value:
                    return str(value)
        except OSError:
            continue
    return ""


def _raw_command(text: str) -> str:
    if text.startswith('"'):
        end = text.find('"', 1)
        if end > 1:
            return text[1:end]
    match = re.match(r"^(.*?\.(?:exe|com|bat|cmd))(?:\s|$)", text, re.IGNORECASE)
    return match.group(1) if match else text.split(" ", 1)[0]


def _parse_executable(command: str) -> Path | None:
    text = str(command or "").strip()
    if not text:
        return None
    raw = os.path.expandvars(_raw_command(text).strip().strip('"'))
    if not raw:
        return None
    candidate = Path(raw)
    if not candidate.is_absolute():
        return None
    try:
        return candidate.resolve() if candidate.exists() else candidate
    except OSError:
        return candidate


def _user_choice(winreg: Any, suffix: str) -> str:
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            rf"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\{suffix}\UserChoice",
        ) as key:
            return str(winreg.QueryValueEx(key, "ProgId")[0] or "")
    except OSError:
        return ""


def _prog_id(winreg: Any, suffix: str) -> str:
    prog_id = _user_choice(winreg, suffix)
    if prog_id:
        return prog_id
    try:
        return str(winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, suffix) or "")
    except OSError:
        return ""


def _command_for(winreg: Any, prog_id: str, suffix: str) -> str:
    command = _registry_command(prog_id) if prog_id else ""
    if command:
        return command
    try:
        with winreg.OpenKey(
            winreg.HKEY_CLASSES_ROOT, rf"{suffix}\shell\open\command"
        ) as key:
            return str(winreg.QueryValueEx(key, "")[0] or "")
    except OSError:
        return ""


@lru_cache(maxsize=256)
def default_app(suffix: str) -> dict[str, str]:
    """读取某个后缀的默认打开程序；返回 app/executable/prog_id。"""
    if sys.platform != "win32":
        return {}
    import winreg

    suffix = str(suffix or "").lower()
    if not suffix.startswith("."):
        suffix = "." + suffix
    prog_id = _prog_id(winreg, suffix)
    command = _command_for(winreg, prog_id, suffix)
    executable = _parse_executable(command)
    name = executable.name if executable else ""
    icon = ""
    if prog_id and not executable:
        app_name, app_icon = _uwp_metadata(prog_id)
        name = app_name or name
        icon = app_icon
    return {
        "prog_id": prog_id,
        "command": command,
        "executable": str(executable) if executable else "",
        "name": name,
        "icon": icon,
    }


def describe(path: Path) -> dict[str, str]:
    """给 /api/files/info 用的默认应用摘要。"""
    result = default_app(path.suffix)
    return {
        "default_app": result.get("name", ""),
        "default_app_path": result.get("executable", ""),
        "prog_id": result.get("prog_id", ""),
    }
