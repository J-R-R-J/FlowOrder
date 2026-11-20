"""端口类型与兼容性。

类型只用于校验/提示，不改变运行时值；`any` 与 `json` 是通配类型，
`integer` 可接入 `number`，其余保持严格。
"""

from __future__ import annotations

PORT_TYPES = frozenset(
    {
        "any",
        "string",
        "number",
        "integer",
        "boolean",
        "array",
        "dict",
        "json",
        "file",
        "image",
        "audio",
        "video",
        "document",
        "vector",
        "latent",
        "conditioning",
        "clip",
        "vae",
        "model",
    }
)

_ALIASES = {
    "text": "string",
    "str": "string",
    "float": "number",
    "int": "integer",
    "bool": "boolean",
    "object": "dict",
    "list": "array",
    "obj": "dict",
}
_WILDCARD = {"any", "json"}


def normalize_type(value: str) -> str:
    text = str(value or "any").strip().lower()
    text = _ALIASES.get(text, text)
    return text if text in PORT_TYPES else "any"


def is_compatible(source: str, target: str) -> bool:
    src = normalize_type(source)
    dst = normalize_type(target)
    if src in _WILDCARD or dst in _WILDCARD:
        return True
    if src == dst:
        return True
    if {src, dst} <= {"integer", "number"}:
        return True
    if {src, dst} <= {"file", "document"}:
        return True
    return False


def describe_compatibility(source: str, target: str) -> str:
    src = normalize_type(source)
    dst = normalize_type(target)
    return f"{src} → {dst}" + ("" if is_compatible(src, dst) else "（不兼容）")
