"""一次性审批门禁：高危工具调用必须持有未过期的审批令牌。

审批按「工具 + 参数指纹」绑定，批准后只能用一次；越权申请与普通
工具审批共用同一队列，用 ``kind`` 区分。
"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any


def fingerprint(tool: str, arguments: dict[str, Any] | None) -> str:
    """工具调用的稳定指纹；忽略 approval_id 自身，避免先有鸡还是先有蛋。"""
    payload = {str(key): value for key, value in (arguments or {}).items() if key != "approval_id"}
    raw = json.dumps(
        {"tool": str(tool), "args": payload},
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


@dataclass
class ApprovalRequest:
    id: str
    tool: str
    summary: str
    arguments: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    expires_at: float = 0.0
    status: str = "pending"
    kind: str = "tool"
    risk: str = "high"
    fingerprint: str = ""
    requested_scope: str = ""
    decided_by: str = ""
    decided_at: float = 0.0
    bypass_reason: str = ""
    command_full: str = ""
    user_confirmed_at: float = 0.0
    meta: dict[str, Any] = field(default_factory=dict)

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tool": self.tool,
            "summary": self.summary,
            "arguments": self.arguments,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "status": self.status,
            "kind": self.kind,
            "risk": self.risk,
            "requested_scope": self.requested_scope,
            "decided_by": self.decided_by,
            "decided_at": self.decided_at,
            "bypass_reason": self.bypass_reason,
            "command_full": self.command_full,
            "user_confirmed_at": self.user_confirmed_at,
            "meta": self.meta,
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
        kind: str = "tool",
        risk: str = "high",
        scope: str = "",
        meta: dict[str, Any] | None = None,
    ) -> ApprovalRequest:
        now = time.time()
        args = dict(arguments or {})
        item = ApprovalRequest(
            id=secrets.token_urlsafe(16),
            tool=str(tool),
            summary=str(summary)[:500],
            arguments=args,
            created_at=now,
            expires_at=now + max(10.0, float(ttl or self.default_ttl)),
            kind=str(kind),
            risk=str(risk),
            fingerprint=fingerprint(tool, args),
            requested_scope=str(scope),
            meta=dict(meta or {}),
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

    def _decide(self, request_id: str, status: str, by: str) -> bool:
        with self._lock:
            item = self.get(request_id)
            if item is None or item.status != "pending":
                return False
            item.status = status
            item.decided_by = str(by)
            item.decided_at = time.time()
            return True

    def approve(self, request_id: str, by: str = "human") -> bool:
        return self._decide(request_id, "approved", by)

    def deny(self, request_id: str, by: str = "human") -> bool:
        return self._decide(request_id, "denied", by)

    def consume(
        self,
        request_id: str,
        *,
        tool: str,
        arguments: dict[str, Any] | None = None,
    ) -> bool:
        """审批通过后只能消费一次；工具名与参数指纹必须匹配。"""
        with self._lock:
            item = self.get(request_id)
            if item is None or item.status != "approved" or item.tool != str(tool):
                return False
            if arguments is not None and item.fingerprint != fingerprint(tool, arguments):
                return False
            item.status = "consumed"
            return True

    def find_approved(
        self, tool: str, arguments: dict[str, Any] | None
    ) -> ApprovalRequest | None:
        """找出与该调用完全匹配、仍未消费的批准；不消费。"""
        target = fingerprint(tool, arguments)
        with self._lock:
            candidates = [
                item
                for item in self._items.values()
                if item.tool == str(tool)
                and item.fingerprint == target
                and item.status == "approved"
                and item.expires_at >= time.time()
            ]
        if not candidates:
            return None
        return max(candidates, key=lambda item: item.decided_at)

    def pending(self) -> list[dict[str, Any]]:
        with self._lock:
            now = time.time()
            for item in self._items.values():
                if item.status == "pending" and item.expires_at < now:
                    item.status = "expired"
            return [
                item.public()
                for item in sorted(self._items.values(), key=lambda entry: entry.created_at)
                if item.status == "pending"
            ]

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
