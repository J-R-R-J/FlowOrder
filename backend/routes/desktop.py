"""桌面自动化急停接口（阶段五）。"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict

from ..audit import record
from ..context import AppContext
from ..desktop import estop


class EstopRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    action: Literal["trigger", "reset"] = "trigger"
    reason: str = ""


def build_router(ctx: AppContext) -> APIRouter:
    router = APIRouter(tags=["desktop"])

    @router.get("/api/desktop/estop")
    def get_estop() -> dict:
        return {"ok": True, **estop.status()}

    @router.post("/api/desktop/estop")
    def set_estop(request: EstopRequest) -> dict:
        result = estop.reset() if request.action == "reset" else estop.trigger(request.reason)
        record(
            ctx.paths,
            "desktop.estop",
            action=request.action,
            target="",
            outcome="ok",
            detail={"reason": result["reason"]},
        )
        return {"ok": True, **result}

    return router
