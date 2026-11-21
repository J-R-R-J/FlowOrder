from __future__ import annotations

import re
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import input_text, parse_json

_PII = (
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("id_card", re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")),
    ("bank_card", re.compile(r"(?<!\d)\d{16,19}(?!\d)")),
    ("phone", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
)


def _mask(text: str) -> tuple[str, dict[str, int]]:
    counts: dict[str, int] = {}
    masked = text
    for name, pattern in _PII:
        masked, found = pattern.subn(f"[{name}]", masked)
        if found:
            counts[name] = found
    return masked, counts


def _blocked_hits(text: str, words: list[str]) -> list[str]:
    lowered = text.lower()
    return [word for word in words if word and word.lower() in lowered]


@register
class ModerationNode(BaseNode):
    type_name = "moderation"
    display_name = "内容审核"
    description = "本地敏感词与 PII 检查：命中词表、脱敏邮箱/手机号/证件号/银行卡。"
    category = "AI 模型"
    icon = "⚠"
    input_ports = [PortSpec("input", "any", "文本")]
    output_ports = [
        PortSpec("flagged", "boolean", "标记"),
        PortSpec("categories", "dict", "分类"),
        PortSpec("scores", "dict", "分数"),
        PortSpec("text", "string", "脱敏文本"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "blocklist": {
                "type": "string",
                "title": "敏感词（JSON 数组）",
                "format": "textarea",
                "default": "[]",
            },
            "mask_pii": {
                "type": "boolean",
                "title": "脱敏邮箱/手机号/证件号/银行卡",
                "default": True,
            },
            "max_chars": {
                "type": "integer",
                "title": "最大检查字符数",
                "default": 100000,
            },
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        text = input_text(inputs)[: max(0, int(self.params.get("max_chars") or 100000))]
        words = parse_json(self.params.get("blocklist"), [])
        if not isinstance(words, list):
            raise ValueError("blocklist 必须是 JSON 数组")
        clean_words = [str(word).strip() for word in words if str(word).strip()]
        blocked = _blocked_hits(text, clean_words)
        if bool(self.params.get("mask_pii", True)):
            masked, pii = _mask(text)
        else:
            masked, pii = text, {}
        categories = {"blocked": blocked, "pii": pii}
        flagged = bool(blocked or pii)
        scores = {
            "blocked": len(blocked),
            "pii": sum(pii.values()),
        }
        context.log(
            "",
            f"审核：{'命中' if flagged else '通过'}（敏感词 {len(blocked)}，PII {scores['pii']}）",
            "warning" if flagged else "info",
        )
        return {
            "flagged": flagged,
            "categories": categories,
            "scores": scores,
            "text": masked,
        }
