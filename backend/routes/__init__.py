"""聚合路由。"""

from __future__ import annotations

from fastapi import APIRouter

from ..context import AppContext
from . import config as config_routes
from . import nodes as node_routes
from . import plugins as plugin_routes
from . import runs as run_routes
from . import storage as storage_routes
from . import templates as template_routes


def build_router(ctx: AppContext) -> APIRouter:
    router = APIRouter()
    router.include_router(config_routes.build_router(ctx))
    router.include_router(node_routes.build_router(ctx))
    router.include_router(plugin_routes.build_router(ctx))
    router.include_router(template_routes.build_router(ctx))
    router.include_router(run_routes.build_router(ctx))
    router.include_router(storage_routes.build_router(ctx))
    return router
