"""外部内容清洗：降低网页/工具结果里的 Prompt Injection 风险。

只移除明确的角色/系统标记与控制字符，不改写正常正文；调用方仍应把
外部内容放在独立的 user/tool 消息里，不能拼进 system prompt。
"""

from __future__ import annotations

import re

MAX_CHARS = 10 * 1024 * 1024

_SYSTEM_TAGS = re.compile(
    r"</?\s*(?:system|developer|assistant|im_start|im_end)\s*>", re.IGNORECASE
)
_PIPE_TAGS = re.compile(r"<\|[^<>|]{1,40}\|>")
_SYS_TOKEN = re.compile(r"<<\s*/?\s*SYS\s*>>", re.IGNORECASE)
_ROLE_PREFIX = re.compile(r"(?im)^\s*(?:system|developer|assistant)\s*:\s*")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def sanitize_external(text: str, *, max_chars: int = MAX_CHARS) -> str:
    value = str(text or "")
    if len(value) > max_chars:
        value = value[:max_chars]
    value = _CONTROL.sub("", value)
    value = _SYS_TOKEN.sub("", value)
    value = _PIPE_TAGS.sub("", value)
    value = _SYSTEM_TAGS.sub("", value)
    value = _ROLE_PREFIX.sub("", value)
    return value
