from __future__ import annotations

import os
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any

from backend.audit import audit_context
from backend.node_base import BaseNode, PortSpec, register


def split_arguments(text: str) -> list[str]:
    """把参数字符串拆成 argv；Windows 下保留带引号的整体参数。"""
    raw = str(text or "").strip()
    if not raw:
        return []
    if os.name == "nt":
        parts = shlex.split(raw, posix=False)
        cleaned = []
        for part in parts:
            if len(part) >= 2 and part[0] == part[-1] and part[0] in {'"', "'"}:
                part = part[1:-1]
            cleaned.append(part)
        return cleaned
    return shlex.split(raw)


def absolute_file(raw: str, field: str = "程序路径") -> Path:
    text = str(raw or "").strip().strip('"')
    if not text:
        raise ValueError(f"请填写{field}")
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        raise ValueError(f"{field}必须是绝对路径：{text}")
    candidate = candidate.resolve()
    if not candidate.exists():
        raise ValueError(f"{field}不存在：{candidate}")
    if not candidate.is_file():
        raise ValueError(f"{field}不是文件：{candidate}")
    return candidate


@register
class StartProcessNode(BaseNode):
    type_name = "start_process"
    display_name = "开启进程"
    description = "按绝对路径启动本地程序，可附加参数与工作目录；默认不等待退出。"
    category = "工具"
    icon = "▶"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [
        PortSpec("process", "dict", "进程"),
        PortSpec("pid", "number", "PID"),
        PortSpec("ok", "boolean", "成功"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "title": "程序绝对路径", "default": ""},
            "arguments": {"type": "string", "title": "启动参数", "default": ""},
            "working_dir": {"type": "string", "title": "工作目录（绝对路径）", "default": ""},
            "wait": {"type": "boolean", "title": "等待进程退出", "default": False},
            "timeout": {"type": "number", "title": "等待超时（秒）", "default": 30, "minimum": 1, "maximum": 3600},
        },
        "required": ["path"],
    }

    def _cwd(self) -> Path | None:
        working_dir = str(self.params.get("working_dir") or "").strip().strip('"')
        if not working_dir:
            return None
        cwd = Path(working_dir).expanduser()
        if not cwd.is_absolute():
            raise ValueError(f"工作目录必须是绝对路径：{working_dir}")
        cwd = cwd.resolve()
        if not cwd.is_dir():
            raise ValueError(f"工作目录不存在：{cwd}")
        return cwd

    @staticmethod
    def _spawn(command: Any, cwd: Path | None, target: Path):
        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            return subprocess.Popen(
                command,
                cwd=str(cwd) if cwd else None,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=creationflags,
            )
        except PermissionError as exc:
            raise RuntimeError(f"ACCESS_DENIED：没有权限启动 {target}（{exc}）") from exc
        except OSError as exc:
            raise RuntimeError(f"启动进程失败：{exc}") from exc

    def _wait(self, process, context: Any) -> tuple[bool, int | None]:
        if not bool(self.params.get("wait", False)):
            return True, None
        timeout = float(self.params.get("timeout") or 30)
        try:
            return False, process.wait(timeout=max(0.1, timeout))
        except subprocess.TimeoutExpired:
            context.log(
                "",
                f"进程 {process.pid} 在 {timeout:g} 秒内未退出，继续后台运行",
                "warning",
            )
            return True, None

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        target = absolute_file(str(self.params.get("path") or ""))
        arguments = split_arguments(str(self.params.get("arguments") or ""))
        cwd = self._cwd()
        process = self._spawn(self._command(target, arguments), cwd, target)
        running, returncode = self._wait(process, context)
        context.log("", f"已启动 {target.name}（PID {process.pid}）", "info")
        info = {
            "pid": process.pid,
            "path": str(target),
            "arguments": arguments,
            "cwd": str(cwd) if cwd else "",
            "running": running,
            "returncode": returncode,
        }
        audit_context(
            context,
            "node.start_process",
            action="spawn",
            target=str(target),
            detail={"pid": process.pid, "running": running, "returncode": returncode},
        )
        return {"process": info, "pid": process.pid, "ok": True}

    @staticmethod
    def _command(target: Path, arguments: list[str]) -> Any:
        if os.name == "nt" and target.suffix.lower() in {".bat", ".cmd"}:
            return ["cmd.exe", "/c", str(target), *arguments]
        return [str(target), *arguments]

    def on_close(self) -> None:
        pass
