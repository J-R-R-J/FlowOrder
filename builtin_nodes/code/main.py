from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from backend.node_base import BaseNode, CancelledError, PortSpec, register
from backend.sandbox import SandboxLimits, run_sandboxed
from backend.tempdir import cleanup_temp_dir, make_temp_dir


PY_WRAPPER = r'''# -*- coding: utf-8 -*-
import json
import os
import sys
import traceback

with open(os.environ["FLOWORDER_INPUT_FILE"], "r", encoding="utf-8") as fh:
    data = json.load(fh)

# ---------------- user code ----------------
__FLOWORDER_CODE__
# ---------------- user code ----------------

try:
    if "main" in globals() and callable(main):
        output = main(data)
    else:
        output = globals().get("result")
    with open(os.environ["FLOWORDER_OUTPUT_FILE"], "w", encoding="utf-8") as fh:
        json.dump(output, fh, ensure_ascii=False, default=str)
except BaseException:
    traceback.print_exc()
    sys.exit(1)
'''

PS_WRAPPER = r'''$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
$FlowInput = Get-Content -Raw -LiteralPath $env:FLOWORDER_INPUT_FILE | ConvertFrom-Json
$FlowOutput = $null
$FlowCaptured = . {
__FLOWORDER_CODE__
}
if ($null -eq $FlowOutput) { $FlowOutput = $FlowCaptured }
$FlowOutput | ConvertTo-Json -Depth 30 -Compress | Set-Content -LiteralPath $env:FLOWORDER_OUTPUT_FILE -Encoding UTF8
'''

CMD_WRAPPER = r'''@echo off
chcp 65001 >nul
setlocal
REM 输入文件: %FLOWORDER_INPUT_FILE%
REM 输出文件: %FLOWORDER_OUTPUT_FILE%
__FLOWORDER_CODE__
'''

DEFAULT_CODE = {
    "python": 'result = {"text": str(data.get("input", ""))}',
    "powershell": '$FlowOutput = @{ text = ($FlowInput | ConvertTo-Json -Depth 10 -Compress) }',
    "cmd": 'echo {"text":"hello from cmd"}',
}


def _python_command() -> str:
    if not getattr(sys, "frozen", False):
        return sys.executable
    # 打包后可把 Windows embeddable Python 放到 FlowOrder.exe 同级的 runtime/
    # 目录；这样用户即使没装 Python，Python 代码节点也能运行。插件节点本身
    # 不依赖这里，插件自带 lib 仍会由主进程直接导入。
    roots = [Path(sys.executable).resolve().parent]
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        roots.append(Path(meipass))
    for root in roots:
        for relative in ("runtime/python.exe", "python.exe"):
            candidate = root / relative
            if candidate.is_file():
                return str(candidate)
    for name in ("python", "python3", "py"):
        found = shutil.which(name)
        if found:
            return found
    raise RuntimeError(
        "打包环境未找到 Python 解释器，无法运行 Python 代码节点。"
        "请把 embeddable Python 放到 FlowOrder.exe 同级的 runtime/ 目录，"
        "或安装 Python；插件节点加载不受影响。"
    )


def _powershell_command() -> list[str]:
    if os.name != "nt":
        raise RuntimeError("PowerShell 代码节点仅支持 Windows")
    exe = shutil.which("pwsh") or shutil.which("powershell") or "powershell.exe"
    return [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File"]


def _normalize_language(raw: Any) -> str:
    language = str(raw or "python").strip().lower()
    aliases = {
        "ps": "powershell",
        "ps1": "powershell",
        "psl": "powershell",
        "pwsh": "powershell",
        "powershell": "powershell",
        "bat": "cmd",
        "cmd": "cmd",
        "batch": "cmd",
        "py": "python",
        "python3": "python",
        "python": "python",
    }
    language = aliases.get(language, language)
    if language not in DEFAULT_CODE:
        raise ValueError(f"不支持的脚本语言：{language}")
    return language


def _build_command(language: str, code: str, script_file: Path) -> list[str]:
    if language == "python":
        script_file.write_text(
            PY_WRAPPER.replace("__FLOWORDER_CODE__", code), encoding="utf-8"
        )
        return [_python_command(), "-X", "utf8", str(script_file)]
    if language == "powershell":
        script_file.write_text(
            PS_WRAPPER.replace("__FLOWORDER_CODE__", code), encoding="utf-8"
        )
        return _powershell_command() + [str(script_file)]
    if os.name != "nt":
        raise RuntimeError("CMD 代码节点仅支持 Windows")
    script_file.write_text(
        CMD_WRAPPER.replace("__FLOWORDER_CODE__", code), encoding="utf-8"
    )
    return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", str(script_file)]


def _read_output(path: Path) -> str:
    if not path.exists() or path.stat().st_size <= 0:
        return ""
    if path.stat().st_size > 1024 * 1024:
        raise RuntimeError("脚本输出文件超过 1 MB，已拒绝读取")
    return path.read_text(encoding="utf-8-sig", errors="replace").strip()


def _parse_payload(stdout: str, raw_output: str) -> tuple[Any, str]:
    parsed: Any = None
    text = stdout
    if raw_output:
        try:
            parsed = json.loads(raw_output)
        except ValueError:
            text = raw_output
    if parsed is None and stdout:
        try:
            parsed = json.loads(stdout)
        except ValueError:
            parsed = None
    return parsed, text


def _summarize(parsed: Any, text: str) -> str:
    if parsed is None:
        return text
    if isinstance(parsed, dict):
        for key in ("text", "content", "message", "result"):
            if key in parsed and not isinstance(parsed[key], (dict, list)):
                return str(parsed[key])
        return json.dumps(parsed, ensure_ascii=False)
    if isinstance(parsed, list):
        return json.dumps(parsed, ensure_ascii=False)
    return str(parsed)


@register
class CodeNode(BaseNode):
    type_name = "code"
    display_name = "代码 / 脚本"
    description = "执行 Python、PowerShell 或 CMD 脚本，适合复杂数据处理与系统操作；脚本在受限 Job 沙箱中运行。"
    category = "数据"
    icon = "</>"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [
        PortSpec("json", "any", "JSON"),
        PortSpec("text", "string", "文本"),
        PortSpec("stdout", "string", "标准输出"),
        PortSpec("exit_code", "integer", "退出码"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "language": {
                "type": "string",
                "title": "脚本语言",
                "enum": ["python", "powershell", "cmd"],
                "default": "python",
            },
            "code": {"type": "string", "title": "脚本内容", "format": "textarea", "default": DEFAULT_CODE["python"]},
            "timeout": {"type": "integer", "title": "超时（秒）", "default": 30},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        language = _normalize_language(self.params.get("language"))
        code = str(self.params.get("code") or "").strip()
        if not code:
            raise ValueError("脚本内容为空")
        timeout = max(1, min(int(self.params.get("timeout") or 30), 120))

        services = getattr(context, "services", {}) or {}
        paths = services.get("paths")
        root = Path(paths.root) if paths is not None else Path(tempfile.gettempdir())
        temp_root = root / "tmp"
        temp_root.mkdir(parents=True, exist_ok=True)
        temp_dir = make_temp_dir(prefix="floworder-code-", parent=temp_root)
        input_file = temp_dir / "input.json"
        output_file = temp_dir / "output.json"
        script_file = temp_dir / f"script.{ {'python': 'py', 'powershell': 'ps1', 'cmd': 'cmd'}[language] }"
        input_file.write_text(
            json.dumps(inputs, ensure_ascii=False, default=str),
            encoding="utf-8",
        )
        extra_env = {
            "FLOWORDER_INPUT_FILE": str(input_file),
            "FLOWORDER_OUTPUT_FILE": str(output_file),
            "PYTHONIOENCODING": "utf-8",
        }
        try:
            command = _build_command(language, code, script_file)

            cancel_event = getattr(context, "cancel_event", None)
            result = run_sandboxed(
                command,
                cwd=temp_dir,
                timeout=timeout,
                stdin_text=json.dumps(inputs, ensure_ascii=False, default=str),
                limits=SandboxLimits(
                    max_output_bytes=1024 * 1024,
                    max_input_bytes=1024 * 1024,
                    cpu_seconds=timeout + 5,
                    extra_env=extra_env,
                ),
                cancel_event=cancel_event,
            )
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError("脚本已被取消")
            if result.timed_out:
                raise TimeoutError(f"脚本超过 {timeout} 秒未完成")
            if result.output_truncated:
                raise RuntimeError(
                    f"{language} 脚本输出超过 1 MB，已终止（防止管道/内存耗尽）"
                )
            stdout = (result.stdout or "").strip()
            stderr = (result.stderr or "").strip()
            if result.returncode != 0:
                detail = stderr[-3000:] or stdout[-3000:] or f"退出码 {result.returncode}"
                raise RuntimeError(f"{language} 脚本执行失败：{detail}")
            if stderr:
                context.log("", stderr[:2000], "warning")

            parsed, text = _parse_payload(stdout, _read_output(output_file))
            text = _summarize(parsed, text)

            context.log("", f"{language} 脚本完成（{len(stdout)} 字节输出）", "debug")
            return {
                "json": parsed,
                "text": text,
                "stdout": stdout[-8000:],
                "exit_code": result.returncode,
            }
        finally:
            cleanup_temp_dir(temp_dir)
