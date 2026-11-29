"""聚合路由。"""

from __future__ import annotations

from fastapi import APIRouter

from ..context import AppContext
from . import automation as automation_routes
from . import audit as audit_routes
from . import config as config_routes
from . import desktop as desktop_routes
from . import devsidecar as devsidecar_routes
from . import files as file_routes
from . import network as network_routes
from . import nodes as node_routes
from . import plugins as plugin_routes
from . import providers as provider_routes
from . import runs as run_routes
from . import safe_mode as safe_mode_routes
from . import security as security_routes
from . import storage as storage_routes
from . import templates as template_routes
from . import tools as tool_routes


def build_router(ctx: AppContext) -> APIRouter:
    router = APIRouter()
    router.include_router(config_routes.build_router(ctx))
    router.include_router(node_routes.build_router(ctx))
    router.include_router(plugin_routes.build_router(ctx))
    router.include_router(template_routes.build_router(ctx))
    router.include_router(run_routes.build_router(ctx))
    router.include_router(storage_routes.build_router(ctx))
    router.include_router(tool_routes.build_router(ctx))
    router.include_router(security_routes.build_router(ctx))
    router.include_router(safe_mode_routes.build_router(ctx))
    router.include_router(provider_routes.build_router(ctx))
    router.include_router(file_routes.build_router(ctx))
    router.include_router(automation_routes.build_router(ctx))
    router.include_router(audit_routes.build_router(ctx))
    router.include_router(network_routes.build_router(ctx))
    router.include_router(desktop_routes.build_router(ctx))
    router.include_router(devsidecar_routes.build_router(ctx))
    return router
