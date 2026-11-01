"""节点共享的小工具：路径取值、模板渲染、数组解析。"""

from __future__ import annotations

import json
import re
from typing import Any

_PATH_TOKEN = re.compile(r"\{\{\s*([A-Za-z_][\w.\[\]]*)\s*\}\}")


def pick_path(value: Any, path: str, default: Any = None) -> Any:
    current = value
    for part in [item for item in str(path or "").replace("[", ".").replace("]", "").split(".") if item]:
        if isinstance(current, dict):
            if part not in current:
                return default
            current = current[part]
        elif isinstance(current, (list, tuple)) and part.isdigit():
            index = int(part)
            if index >= len(current):
                return default
            current = current[index]
        else:
            return default
    return current


def context_value(name: str, inputs: dict[str, Any], item: Any = None) -> Any:
    text = str(name or "").strip()
    if text in {"item", "当前项"}:
        return item
    if text.startswith("input."):
        return pick_path(inputs.get("input"), text[6:])
    if text.startswith("inputs."):
        return pick_path(inputs, text[7:])
    if text in inputs:
        return inputs[text]
    return pick_path(inputs, text)


def render_template(text: str, inputs: dict[str, Any], item: Any = None) -> str:
    """渲染 {{input.x}} / {{item.x}} / {{item}}；未知变量保持原样。"""
    def replace(match: re.Match[str]) -> str:
        raw = match.group(1)
        value = context_value(raw, inputs, item)
        if value is None:
            return match.group(0)
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False)
        return str(value)

    return _PATH_TOKEN.sub(replace, str(text or ""))


def parse_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            data = json.loads(text)
            if isinstance(data, list):
                return data
            return [data]
        except ValueError:
            return [line for line in text.splitlines() if line.strip()]
    if value is None:
        return []
    return [value]


def parse_json(text: Any, default: Any = None) -> Any:
    if isinstance(text, (dict, list)):
        return text
    try:
        return json.loads(str(text))
    except (ValueError, TypeError):
        return default
