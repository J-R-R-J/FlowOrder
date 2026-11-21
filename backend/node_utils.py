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


def input_text(
    inputs: dict[str, Any],
    keys: tuple[str, ...] = ("text", "content", "message", "result"),
) -> str:
    """从上游 input 里提取一段文本；字典按常见字段名取值，兜底 JSON。"""
    value = inputs.get("input")
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in keys:
            if key in value and isinstance(value[key], str):
                return value[key]
    return json.dumps(value, ensure_ascii=False) if value is not None else ""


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


def resolve_model(params: dict[str, Any], config: Any, provider: Any) -> str:
    """按节点参数 → 默认模型 → 厂商首个模型解析模型名。"""
    model = str(params.get("model") or "").strip()
    if model:
        return model
    default_model = config.agent.default_model.strip()
    if default_model and config.agent.default_provider != provider.id:
        default_model = ""
    model = default_model or (provider.models[0] if provider.models else "")
    if not model:
        raise ValueError("请填写模型名称")
    return model


def resolve_provider(params: dict[str, Any], config: Any) -> tuple[str, Any, str]:
    """解析节点参数里的厂商与模型，供各 AI 节点共用。"""
    from .providers import get_provider

    provider_id = str(
        params.get("provider") or config.agent.default_provider or "deepseek"
    )
    provider = get_provider(provider_id)
    return provider_id, provider, resolve_model(params, config, provider)


def extract_json(text: str) -> Any:
    """从模型输出里尽量提取 JSON：纯 JSON、``` 代码块、首个 {...}/[...] 片段。"""
    try:
        return json.loads(text)
    except ValueError:
        pass
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        try:
            return json.loads("\n".join(lines).strip())
        except ValueError:
            pass
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        end = text.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except ValueError:
                continue
    return None
