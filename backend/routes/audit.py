"""审计日志查询。"""

from __future__ import annotations

from fastapi import APIRouter, Query

from ..audit import audit_path, read_audit, verify_chain
from ..context import AppContext


def build_router(ctx: AppContext) -> APIRouter:
    router = APIRouter(tags=["audit"])

    @router.get("/api/audit")
    def list_audit(limit: int = Query(default=200, ge=1, le=1000)) -> dict:
        events = read_audit(ctx.paths, limit)
        return {
            "events": events,
            "count": len(events),
            "verified": verify_chain(ctx.paths),
            "path": str(audit_path(ctx.paths)),
        }

    return router
