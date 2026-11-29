"""DevSidecar 增强模式路由：状态、规则摘要、启停、系统代理与解锁开关。

安全约定（与 ``backend/routes/plugins.py`` 一致）：

- 启停只操作本机 127.0.0.1 上由服务自己分配的端口，**不接受客户端传入 host/port**；
- 修改系统代理等于改变本机所有程序的网络出口，必须显式 ``{"confirm": true}``，
  否则 400 并说明风险；
- 增强模式未解锁时启动返回 400，文案要求先解锁（服务层抛 ``RuntimeError``）。

服务实例按数据目录懒加载并挂在 ``ctx.devsidecar`` 上，便于测试注入替身。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException

from ..context import AppContext
from ..devsidecar.service import DevSidecarService

#: /api/devsidecar/rules 每个分类最多返回的主机名数量
RULES_LIMIT = 20

CONFIRM_DETAIL = (
    "修改系统代理会改变本机所有程序的网络出口（结束后会自动恢复原值）。"
    '如确认知情，请在请求体中传入 {"confirm": true} 后重试。'
)
BOOL_DETAIL = "enabled 必须是布尔值"


def service_for(ctx: AppContext) -> Any:
    """取/建按数据目录的懒加载服务单例（测试可在 ctx 上预置替身）。"""
    service = getattr(ctx, "devsidecar", None)
    if service is None:
        service = DevSidecarService(ctx.paths.root)
        setattr(ctx, "devsidecar", service)
    return service


def _body(payload: dict[str, Any] | None) -> dict[str, Any]:
    """把可选的请求体归一化成 dict。"""
    return payload if isinstance(payload, dict) else {}


def _bool_field(data: dict[str, Any], key: str) -> bool:
    """取必填布尔字段；缺失或类型不对时返回 400。"""
    value = data.get(key)
    if not isinstance(value, bool):
        raise HTTPException(status_code=400, detail=BOOL_DETAIL)
    return value


def build_router(ctx: AppContext) -> APIRouter:
    router = APIRouter(tags=["devsidecar"])

    @router.get("/api/devsidecar/status")
    def devsidecar_status() -> dict:
        return service_for(ctx).status()

    @router.get("/api/devsidecar/rules")
    def devsidecar_rules() -> dict:
        """规则摘要：只有数量和少量主机名，不包含任何口令/令牌。"""
        return service_for(ctx).rules_summary(limit=RULES_LIMIT)

    @router.post("/api/devsidecar/enhanced")
    def set_enhanced(payload: dict[str, Any] | None = Body(default=None)) -> dict:
        """写入/清除 setting.json 的增强模式解锁键。"""
        return service_for(ctx).set_enhanced(_bool_field(_body(payload), "enabled"))

    @router.post("/api/devsidecar/start")
    def start_forwarder(payload: dict[str, Any] | None = Body(default=None)) -> dict:
        """启动本地转发器；增强模式未解锁时 400。"""
        data = _body(payload)
        enable_system_proxy = data.get("enable_system_proxy", False)
        if not isinstance(enable_system_proxy, bool):
            raise HTTPException(status_code=400, detail="enable_system_proxy 必须是布尔值")
        try:
            return service_for(ctx).start(enable_system_proxy=enable_system_proxy)
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/devsidecar/stop")
    def stop_forwarder() -> dict:
        """停止转发器并恢复系统代理（幂等）。"""
        return service_for(ctx).stop()

    @router.post("/api/devsidecar/system-proxy")
    def set_system_proxy(payload: dict[str, Any] | None = Body(default=None)) -> dict:
        """切换系统代理；必须显式 confirm，且只允许 enabled 布尔字段。"""
        data = _body(payload)
        if data.get("confirm") is not True:
            raise HTTPException(status_code=400, detail=CONFIRM_DETAIL)
        enabled = _bool_field(data, "enabled")
        try:
            return service_for(ctx).set_system_proxy(enabled)
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return router
