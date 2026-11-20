"""模型提供商、加密密钥与连通性测试。"""

from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ..context import AppContext
from ..providers import (
    PROVIDERS,
    ProviderError,
    fetch_balance,
    get_provider,
    list_models,
    secret_name,
    test_connection,
)
from ..secrets import SecretError


class SecretRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    api_key: str = Field(min_length=1, max_length=8192)


class TestRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: str = ""
    api_key: str = Field(default="", max_length=8192)


class ModelsRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    api_key: str = Field(default="", max_length=8192)


def _store(ctx: AppContext):
    if ctx.secrets is None:
        raise HTTPException(status_code=503, detail="密钥库未初始化")
    return ctx.secrets


def _providers_payload(ctx: AppContext, store) -> dict:
    return {
        "providers": [provider.public(store) for provider in PROVIDERS],
        "default_provider": ctx.config.agent.default_provider,
        "default_model": ctx.config.agent.default_model,
        "storage": {
            "encrypted": store.path.exists(),
            "backend": "Windows DPAPI（当前用户）",
            "note": "密钥不会写入 config.json、模板或日志；保存后注入进程环境变量。",
        },
    }


def _save_secret(ctx: AppContext, store, provider_id: str, payload: SecretRequest) -> dict:
    try:
        provider = get_provider(provider_id)
        store.set(secret_name(provider.id), payload.api_key, provider.env_names)
    except SecretError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "ok": True,
        **provider.public(store),
        "message": f"已加密保存；当前进程已注入 {provider.env_names[0]}，重启后自动载入。",
    }


def _delete_secret(store, provider_id: str) -> dict:
    try:
        provider = get_provider(provider_id)
        store.delete(secret_name(provider.id), provider.env_names)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"ok": True, **provider.public(store)}


def _model_for(ctx: AppContext, provider, requested: str) -> str:
    default_model = ctx.config.agent.default_model
    if default_model and ctx.config.agent.default_provider != provider.id:
        default_model = ""
    model = (requested or default_model or (provider.models[0] if provider.models else "")).strip()
    if not model:
        raise ValueError("请填写模型名称")
    return model


def _test_provider(ctx: AppContext, store, provider_id: str, payload: TestRequest) -> dict:
    try:
        provider = get_provider(provider_id)
        result = test_connection(
            provider_id=provider.id,
            model=_model_for(ctx, provider, payload.model),
            config=ctx.config,
            store=store,
            api_key=(payload.api_key or "").strip() or None,
        )
        return {"ok": True, "provider": provider.id, **result}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (ProviderError, SecretError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


def _balance(ctx: AppContext, store, provider_id: str) -> dict:
    try:
        return fetch_balance(provider_id=provider_id, config=ctx.config, store=store)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


def _models(ctx: AppContext, store, provider_id: str, payload: ModelsRequest) -> dict:
    try:
        provider = get_provider(provider_id)
        result = list_models(
            provider_id=provider.id,
            config=ctx.config,
            store=store,
            api_key=(payload.api_key or "").strip() or None,
        )
        return {"ok": True, "provider": provider.id, "name": provider.name, **result}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (ProviderError, SecretError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


def build_router(ctx: AppContext) -> APIRouter:
    router = APIRouter(tags=["providers"])

    @router.get("/api/providers")
    def list_providers() -> dict:
        return _providers_payload(ctx, _store(ctx))

    @router.post("/api/providers/{provider_id}/secret")
    def save_secret(provider_id: str, payload: SecretRequest = Body(...)) -> dict:
        return _save_secret(ctx, _store(ctx), provider_id, payload)

    @router.delete("/api/providers/{provider_id}/secret")
    def delete_secret(provider_id: str) -> dict:
        return _delete_secret(_store(ctx), provider_id)

    @router.post("/api/providers/{provider_id}/test")
    def test_provider(
        provider_id: str, payload: TestRequest = Body(default=TestRequest())
    ) -> dict:
        return _test_provider(ctx, _store(ctx), provider_id, payload)

    @router.get("/api/providers/{provider_id}/balance")
    def provider_balance(provider_id: str) -> dict:
        return _balance(ctx, _store(ctx), provider_id)

    @router.post("/api/providers/{provider_id}/models")
    def provider_models(
        provider_id: str, payload: ModelsRequest = Body(default=ModelsRequest())
    ) -> dict:
        return _models(ctx, _store(ctx), provider_id, payload)

    return router
