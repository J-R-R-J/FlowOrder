"""一次性审批门禁：高危工具调用必须持有未过期的审批令牌。"""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ApprovalRequest:
    id: str
    tool: str
    summary: str
    arguments: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    expires_at: float = 0.0
    status: str = "pending"

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tool": self.tool,
            "summary": self.summary,
            "arguments": self.arguments,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "status": self.status,
        }


class ApprovalGate:
    def __init__(self, *, default_ttl: float = 300.0) -> None:
        self.default_ttl = max(10.0, float(default_ttl))
        self._items: dict[str, ApprovalRequest] = {}
        self._lock = threading.RLock()

    def request(
        self,
        tool: str,
        summary: str,
        arguments: dict[str, Any] | None = None,
        *,
        ttl: float | None = None,
    ) -> ApprovalRequest:
        now = time.time()
        item = ApprovalRequest(
            id=secrets.token_urlsafe(16),
            tool=str(tool),
            summary=str(summary)[:500],
            arguments=arguments or {},
            created_at=now,
            expires_at=now + max(10.0, float(ttl or self.default_ttl)),
        )
        with self._lock:
            self._items[item.id] = item
        return item

    def get(self, request_id: str) -> ApprovalRequest | None:
        with self._lock:
            item = self._items.get(str(request_id))
            if item and item.status == "pending" and item.expires_at < time.time():
                item.status = "expired"
            return item

    def _decide(self, request_id: str, status: str) -> bool:
        with self._lock:
            item = self.get(request_id)
            if item is None or item.status != "pending":
                return False
            item.status = status
            return True

    def approve(self, request_id: str) -> bool:
        return self._decide(request_id, "approved")

    def deny(self, request_id: str) -> bool:
        return self._decide(request_id, "denied")

    def consume(self, request_id: str, *, tool: str) -> bool:
        """审批通过后只能消费一次；工具名必须匹配。"""
        with self._lock:
            item = self.get(request_id)
            if item is None or item.status != "approved" or item.tool != str(tool):
                return False
            item.status = "consumed"
            return True

    def pending(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                item.public()
                for item in self._items.values()
                if item.status == "pending"
            ]
