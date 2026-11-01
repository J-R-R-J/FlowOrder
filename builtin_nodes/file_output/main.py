from __future__ import annotations

import base64
import json
from typing import Any

from backend.files import FileError, resolve_output
from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import render_template


@register
class FileOutputNode(BaseNode):
    type_name = "file_output"
    display_name = "文件输出"
    description = "把文本、JSON 或 Base64 写入 outputs 目录。"
    category = "文件"
    icon = "⇩"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [
        PortSpec("path", "string", "文件路径"),
        PortSpec("meta", "dict", "元信息"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "title": "输出文件名", "default": "result.txt"},
            "content": {"type": "string", "title": "写入内容", "format": "textarea", "default": "{{input.text}}"},
            "mode": {"type": "string", "title": "写入模式", "enum": ["text", "json", "base64"], "default": "text"},
            "append": {"type": "boolean", "title": "追加而不是覆盖", "default": False},
            "encoding": {"type": "string", "title": "文本编码", "default": "utf-8"},
        },
        "required": ["path"],
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        services = getattr(context, "services", {}) or {}
        paths = services.get("paths")
        if paths is None:
            raise RuntimeError("文件节点缺少运行服务（paths）")
        target = resolve_output(paths, str(self.params.get("path") or ""))
        mode = str(self.params.get("mode") or "text")
        raw_content = str(self.params.get("content") or "")
        if mode == "json":
            payload = inputs.get("input")
            text = render_template(raw_content, inputs)
            if not text.strip() or text.strip() in {"{{input}}", "{{input.text}}"}:
                text = json.dumps(payload, ensure_ascii=False, indent=2)
            try:
                text = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
            except ValueError:
                pass
            data = (text + "\n").encode(str(self.params.get("encoding") or "utf-8"))
        elif mode == "base64":
            try:
                data = base64.b64decode(raw_content, validate=True)
            except (ValueError, TypeError) as exc:
                raise ValueError(f"内容不是合法 Base64：{exc}") from exc
        else:
            text = render_template(raw_content, inputs)
            data = text.encode(str(self.params.get("encoding") or "utf-8"))
        append = bool(self.params.get("append", False))
        with target.open("ab" if append else "wb") as handle:
            handle.write(data)
        try:
            relative = target.relative_to(paths.root).as_posix()
        except ValueError as exc:
            raise FileError("输出文件必须位于数据目录内") from exc
        meta = {
            "name": target.name,
            "path": relative,
            "absolute_path": str(target),
            "size": target.stat().st_size,
            "mode": mode,
            "appended": append,
            "download_url": f"/api/files/download?path={relative}",
        }
        context.log("", f"写入文件 {relative}（{len(data)} 字节）", "info")
        return {"path": str(target), "relative_path": relative, "meta": meta}
