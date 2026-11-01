"""节点注册表相关路由。"""

from __future__ import annotations

from fastapi import APIRouter

from ..context import AppContext


def build_router(ctx: AppContext) -> APIRouter:
    router = APIRouter(tags=["nodes"])

    @router.get("/api/nodes")
    def list_nodes() -> dict:
        return {
            "nodes": ctx.registry.manifests(),
            "plugins": ctx.loader.describe(),
            "failures": ctx.loader.failures(),
        }

    return router
