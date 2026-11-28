"""自动 AI 审批：用已保存的 DeepSeek Key 预审普通高危操作。

预算硬拦截（单次 5 万 Token / 1 USD）在调用模型之前完成；高危命令
不进入这里（矩阵已标记 ``auto_allowed=False``）。任何异常都降级为
「需要人工审批」，绝不放行。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from ..pricing import rates

MAX_DECISION_TOKENS = 50_000
MAX_DECISION_COST_USD = 1.0
_MAX_REPLY_TOKENS = 256
_DEFAULT_RATE = (0.27, 1.10)


@dataclass(frozen=True)
class Review:
    approved: bool
    reason: str
    usage: dict[str, Any] = field(default_factory=dict)
    cost_usd: float | None = None
    refused: bool = False


def estimate_tokens(text: str) -> int:
    """保守估算：中英文混合约 2 字符/token。"""
    return max(1, len(str(text)) // 2)


def budget_refusal(prompt: str, model: str, max_tokens: int = _MAX_REPLY_TOKENS) -> str:
    """返回拒绝原因；空字符串表示预算内。"""
    prompt_tokens = estimate_tokens(prompt)
    total = prompt_tokens + max_tokens
    if total > MAX_DECISION_TOKENS:
        return f"单次审批预计 {total} Token，超过 {MAX_DECISION_TOKENS} 上限"
    price = rates(model) or _DEFAULT_RATE
    cost = (prompt_tokens * price[0] + max_tokens * price[1]) / 1_000_000
    if cost > MAX_DECISION_COST_USD:
        return f"单次审批预计 ${cost:.4f}，超过 ${MAX_DECISION_COST_USD:.2f} 上限"
    return ""


def build_prompt(tool: str, arguments: dict[str, Any], reason: str) -> str:
    body = json.dumps(arguments, ensure_ascii=False, sort_keys=True, default=str)[:20_000]
    return (
        "你是本地工作流软件的安全审批器。请判断下面这次工具调用是否可以在"
        "当前工作区内执行。只输出 JSON：{\"approve\": true/false, \"reason\": \"简短理由\"}。\n"
        f"工具：{tool}\n触发原因：{reason}\n参数：{body}\n"
    )


def parse_reply(text: str) -> tuple[bool, str]:
    match = re.search(r"\{.*\}", str(text or ""), re.S)
    if not match:
        return False, "审批回复不是 JSON"
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return False, "审批回复 JSON 解析失败"
    approved = data.get("approve") is True or data.get("approved") is True
    return approved, str(data.get("reason") or "")[:300]


class AutoApprover:
    def __init__(
        self,
        *,
        key: Callable[[], str] | None = None,
        chat: Callable[..., dict[str, Any]] | None = None,
    ) -> None:
        self._key = key or (lambda: "")
        self._chat = chat

    def _chat_call(self) -> Callable[..., dict[str, Any]]:
        if self._chat is not None:
            return self._chat
        from ..deepseek import model_chat

        return model_chat

    def review(
        self,
        tool: str,
        arguments: dict[str, Any],
        *,
        reason: str,
        model: str = "deepseek-chat",
    ) -> Review:
        key = str(self._key() or "").strip()
        if not key:
            return Review(False, "未配置 DeepSeek Key，转人工审批", refused=True)
        prompt = build_prompt(tool, arguments, reason)
        refusal = budget_refusal(prompt, model)
        if refusal:
            return Review(False, refusal, refused=True)
        try:
            reply = self._chat_call()(
                prompt,
                key=key,
                model=model,
                temperature=0.0,
                max_tokens=_MAX_REPLY_TOKENS,
                timeout=30.0,
            )
        except Exception as exc:  # noqa: BLE001 - 自动审批失败一律转人工
            return Review(False, f"自动审批调用失败：{exc}", refused=True)
        text = str((reply or {}).get("text") or "")
        approved, decision_reason = parse_reply(text)
        usage = (reply or {}).get("usage") or {}
        return Review(approved, decision_reason, usage, _cost(model, usage))


def _cost(model: str, usage: dict[str, Any]) -> float | None:
    price = rates(model) or _DEFAULT_RATE
    prompt = int(usage.get("prompt_tokens") or 0)
    completion = int(usage.get("completion_tokens") or 0)
    if not prompt and not completion:
        return None
    return round((prompt * price[0] + completion * price[1]) / 1_000_000, 6)
