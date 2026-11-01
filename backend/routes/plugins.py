"""插件热重载路由（开发模式也允许手动触发）。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from ..context import AppContext
from ..util import now_iso


def build_router(ctx: AppContext) -> APIRouter:
    router = APIRouter(tags=["plugins"])

    @router.get("/api/plugins")
    def list_plugins() -> dict:
        return {
            "plugins": ctx.loader.describe(),
            "failures": ctx.loader.failures(),
            "watch": bool(ctx.config.dev_mode),
        }

    @router.post("/api/plugins/reload")
    def reload_all_plugins() -> dict:
        loaded = ctx.loader.load_all()
        ctx.manager.broadcast_threadsafe(
            {
                "type": "plugin_reloaded",
                "id": "*",
                "ok": True,
                "error": None,
                "ts": now_iso(),
            }
        )
        return {
            "ok": True,
            "loaded": len(loaded),
            "plugins": ctx.loader.describe(),
            "failures": ctx.loader.failures(),
        }

    @router.post("/api/plugins/{plugin_id}/reload")
    def reload_plugin(plugin_id: str) -> dict:
        result = ctx.loader.reload(plugin_id)
        ctx.manager.broadcast_threadsafe(
            {
                "type": "plugin_reloaded",
                "id": plugin_id,
                "ok": bool(result.get("ok")),
                "error": result.get("error"),
                "ts": now_iso(),
            }
        )
        if not result.get("ok"):
            raise HTTPException(status_code=400, detail=result.get("error") or "重载失败")
        return {"ok": True, "plugin": result.get("plugin")}

    return router
