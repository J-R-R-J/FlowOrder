"""自动化触发器的状态与立即检查。"""

from __future__ import annotations

import json

from fastapi import APIRouter, Body, HTTPException

from ..context import AppContext


def build_router(ctx: AppContext) -> APIRouter:
    router = APIRouter(tags=["automation"])

    @router.get("/api/automation")
    def automation_status() -> dict:
        if ctx.triggers is None:
            return {"enabled": False, "triggers": [], "error": "触发器服务未启动"}
        return ctx.triggers.public_state()

    @router.post("/api/automation/check")
    async def automation_check() -> dict:
        if ctx.triggers is None:
            raise HTTPException(status_code=503, detail="触发器服务未启动")
        await ctx.triggers.tick()
        return {"ok": True, **ctx.triggers.public_state()}

    @router.post("/api/webhooks/{secret}")
    async def webhook(secret: str, payload: dict = Body(...)) -> dict:
        if ctx.triggers is None:
            raise HTTPException(status_code=503, detail="触发器服务未启动")
        if len(json.dumps(payload, ensure_ascii=False)) > 1024 * 1024:
            raise HTTPException(status_code=413, detail="Webhook 请求体超过 1MB")
        state = await ctx.triggers.fire_webhook(secret, payload)
        if state is None:
            raise HTTPException(status_code=404, detail="Webhook 不存在")
        return {"ok": True, "run_id": state.run_id, "run": state.public()}

    return router
