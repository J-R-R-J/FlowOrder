"""运行触发、查询与取消。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query
from pydantic import BaseModel, ConfigDict

from ..context import AppContext
from ..schema import validate_template
from ..util import make_template_id


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    template_id: str | None = None
    template: dict[str, Any] | None = None
    variables: dict[str, Any] | None = None
    target_node: str | None = None


def _prepare(ctx: AppContext, request: RunRequest) -> dict[str, Any]:
    template: dict[str, Any] | None = None
    if request.template is not None:
        template, errors, _warnings = validate_template(
            request.template, require_nodes=True
        )
        if template is None:
            raise HTTPException(
                status_code=400, detail="模板校验失败：" + "；".join(errors)
            )
    elif request.template_id:
        try:
            template = ctx.templates.get(request.template_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if template is None:
            raise HTTPException(status_code=404, detail="模板不存在")
    if template is None:
        raise HTTPException(status_code=400, detail="需要 template_id 或 template")

    if not template.get("id"):
        template["id"] = make_template_id(str(template.get("name") or "inline"))
    return template


def build_router(ctx: AppContext) -> APIRouter:
    router = APIRouter(tags=["runs"])

    @router.post("/api/runs")
    async def create_run(request: RunRequest) -> dict:
        template = _prepare(ctx, request)
        state = await ctx.run_service.start(
            template, request.variables, target_node=request.target_node
        )
        return {"run_id": state.run_id, "run": state.public()}

    @router.post("/api/templates/{template_id}/run")
    async def run_template(
        template_id: str, payload: dict[str, Any] | None = Body(default=None)
    ) -> dict:
        payload = payload or {}
        variables = payload.get("variables") if "variables" in payload else payload
        if not isinstance(variables, dict):
            variables = {}
        target = payload.get("target_node")
        request = RunRequest(
            template_id=template_id,
            variables=variables,
            target_node=str(target) if target else None,
        )
        template = _prepare(ctx, request)
        state = await ctx.run_service.start(
            template, variables, target_node=request.target_node
        )
        return {"run_id": state.run_id, "run": state.public()}

    @router.get("/api/runs")
    def list_runs(limit: int = Query(default=20, ge=1, le=100)) -> dict:
        return {"runs": ctx.runs.list(limit)}

    @router.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> dict:
        state = ctx.runs.get(run_id)
        if state is None:
            raise HTTPException(status_code=404, detail="运行不存在")
        return {"run": state.public(include_logs=True)}

    @router.post("/api/runs/{run_id}/cancel")
    def cancel_run(run_id: str) -> dict:
        state = ctx.run_service.cancel(run_id)
        if state is None:
            raise HTTPException(status_code=404, detail="运行不存在")
        return {"ok": True, "run": state.public()}

    return router
