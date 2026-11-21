"""句柄级文件校验：打开后按最终物理路径复核，缩小 TOCTOU 窗口。

Windows 上使用 CreateFileW + FILE_FLAG_OPEN_REPARSE_POINT 打开，再用
GetFinalPathNameByHandleW 取真实路径；拒绝 reparse point、ADS 与
（可选的）根目录越界。非 Windows 退化为 O_NOFOLLOW（若支持）+ realpath。
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import IO

FILE_ATTRIBUTE_REPARSE_POINT = 0x400
FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
FILE_FLAG_SEQUENTIAL_SCAN = 0x08000000
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_APPEND_DATA = 0x0004
OPEN_EXISTING = 3
OPEN_ALWAYS = 4
FILE_SHARE_ALL = 0x1 | 0x2 | 0x4
INVALID_HANDLE_VALUE = -1

_ADS = re.compile(r"^[A-Za-z]:[\\/][^:]*:")


class SafePathError(RuntimeError):
    """路径不满足句柄级安全校验。"""


def _win_final_path(handle: int) -> str:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetFinalPathNameByHandleW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    kernel32.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    buffer = ctypes.create_unicode_buffer(32768)
    length = kernel32.GetFinalPathNameByHandleW(handle, buffer, len(buffer), 0)
    if not length:
        raise SafePathError(f"无法解析文件真实路径：{ctypes.get_last_error()}")
    text = buffer.value
    if text.startswith("\\\\?\\UNC\\"):
        text = "\\\\" + text[8:]
    elif text.startswith("\\\\?\\"):
        text = text[4:]
    return text


def _check_ads(raw: str) -> None:
    text = str(raw)
    if _ADS.match(text):
        raise SafePathError("拒绝访问 NTFS 备用数据流（ADS）")


def _check_root(final: Path, root: Path | None) -> None:
    if root is None:
        return
    try:
        final.relative_to(Path(root).resolve())
    except ValueError as exc:
        raise SafePathError("文件真实路径越出允许目录") from exc


def _open_windows(path: Path, *, write: bool, append: bool) -> tuple[int, Path]:
    import ctypes
    from ctypes import wintypes

    class _ByHandleFileInformation(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", wintypes.FILETIME),
            ("ftLastAccessTime", wintypes.FILETIME),
            ("ftLastWriteTime", wintypes.FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    access = (GENERIC_WRITE | (FILE_APPEND_DATA if append else 0)) if write else GENERIC_READ
    share = 0 if write else FILE_SHARE_ALL
    disposition = OPEN_ALWAYS if write else OPEN_EXISTING
    flags = FILE_FLAG_OPEN_REPARSE_POINT | (0 if write else FILE_FLAG_SEQUENTIAL_SCAN)
    handle = kernel32.CreateFileW(
        str(path), access, share, None, disposition, flags, None
    )
    if not handle or int(handle) == INVALID_HANDLE_VALUE:
        raise SafePathError(f"无法打开文件：{path}（错误 {ctypes.get_last_error()}）")
    info = _ByHandleFileInformation()
    kernel32.GetFileInformationByHandle.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_ByHandleFileInformation),
    ]
    kernel32.GetFileInformationByHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    if kernel32.GetFileInformationByHandle(handle, ctypes.byref(info)):
        if info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT:
            kernel32.CloseHandle(handle)
            raise SafePathError("拒绝打开符号链接/重解析点")
    else:
        kernel32.CloseHandle(handle)
        raise SafePathError("无法读取文件属性")
    final = Path(_win_final_path(handle))
    return int(handle), final


def _open_posix(path: Path, *, write: bool, append: bool) -> tuple[int, Path]:
    flags = (os.O_WRONLY if write else os.O_RDONLY) | getattr(os, "O_NOFOLLOW", 0)
    if write and append:
        flags |= os.O_APPEND | os.O_CREAT
    elif write:
        flags |= os.O_CREAT | os.O_TRUNC
    fd = os.open(str(path), flags, 0o600)
    final = Path(os.path.realpath(f"/proc/self/fd/{fd}")) if os.name != "nt" else path
    try:
        _check_root(final, None)
    except BaseException:
        os.close(fd)
        raise
    return fd, final


def _open_fd(
    path: Path, *, write: bool, append: bool, root: Path | None
) -> tuple[IO, Path]:
    raw = str(path)
    _check_ads(raw)
    if os.name == "nt":
        handle, final = _open_windows(path, write=write, append=append)
        import msvcrt

        try:
            fd = msvcrt.open_osfhandle(
                handle, os.O_WRONLY if write else os.O_RDONLY
            )
        except OSError:
            import ctypes

            ctypes.windll.kernel32.CloseHandle(handle)
            raise
    else:
        fd, final = _open_posix(path, write=write, append=append)
    _check_root(final, root)
    mode = ("ab" if append else "wb") if write else "rb"
    try:
        handle_io = os.fdopen(fd, mode, closefd=True)
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        raise
    return handle_io, final


def read_bytes(
    path: Path, *, root: Path | None = None, max_bytes: int | None = None
) -> bytes:
    handle, final = _open_fd(Path(path), write=False, append=False, root=root)
    try:
        size = os.fstat(handle.fileno()).st_size
        if max_bytes is not None and size > max_bytes:
            raise SafePathError(f"文件 {size} 字节，超过上限 {max_bytes} 字节")
        data = handle.read()
    finally:
        handle.close()
    if max_bytes is not None and len(data) > max_bytes:
        raise SafePathError(f"文件读取超过 {max_bytes} 字节上限")
    return data


def write_bytes(
    path: Path,
    data: bytes,
    *,
    root: Path | None = None,
    append: bool = False,
) -> int:
    target = Path(path)
    if root is not None:
        try:
            target.resolve().relative_to(Path(root).resolve())
        except ValueError as exc:
            raise SafePathError("写入路径越出允许目录") from exc
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, _final = _open_fd(target, write=True, append=append, root=root)
    try:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    finally:
        handle.close()
    return len(data)


def file_size(path: Path, *, root: Path | None = None) -> int:
    handle, _final = _open_fd(Path(path), write=False, append=False, root=root)
    try:
        return os.fstat(handle.fileno()).st_size
    finally:
        handle.close()
