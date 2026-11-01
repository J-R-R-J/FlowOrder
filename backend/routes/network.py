"""网络代理配置与连通性检查。"""

from __future__ import annotations

import time
import urllib.error
import urllib.request
from typing import Any

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ..context import AppContext
from ..network import PROXY_SECRET_NAME, build_opener, describe_error, network_public
from ..secrets import SecretError


class ProxySecretRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    password: str = Field(min_length=1, max_length=8192)


class NetworkTestRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    url: str = Field(default="https://www.baidu.com", max_length=2048)


def build_router(ctx: AppContext) -> APIRouter:
    router = APIRouter(tags=["network"])

    def _store():
        if ctx.secrets is None:
            raise HTTPException(status_code=503, detail="密钥库未初始化")
        return ctx.secrets

    @router.get("/api/network")
    def get_network() -> dict:
        return network_public(ctx.config.network, _store())

    @router.post("/api/network/secret")
    def save_proxy_password(payload: ProxySecretRequest = Body(...)) -> dict:
        store = _store()
        try:
            store.set(PROXY_SECRET_NAME, payload.password)
        except SecretError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, **network_public(ctx.config.network, store)}

    @router.delete("/api/network/secret")
    def delete_proxy_password() -> dict:
        store = _store()
        store.delete(PROXY_SECRET_NAME)
        return {"ok": True, **network_public(ctx.config.network, store)}

    @router.post("/api/network/test")
    def test_network(payload: NetworkTestRequest) -> dict:
        url = payload.url.strip()
        if not url.startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="URL 必须以 http:// 或 https:// 开头")
        store = _store()
        opener = build_opener(ctx.config.network, store)
        request = urllib.request.Request(url, headers={"User-Agent": "FlowOrder/0.2 network-test"})
        started = time.perf_counter()
        try:
            with opener.open(request, timeout=ctx.config.network.request_timeout) as response:
                elapsed = int((time.perf_counter() - started) * 1000)
                return {
                    "ok": True,
                    "status": int(response.status),
                    "latency_ms": elapsed,
                    "url": response.geturl(),
                    "proxy": network_public(ctx.config.network, store)["effective"],
                }
        except urllib.error.HTTPError as exc:
            elapsed = int((time.perf_counter() - started) * 1000)
            return {
                "ok": False,
                "status": int(exc.code),
                "latency_ms": elapsed,
                "error": f"HTTP {exc.code}",
                "proxy": network_public(ctx.config.network, store)["effective"],
            }
        except (urllib.error.URLError, OSError) as exc:
            elapsed = int((time.perf_counter() - started) * 1000)
            return {
                "ok": False,
                "latency_ms": elapsed,
                "error": describe_error(exc),
                "proxy": network_public(ctx.config.network, store)["effective"],
            }

    return router
