"""模型调用费用估算（USD，按每百万 Token）。

价格表用于**预算熔断与展示**，不是账单依据；厂商调价后在这里更新。
未知厂商/模型返回 None，调用方应把费用视为未知而不是 0。
"""

from __future__ import annotations

from typing import Any

# (input, output) USD / 1M tokens；按模型名前缀匹配。
PRICES: dict[str, tuple[float, float]] = {
    "deepseek-chat": (0.27, 1.10),
    "deepseek-reasoner": (0.55, 2.19),
    "deepseek-coder": (0.27, 1.10),
}


def rates(model: str) -> tuple[float, float] | None:
    name = str(model or "").strip().lower()
    if not name:
        return None
    if name in PRICES:
        return PRICES[name]
    for prefix, price in PRICES.items():
        if name.startswith(prefix):
            return price
    return None


def _token_counts(usage: dict[str, Any] | None) -> tuple[int, int] | None:
    data = usage if isinstance(usage, dict) else {}
    prompt = data.get("prompt_tokens")
    completion = data.get("completion_tokens")
    total = data.get("total_tokens")
    try:
        prompt_tokens = int(prompt) if prompt is not None else 0
        completion_tokens = int(completion) if completion is not None else 0
        if not prompt_tokens and not completion_tokens:
            completion_tokens = int(total or 0)
    except (TypeError, ValueError):
        return None
    if prompt_tokens <= 0 and completion_tokens <= 0:
        return None
    return prompt_tokens, completion_tokens


def estimate_cost(provider_id: str, model: str, usage: dict[str, Any] | None) -> float | None:
    """返回本次调用估算费用（USD）；无价格表或没有用量时返回 None。"""
    price = rates(model)
    if price is None:
        return None
    counts = _token_counts(usage)
    if counts is None:
        return None
    prompt_tokens, completion_tokens = counts
    cost = (prompt_tokens * price[0] + completion_tokens * price[1]) / 1_000_000
    return round(cost, 6)
