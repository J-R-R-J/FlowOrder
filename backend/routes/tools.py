"""Agent 工具审批接口（阶段二）：只暴露审批，不暴露裸命令执行。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ..context import AppContext


class ApprovalCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    tool: str = Field(min_length=1, max_length=64)
    summary: str = Field(default="", max_length=500)
    arguments: dict[str, Any] = Field(default_factory=dict)
    ttl: float = Field(default=300.0, ge=10.0, le=3600.0)


def build_router(ctx: AppContext) -> APIRouter:
    router = APIRouter(tags=["tools"])

    def _gate():
        if ctx.approvals is None:
            raise HTTPException(status_code=503, detail="审批门禁未初始化")
        return ctx.approvals

    @router.get("/api/tools/approvals")
    def list_approvals() -> dict:
        return {"pending": _gate().pending()}

    @router.post("/api/tools/approvals")
    def create_approval(payload: ApprovalCreate = Body(...)) -> dict:
        item = _gate().request(
            payload.tool, payload.summary, payload.arguments, ttl=payload.ttl
        )
        return {"ok": True, "approval": item.public()}

    @router.post("/api/tools/approvals/{request_id}/approve")
    def approve(request_id: str) -> dict:
        if not _gate().approve(request_id):
            raise HTTPException(status_code=404, detail="审批不存在或已处理")
        return {"ok": True}

    @router.post("/api/tools/approvals/{request_id}/deny")
    def deny(request_id: str) -> dict:
        if not _gate().deny(request_id):
            raise HTTPException(status_code=404, detail="审批不存在或已处理")
        return {"ok": True}

    return router
