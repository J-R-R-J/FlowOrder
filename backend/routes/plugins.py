"""插件热重载、显式启停与三方状态路由。

启用第三方插件等于允许其代码以 FlowOrder 进程权限执行；因此启用接口
强制要求请求体带 ``{"confirm": true}``，缺失或为假时返回 400 并说明风险。
启停结果会原子写回 ``nodes/packages.json``，随后重扫，保证内存状态一致。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import HTMLResponse

from ..context import AppContext
from ..plugin_ui import PluginUiError, csp_headers, list_ui, read_ui
from ..util import is_valid_id, now_iso

CONFIRM_DETAIL = (
    "启用第三方插件后，其代码会以 FlowOrder 进程权限运行，可能执行任意代码。"
    '如确认知情，请在请求体中传入 {"confirm": true} 后重试。'
)


def _checked_id(plugin_id: str) -> str:
    if not is_valid_id(plugin_id):
        raise HTTPException(
            status_code=400,
            detail="插件 id 不合法：仅允许字母、数字、下划线和短横线（1-64 位）",
        )
    return plugin_id


def _broadcast(ctx: AppContext, plugin_id: str, ok: bool, error: str | None) -> None:
    ctx.manager.broadcast_threadsafe(
        {
            "type": "plugin_reloaded",
            "id": plugin_id,
            "ok": ok,
            "error": error,
            "ts": now_iso(),
        }
    )


def _state_payload(ctx: AppContext, result: dict[str, Any]) -> dict[str, Any]:
    return {
        "ok": True,
        "id": result.get("id"),
        "enabled": bool(result.get("enabled")),
        "plugins": ctx.loader.describe(),
        "failures": ctx.loader.failures(),
        "report": result.get("report") or ctx.loader.plugins_report(),
    }


def _checked_result(result: dict[str, Any]) -> dict[str, Any]:
    if not result.get("ok"):
        raise HTTPException(
            status_code=int(result.get("status") or 400),
            detail=str(result.get("error") or "操作失败"),
        )
    return result


def build_router(ctx: AppContext) -> APIRouter:
    router = APIRouter(tags=["plugins"])

    @router.get("/api/plugins")
    def list_plugins() -> dict:
        return {
            "plugins": ctx.loader.describe(),
            "failures": ctx.loader.failures(),
            "report": ctx.loader.plugins_report(),
            "watch": bool(ctx.config.dev_mode),
        }

    @router.get("/api/plugins/report")
    def plugin_report() -> dict:
        """发现 / 配置启用 / 实际可加载的三方比对。"""
        return ctx.loader.plugins_report()

    @router.post("/api/plugins/reload")
    def reload_all_plugins() -> dict:
        loaded = ctx.loader.load_all()
        _broadcast(ctx, "*", True, None)
        return {
            "ok": True,
            "loaded": len(loaded),
            "plugins": ctx.loader.describe(),
            "failures": ctx.loader.failures(),
            "report": ctx.loader.plugins_report(),
        }

    @router.get("/api/plugins/ui")
    def plugin_tabs() -> dict:
        """已启用且声明 ui 权限的插件标签页/设置页；不导入插件代码。"""
        return list_ui(ctx.loader.records.values())

    @router.get("/api/plugins/{plugin_id}/ui/{kind}")
    def plugin_ui(plugin_id: str, kind: str) -> HTMLResponse:
        """返回插件 HTML；iframe sandbox + 严格 CSP 隔离。"""
        _checked_id(plugin_id)
        record = ctx.loader.records.get(plugin_id)
        if record is None:
            raise HTTPException(status_code=404, detail="插件不存在")
        try:
            page = read_ui(record, kind)
        except PluginUiError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
        return HTMLResponse(
            content=page["html"],
            headers=csp_headers(),
            media_type="text/html; charset=utf-8",
        )

    @router.post("/api/plugins/{plugin_id}/reload")
    def reload_plugin(plugin_id: str) -> dict:
        result = ctx.loader.reload(plugin_id)
        _broadcast(ctx, plugin_id, bool(result.get("ok")), result.get("error"))
        if not result.get("ok"):
            raise HTTPException(status_code=400, detail=result.get("error") or "重载失败")
        return {
            "ok": True,
            "plugin": result.get("plugin"),
            "report": ctx.loader.plugins_report(),
        }

    @router.post("/api/plugins/{plugin_id}/enable")
    def enable_plugin(
        plugin_id: str,
        payload: dict[str, Any] | None = Body(default=None),
    ) -> dict:
        """显式启用第三方插件；缺少 confirm:true 时 400 并解释代码执行风险。"""
        if not isinstance(payload, dict) or payload.get("confirm") is not True:
            raise HTTPException(status_code=400, detail=CONFIRM_DETAIL)
        _checked_id(plugin_id)
        result = _checked_result(ctx.loader.set_enabled(plugin_id, True))
        _broadcast(ctx, plugin_id, True, None)
        return _state_payload(ctx, result)

    @router.post("/api/plugins/{plugin_id}/disable")
    def disable_plugin(plugin_id: str) -> dict:
        """停用插件：写回 enabled:false，不删除任何插件文件。"""
        _checked_id(plugin_id)
        result = _checked_result(ctx.loader.set_enabled(plugin_id, False))
        _broadcast(ctx, plugin_id, True, None)
        return _state_payload(ctx, result)

    return router
