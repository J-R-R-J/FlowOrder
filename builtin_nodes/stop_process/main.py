from __future__ import annotations

import csv
import io
import locale
import os
import subprocess
import time
from pathlib import Path
from typing import Any

from backend.audit import audit_context
from backend.node_base import BaseNode, PortSpec, register

# 这些进程一旦被结束，轻则桌面消失，重则系统重启；拒绝操作。
PROTECTED = {
    "system",
    "idle",
    "registry",
    "smss.exe",
    "csrss.exe",
    "wininit.exe",
    "winlogon.exe",
    "services.exe",
    "lsass.exe",
    "svchost.exe",
    "fontdrvhost.exe",
    "dwm.exe",
    "explorer.exe",
    "sihost.exe",
    "taskhostw.exe",
    "ctfmon.exe",
    "audiodg.exe",
    "spoolsv.exe",
    "memory compression",
    "system idle process",
    "secure system",
    "registry",
}


def _decode(raw: bytes) -> str:
    for encoding in (locale.getpreferredencoding(False), "utf-8", "mbcs"):
        try:
            return raw.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def _normalized(name: str) -> str:
    value = str(name or "").strip().strip('"').lower()
    return value


def _is_protected(name: str) -> bool:
    value = _normalized(name)
    if not value:
        return False
    if value in PROTECTED:
        return True
    return Path(value).name in PROTECTED


def _pid_alive(pid: int) -> bool:
    if pid <= 4:
        return True
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except (OSError, ProcessLookupError):
            return False
    import ctypes
    from ctypes import wintypes

    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    code = wintypes.DWORD()
    try:
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)
    return code.value == 259  # STILL_ACTIVE


def _image_name(pid: int) -> str:
    if os.name != "nt":
        return ""
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            check=False,
        )
    except OSError:
        return ""
    text = _decode(result.stdout)
    for row in csv.reader(io.StringIO(text)):
        if len(row) >= 2:
            return row[0]
    return ""


def _list_pids(target: str) -> list[int]:
    if os.name == "nt":
        return _list_pids_windows(target)
    return _list_pids_posix(target)


def _list_pids_posix(target: str) -> list[int]:
    try:
        result = subprocess.run(["ps", "-eo", "pid=,comm="], capture_output=True, check=False)
    except OSError:
        return []
    pids = []
    wanted = _normalized(Path(target).name)
    for line in _decode(result.stdout).splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            continue
        pid_text, command = parts
        if _normalized(Path(command).name) == wanted:
            try:
                pids.append(int(pid_text))
            except ValueError:
                continue
    return pids


def _list_pids_windows(target: str) -> list[int]:
    try:
        result = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, check=False)
    except OSError:
        return []
    text = _decode(result.stdout)
    wanted = _normalized(Path(target).name)
    wanted_stem = Path(wanted).stem
    pids: list[int] = []
    for row in csv.reader(io.StringIO(text)):
        if len(row) < 2:
            continue
        image = row[0]
        name = _normalized(image)
        if name == wanted or (not wanted.endswith(".exe") and Path(name).stem == wanted_stem):
            try:
                pids.append(int(row[1]))
            except ValueError:
                continue
    return pids


def _post_close(pid: int) -> bool:
    """向进程的顶层窗口发送 WM_CLOSE；没有窗口时返回 False。"""
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    found = [False]

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def callback(hwnd, _lparam):  # noqa: ANN001
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid:
            user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
            found[0] = True
        return True

    user32.EnumWindows(callback, 0)
    return found[0]


def _child_pids(root: int) -> list[int]:
    """用 Toolhelp 快照建立父子表，返回 root 及其全部后代（子进程优先）。"""
    if os.name != "nt":
        return [root]
    import ctypes
    from ctypes import wintypes

    class _PROCESSENTRY32(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", ctypes.c_char * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = kernel32.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if not snap or int(snap) == -1:
        return [root]
    entry = _PROCESSENTRY32()
    entry.dwSize = ctypes.sizeof(_PROCESSENTRY32)
    children: dict[int, list[int]] = {}
    try:
        if kernel32.Process32First(snap, ctypes.byref(entry)):
            while True:
                children.setdefault(int(entry.th32ParentProcessID), []).append(
                    int(entry.th32ProcessID)
                )
                if not kernel32.Process32Next(snap, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snap)
    ordered: list[int] = []
    stack = [root]
    seen = {root}
    while stack:
        current = stack.pop()
        for child in children.get(current, []):
            if child in seen:
                continue
            seen.add(child)
            stack.append(child)
            ordered.append(child)
    ordered.reverse()
    ordered.append(root)
    return ordered


def _terminate_direct(pid: int, tree: bool) -> bool:
    """taskkill 被拒绝时的兜底：直接 TerminateProcess（可递归子进程）。"""
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    ok = False
    for target in _child_pids(pid) if tree else [pid]:
        handle = kernel32.OpenProcess(0x0001, False, target)  # PROCESS_TERMINATE
        if not handle:
            continue
        try:
            if kernel32.TerminateProcess(handle, 1):
                ok = ok or target == pid
        finally:
            kernel32.CloseHandle(handle)
    return ok


def _run_taskkill(pid: int, force: bool, tree: bool):
    command = ["taskkill", "/PID", str(pid)]
    if tree:
        command.append("/T")
    if force:
        command.append("/F")
    try:
        result = subprocess.run(command, capture_output=True, check=False)
    except OSError as exc:
        return None, str(exc)
    return result, (_decode(result.stdout) + _decode(result.stderr)).strip()


def _classify_taskkill_failure(text: str) -> tuple[bool, str]:
    lowered = text.lower()
    if "access is denied" in lowered or "拒绝访问" in text or "access denied" in lowered:
        return False, "ACCESS_DENIED"
    if "not found" in lowered or "没有找到" in text or "找不到" in text:
        return True, text
    return False, text or "taskkill 执行失败"


def _taskkill(pid: int, *, force: bool, tree: bool = True) -> tuple[bool, str]:
    result, text = _run_taskkill(pid, force, tree)
    if result is not None and result.returncode == 0:
        return True, text
    # 受限令牌/AppContainer 下 taskkill 可能拿不到目标进程；直接内核 API 兜底。
    if force and _terminate_direct(pid, tree):
        return True, text or "direct"
    return _classify_taskkill_failure(text)


@register
class StopProcessNode(BaseNode):
    type_name = "stop_process"
    display_name = "结束进程"
    description = "按 PID、进程名或绝对路径结束进程；支持优雅关闭与强制结束，内置系统进程黑名单。"
    category = "工具"
    icon = "■"
    input_ports = [PortSpec("input", "any", "PID / 进程")]
    output_ports = [
        PortSpec("stopped", "array", "已结束"),
        PortSpec("remaining", "array", "仍在运行"),
        PortSpec("ok", "boolean", "成功"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "target": {"type": "string", "title": "PID / 进程名 / 绝对路径", "default": ""},
            "mode": {
                "type": "string",
                "title": "结束方式",
                "enum": ["graceful", "force"],
                "default": "graceful",
            },
            "timeout": {"type": "number", "title": "优雅关闭等待（秒）", "default": 5, "minimum": 1, "maximum": 120},
            "tree": {"type": "boolean", "title": "同时结束子进程（强制模式）", "default": True},
        },
        "required": ["target"],
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        mode = "force" if str(self.params.get("mode") or "graceful") == "force" else "graceful"
        timeout = max(1.0, float(self.params.get("timeout") or 5))
        tree = bool(self.params.get("tree", True))
        pids, label = self._resolve_pids(inputs)

        stopped: list[int] = []
        remaining: list[int] = []
        errors: list[str] = []
        for pid in pids:
            ok, error = self._stop_one(pid, label, mode, timeout, tree)
            if ok:
                stopped.append(pid)
            else:
                remaining.append(pid)
                if error:
                    errors.append(error)

        if errors:
            context.log("", "；".join(errors), "warning")
        context.log(
            "",
            f"{'强制' if mode == 'force' else '优雅'}结束 {label}："
            f"已结束 {len(stopped)} 个，仍在运行 {len(remaining)} 个",
            "info",
        )
        if not stopped and remaining:
            if any("ACCESS_DENIED" in item for item in errors):
                raise RuntimeError("ACCESS_DENIED：权限不足，目标可能以管理员身份运行")
            raise RuntimeError("；".join(errors) or "进程未能结束")
        audit_context(
            context,
            "node.stop_process",
            action=mode,
            target=label,
            detail={"stopped": len(stopped), "remaining": len(remaining)},
        )
        return {"stopped": stopped, "remaining": remaining, "ok": not remaining}

    def _resolve_pids(self, inputs: dict[str, Any]) -> tuple[list[int], str]:
        target = self._resolve_target(inputs)
        if target is None:
            raise ValueError("请填写进程 PID、进程名或绝对路径")
        if isinstance(target, int):
            if target <= 4:
                raise RuntimeError("ACCESS_DENIED：不能结束系统内核进程")
            label = _image_name(target) or str(target)
            if _is_protected(label):
                raise RuntimeError(f"ACCESS_DENIED：{label} 是系统关键进程，已拒绝结束")
            return [target], label
        name = Path(str(target)).name
        if _is_protected(name):
            raise RuntimeError(f"ACCESS_DENIED：{name} 是系统关键进程，已拒绝结束")
        pids = [pid for pid in _list_pids(str(target)) if pid != os.getpid()]
        if not pids:
            raise ValueError(f"未找到进程：{name}")
        return pids, name

    def _stop_one(
        self, pid: int, label: str, mode: str, timeout: float, tree: bool
    ) -> tuple[bool, str]:
        if pid == os.getpid():
            return False, "拒绝结束 FlowOrder 自身"
        if _is_protected(_image_name(pid) or label):
            return False, f"{pid} 是系统关键进程"
        if not _pid_alive(pid):
            return True, ""
        if mode == "force":
            ok, message = _taskkill(pid, force=True, tree=tree)
            if ok:
                return True, ""
            return False, f"{pid}：{message}"
        _post_close(pid)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and _pid_alive(pid):
            time.sleep(0.1)
        if _pid_alive(pid):
            return False, f"{pid}：没有响应 WM_CLOSE，可改用强制结束"
        return True, ""

    def _resolve_target(self, inputs: dict[str, Any]) -> int | str | None:
        raw = inputs.get("input")
        if isinstance(raw, dict):
            for key in ("pid", "process_id", "id"):
                value = raw.get(key)
                if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
                    return int(value)
        elif isinstance(raw, (int, float)) or (isinstance(raw, str) and raw.strip().isdigit()):
            return int(raw)
        text = str(self.params.get("target") or "").strip()
        if not text:
            if isinstance(raw, str) and raw.strip():
                return raw.strip()
            return None
        return int(text) if text.isdigit() else text

    def on_close(self) -> None:
        pass
