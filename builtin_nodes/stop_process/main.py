from __future__ import annotations

import csv
import io
import locale
import os
import subprocess
import time
from pathlib import Path
from typing import Any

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
    if os.name != "nt":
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


def _taskkill(pid: int, *, force: bool, tree: bool = True) -> tuple[bool, str]:
    command = ["taskkill", "/PID", str(pid)]
    if tree:
        command.append("/T")
    if force:
        command.append("/F")
    try:
        result = subprocess.run(command, capture_output=True, check=False)
    except OSError as exc:
        return False, str(exc)
    text = (_decode(result.stdout) + _decode(result.stderr)).strip()
    if result.returncode == 0:
        return True, text
    lowered = text.lower()
    if "access is denied" in lowered or "拒绝访问" in text or "access denied" in lowered:
        return False, "ACCESS_DENIED"
    if "not found" in lowered or "没有找到" in text or "找不到" in text:
        return True, text
    return False, text or f"taskkill 退出码 {result.returncode}"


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
        target = self._resolve_target(inputs)
        if target is None:
            raise ValueError("请填写进程 PID、进程名或绝对路径")

        pids: list[int]
        label = target
        if isinstance(target, int):
            if target <= 4:
                raise RuntimeError("ACCESS_DENIED：不能结束系统内核进程")
            pids = [target]
            label = _image_name(target) or str(target)
            if _is_protected(label):
                raise RuntimeError(f"ACCESS_DENIED：{label} 是系统关键进程，已拒绝结束")
        else:
            name = Path(str(target)).name
            if _is_protected(name):
                raise RuntimeError(f"ACCESS_DENIED：{name} 是系统关键进程，已拒绝结束")
            pids = [pid for pid in _list_pids(str(target)) if pid != os.getpid()]
            label = name
        if not pids:
            raise ValueError(f"未找到进程：{label}")

        stopped: list[int] = []
        remaining: list[int] = []
        errors: list[str] = []
        for pid in pids:
            if pid == os.getpid():
                remaining.append(pid)
                errors.append("拒绝结束 FlowOrder 自身")
                continue
            if _is_protected(_image_name(pid) or label):
                remaining.append(pid)
                errors.append(f"{pid} 是系统关键进程")
                continue
            if not _pid_alive(pid):
                stopped.append(pid)
                continue
            if mode == "force":
                ok, message = _taskkill(pid, force=True, tree=bool(self.params.get("tree", True)))
                if message == "ACCESS_DENIED":
                    errors.append(f"{pid}：ACCESS_DENIED")
                    remaining.append(pid)
                    continue
                if not ok:
                    errors.append(f"{pid}：{message}")
                    remaining.append(pid)
                    continue
            else:
                _post_close(pid)
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline and _pid_alive(pid):
                    time.sleep(0.1)
                if _pid_alive(pid):
                    remaining.append(pid)
                    errors.append(f"{pid}：没有响应 WM_CLOSE，可改用强制结束")
                    continue
            if _pid_alive(pid):
                remaining.append(pid)
            else:
                stopped.append(pid)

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
        return {"stopped": stopped, "remaining": remaining, "ok": not remaining}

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
