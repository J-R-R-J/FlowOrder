from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from backend.node_base import BaseNode, PortSpec, register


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


@register
class CodeNode(BaseNode):
    type_name = "code"
    display_name = "代码 / 脚本"
    description = "执行 Python、PowerShell 或 CMD，适合复杂数据处理与系统操作。"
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
        language = str(self.params.get("language") or "python").strip().lower()
        if language in {"ps", "ps1", "psl", "pwsh", "powershell"}:
            language = "powershell"
        elif language in {"bat", "cmd", "batch"}:
            language = "cmd"
        elif language in {"py", "python3", "python"}:
            language = "python"
        if language not in DEFAULT_CODE:
            raise ValueError(f"不支持的脚本语言：{language}")

        code = str(self.params.get("code") or "").strip()
        if not code:
            raise ValueError("脚本内容为空")
        timeout = max(1, min(int(self.params.get("timeout") or 30), 120))

        services = getattr(context, "services", {}) or {}
        paths = services.get("paths")
        root = Path(paths.root) if paths is not None else Path(tempfile.gettempdir())
        temp_root = root / "tmp"
        temp_root.mkdir(parents=True, exist_ok=True)
        temp_dir = Path(tempfile.mkdtemp(prefix="floworder-code-", dir=str(temp_root)))
        input_file = temp_dir / "input.json"
        output_file = temp_dir / "output.json"
        script_file = temp_dir / f"script.{ {'python': 'py', 'powershell': 'ps1', 'cmd': 'cmd'}[language] }"
        input_file.write_text(
            json.dumps(inputs, ensure_ascii=False, default=str),
            encoding="utf-8",
        )
        env = os.environ.copy()
        env.update(
            {
                "FLOWORDER_INPUT_FILE": str(input_file),
                "FLOWORDER_OUTPUT_FILE": str(output_file),
                "PYTHONIOENCODING": "utf-8",
            }
        )
        try:
            if language == "python":
                script_file.write_text(PY_WRAPPER.replace("__FLOWORDER_CODE__", code), encoding="utf-8")
                command = [_python_command(), "-X", "utf8", str(script_file)]
            elif language == "powershell":
                script_file.write_text(PS_WRAPPER.replace("__FLOWORDER_CODE__", code), encoding="utf-8")
                command = _powershell_command() + [str(script_file)]
            else:
                if os.name != "nt":
                    raise RuntimeError("CMD 代码节点仅支持 Windows")
                script_file.write_text(CMD_WRAPPER.replace("__FLOWORDER_CODE__", code), encoding="utf-8")
                command = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", str(script_file)]

            try:
                completed = subprocess.run(
                    command,
                    input=json.dumps(inputs, ensure_ascii=False, default=str),
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    capture_output=True,
                    timeout=timeout,
                    cwd=str(temp_dir),
                    env=env,
                )
            except subprocess.TimeoutExpired as exc:
                raise TimeoutError(f"脚本超过 {timeout} 秒未完成") from exc

            stdout = (completed.stdout or "").strip()
            stderr = (completed.stderr or "").strip()
            if completed.returncode != 0:
                detail = stderr[-3000:] or stdout[-3000:] or f"退出码 {completed.returncode}"
                raise RuntimeError(f"{language} 脚本执行失败：{detail}")
            if stderr:
                context.log("", stderr[:2000], "warning")

            parsed: Any = None
            text = stdout
            if output_file.exists() and output_file.stat().st_size > 0:
                raw = output_file.read_text(encoding="utf-8-sig").strip()
                if raw:
                    try:
                        parsed = json.loads(raw)
                    except ValueError:
                        text = raw
            if parsed is None and stdout:
                try:
                    parsed = json.loads(stdout)
                except ValueError:
                    parsed = None
            if parsed is not None:
                if isinstance(parsed, dict):
                    for key in ("text", "content", "message", "result"):
                        if key in parsed and not isinstance(parsed[key], (dict, list)):
                            text = str(parsed[key])
                            break
                    else:
                        text = json.dumps(parsed, ensure_ascii=False)
                elif isinstance(parsed, list):
                    text = json.dumps(parsed, ensure_ascii=False)
                else:
                    text = str(parsed)

            context.log("", f"{language} 脚本完成（{len(stdout)} 字节输出）", "debug")
            return {
                "json": parsed,
                "text": text,
                "stdout": stdout[-8000:],
                "exit_code": completed.returncode,
            }
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)
