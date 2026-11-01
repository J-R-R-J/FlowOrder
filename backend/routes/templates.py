"""模板扫描、读取、保存与删除。"""

from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException

from ..context import AppContext


def build_router(ctx: AppContext) -> APIRouter:
    router = APIRouter(tags=["templates"])

    @router.get("/api/templates")
    def list_templates() -> dict:
        items = ctx.templates.list()
        return {"templates": items, "errors": ctx.templates.errors}

    @router.get("/api/templates/{template_id}")
    def get_template(template_id: str) -> dict:
        try:
            template = ctx.templates.get(template_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if template is None:
            raise HTTPException(status_code=404, detail="模板不存在")
        return {"template": template}

    @router.post("/api/templates")
    def save_template(payload: dict = Body(...)) -> dict:
        try:
            meta = ctx.templates.save(payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"模板写入失败：{exc}") from exc
        ctx.manager.broadcast_threadsafe(
            {"type": "template_saved", "id": meta["id"], "name": meta.get("name")}
        )
        return {"ok": True, "template": meta}

    @router.delete("/api/templates/{template_id}")
    def delete_template(template_id: str) -> dict:
        if not ctx.templates.delete(template_id):
            raise HTTPException(status_code=404, detail="没有可删除的用户模板")
        return {"ok": True, "id": template_id}

    return router
