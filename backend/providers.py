"""主流大模型提供商的兼容层。

所有厂商都走 OpenAI 兼容的 ``/chat/completions``，差异集中在：

- 鉴权环境变量名；
- 思考强度字段（``reasoning_effort`` / ``enable_thinking`` / ``thinking``）；
- 只接受部分采样参数的推理模型；
- 响应里的正文与思考过程字段。

这里只使用标准库 urllib，方便离线部署；不做流式输出。
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from .config import AppConfig
from .network import build_opener, describe_error
from .secrets import SecretStore, masked

log = logging.getLogger("floworder.providers")


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    vendor: str
    base_url: str
    env_names: tuple[str, ...]
    models: tuple[str, ...]
    docs: str
    note: str
    reasoning: str = "none"  # none | effort | qwen | glm | volc
    supports_json: bool = True
    tags: tuple[str, ...] = field(default_factory=tuple)
    requires_key: bool = True

    def public(self, store: SecretStore) -> dict[str, Any]:
        env_hit = next((name for name in self.env_names if os.environ.get(name)), "")
        vault = store.get(secret_name(self.id))
        value = vault or (os.environ.get(env_hit, "") if env_hit else "")
        if vault and env_hit:
            source = "vault+env"
        elif vault:
            source = "vault"
        elif env_hit:
            source = "env"
        else:
            source = "none"
        return {
            "id": self.id,
            "name": self.name,
            "vendor": self.vendor,
            "base_url": self.base_url,
            "env_names": list(self.env_names),
            "models": list(self.models),
            "docs": self.docs,
            "note": self.note,
            "reasoning": self.reasoning,
            "supports_json": self.supports_json,
            "tags": list(self.tags),
            "requires_key": self.requires_key,
            "configured": bool(value) or not self.requires_key,
            "masked": masked(value) if self.requires_key else "本地服务",
            "source": source if self.requires_key else "local",
        }


PROVIDERS: tuple[Provider, ...] = (
    Provider(
        id="deepseek",
        name="DeepSeek",
        vendor="深度求索",
        base_url="https://api.deepseek.com/v1",
        env_names=("DEEPSEEK_API_KEY", "FLOWORDER_DEEPSEEK_API_KEY"),
        models=("deepseek-chat", "deepseek-reasoner"),
        docs="https://platform.deepseek.com/api_keys",
        note="deepseek-reasoner 会自动移除 temperature 等采样参数。",
        reasoning="none",
        tags=("推理", "性价比"),
    ),
    Provider(
        id="kimi",
        name="Kimi",
        vendor="月之暗面",
        base_url="https://api.moonshot.cn/v1",
        env_names=("MOONSHOT_API_KEY", "KIMI_API_KEY", "FLOWORDER_KIMI_API_KEY"),
        models=("kimi-k2-turbo-preview", "kimi-k2-0905-preview", "moonshot-v1-32k", "moonshot-v1-128k"),
        docs="https://platform.moonshot.cn/console/api-keys",
        note="模型名可手动填写；长上下文模型按量计费。",
        reasoning="none",
        tags=("长文本", "Agent"),
    ),
    Provider(
        id="qwen",
        name="通义千问",
        vendor="阿里云百炼",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        env_names=("DASHSCOPE_API_KEY", "QWEN_API_KEY", "FLOWORDER_QWEN_API_KEY"),
        models=("qwen-max", "qwen-plus", "qwen-turbo", "qwen3-max", "qwen3-235b-a22b"),
        docs="https://bailian.console.aliyun.com/",
        note="Qwen3 使用 enable_thinking；思考模式与 JSON 输出可能互斥。",
        reasoning="qwen",
        tags=("中文", "工具调用"),
    ),
    Provider(
        id="glm",
        name="GLM",
        vendor="智谱 AI",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        env_names=("ZHIPUAI_API_KEY", "GLM_API_KEY", "FLOWORDER_GLM_API_KEY"),
        models=("glm-4.6", "glm-4.5", "glm-4-plus", "glm-4-flash"),
        docs="https://open.bigmodel.cn/usercenter/apikeys",
        note="GLM-4.5/4.6 使用 thinking.type 控制深度思考。",
        reasoning="glm",
        tags=("中文", "推理"),
    ),
    Provider(
        id="volcengine",
        name="火山引擎",
        vendor="字节跳动",
        base_url="https://ark.cn-beijing.volces.com/api/v3",
        env_names=("ARK_API_KEY", "VOLCENGINE_API_KEY", "FLOWORDER_VOLCENGINE_API_KEY"),
        models=("doubao-seed-1-6", "doubao-1-5-pro-32k", "ep-20250101000000-xxxxx"),
        docs="https://console.volcengine.com/ark",
        note="通常需要填写方舟推理接入点 ID（ep-...）。",
        reasoning="volc",
        tags=("豆包", "低延迟"),
    ),
    Provider(
        id="openai",
        name="OpenAI",
        vendor="OpenAI",
        base_url="https://api.openai.com/v1",
        env_names=("OPENAI_API_KEY", "FLOWORDER_OPENAI_API_KEY"),
        models=("gpt-4.1", "gpt-4.1-mini", "o4-mini"),
        docs="https://platform.openai.com/api-keys",
        note="如使用兼容网关，可直接改基础地址后填写模型名。",
        reasoning="effort",
        tags=("通用", "推理"),
    ),
    Provider(
        id="ollama",
        name="Ollama",
        vendor="本地服务",
        base_url="http://127.0.0.1:11434/v1",
        env_names=(),
        models=(),
        docs="https://ollama.com/",
        note="本地 OpenAI 兼容接口；先在设置里填写服务地址并拉取模型，无需 API Key。",
        reasoning="none",
        tags=("本地", "离线"),
        requires_key=False,
    ),
)

PROVIDER_BY_ID = {provider.id: provider for provider in PROVIDERS}


def secret_name(provider_id: str) -> str:
    return f"provider:{provider_id}"


def get_provider(provider_id: str) -> Provider:
    provider = PROVIDER_BY_ID.get((provider_id or "").strip())
    if provider is None:
        raise ValueError(f"未知模型提供商：{provider_id}")
    return provider


def provider_env_mapping() -> dict[str, tuple[str, ...]]:
    return {secret_name(provider.id): provider.env_names for provider in PROVIDERS}


def resolve_api_key(provider: Provider, store: SecretStore) -> str:
    if not provider.requires_key:
        return ""
    for env_name in provider.env_names:
        value = os.environ.get(env_name, "").strip()
        if value:
            return value
    return store.get(secret_name(provider.id)).strip()


def _endpoint(provider: Provider, path: str = "/chat/completions", config: AppConfig | None = None) -> str:
    base = provider.base_url
    if provider.id == "ollama" and config is not None:
        base = str(getattr(config.agent, "ollama_url", "") or base).rstrip("/")
        if not base.endswith("/v1"):
            base += "/v1"
    return base.rstrip("/") + path


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                text = item.get("text") or item.get("content")
                if text:
                    parts.append(str(text))
            elif item:
                parts.append(str(item))
        return "\n".join(parts)
    if content is None:
        return ""
    return str(content)


def _apply_reasoning(provider: Provider, model: str, payload: dict[str, Any], effort: str) -> None:
    effort = (effort or "auto").lower()
    if effort in {"", "auto", "off", "none"}:
        if provider.id == "qwen" and "qwen3" in model.lower():
            payload["enable_thinking"] = False
        return
    if provider.reasoning == "effort":
        payload["reasoning_effort"] = "low" if effort == "minimal" else effort
    elif provider.reasoning == "qwen":
        payload["enable_thinking"] = True
    elif provider.reasoning == "glm":
        payload["thinking"] = {"type": "enabled"}
    elif provider.reasoning == "volc":
        payload["thinking"] = {"type": "enabled"}
    # DeepSeek / Kimi 由模型本身决定，不发送非标准字段。


def build_payload(
    provider: Provider,
    *,
    model: str,
    messages: list[dict[str, Any]],
    temperature: float | None = None,
    max_tokens: int | None = None,
    reasoning_effort: str = "auto",
    response_format: str = "text",
    tools: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": False,
    }
    if max_tokens is not None:
        payload["max_tokens"] = max(1, min(65536, int(max_tokens)))
    if temperature is not None and not (provider.id == "deepseek" and "reasoner" in model.lower()):
        payload["temperature"] = max(0.0, min(2.0, float(temperature)))
    _apply_reasoning(provider, model, payload, reasoning_effort)
    if response_format == "json" and provider.supports_json:
        payload["response_format"] = {"type": "json_object"}
    if provider.id == "deepseek" and "reasoner" in model.lower():
        payload.pop("response_format", None)
        payload.pop("temperature", None)
    if tools:
        payload["tools"] = tools
    return payload


def _strip_optional(payload: dict[str, Any]) -> dict[str, Any]:
    """厂商拒绝未知字段时的降级版本。"""
    changed = dict(payload)
    for key in (
        "response_format",
        "reasoning_effort",
        "enable_thinking",
        "thinking",
        "temperature",
        "max_tokens",
        "tools",
        "tool_choice",
    ):
        changed.pop(key, None)
    return changed


def _http_error_message(raw: bytes, api_key: str) -> tuple[dict[str, Any], str]:
    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        data = {}
    message = ""
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or error.get("code") or "")
        elif error:
            message = str(error)
        message = message or str(data.get("message") or data.get("detail") or "")
    message = message or raw.decode("utf-8", errors="replace")[:500]
    if api_key:
        message = message.replace(api_key, "***")
    return data if isinstance(data, dict) else {}, message


def _decode_json_response(raw: bytes, status: int) -> dict[str, Any]:
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        snippet = raw.decode("utf-8", errors="replace")[:500]
        raise ProviderProtocolError(f"响应不是 JSON：{snippet}") from exc
    if not isinstance(data, dict):
        raise ProviderProtocolError("响应 JSON 不是对象")
    data.setdefault("_http_status", status)
    return data


def _post_json(
    url: str,
    payload: dict[str, Any],
    api_key: str,
    config: AppConfig,
    store: SecretStore,
    timeout: float | None = None,
) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            "User-Agent": "FlowOrder/0.6 (+local)",
        },
    )
    opener = build_opener(config.network, store)
    effective_timeout = float(timeout or config.network.request_timeout)
    try:
        with opener.open(request, timeout=effective_timeout) as response:
            raw = response.read(8 * 1024 * 1024)
            status = int(response.status)
    except urllib.error.HTTPError as exc:
        raw = exc.read(4 * 1024 * 1024)
        data, message = _http_error_message(raw, api_key)
        raise ProviderHTTPError(int(exc.code), message or f"HTTP {exc.code}", data) from exc
    except urllib.error.URLError as exc:
        raise ProviderNetworkError(describe_error(exc).replace(api_key, "***")) from exc
    return _decode_json_response(raw, status)


def embedding(
    provider_id: str,
    model: str,
    texts: list[str],
    config: AppConfig,
    store: SecretStore,
    *,
    dimensions: int | None = None,
    timeout: float | None = None,
) -> dict[str, Any]:
    provider = get_provider(provider_id)
    if not model:
        raise ProviderProtocolError("请填写 embedding 模型")
    if not texts or len(texts) > 64:
        raise ProviderProtocolError("embedding 输入数量必须在 1-64 之间")
    if sum(len(item) for item in texts) > 100_000:
        raise ProviderProtocolError("embedding 输入总字符数超过 100000")
    key = resolve_api_key(provider, store)
    if provider.requires_key and not key:
        raise ProviderProtocolError(f"{provider.name} 未配置 API Key")
    payload: dict[str, Any] = {"model": model, "input": texts}
    if dimensions:
        payload["dimensions"] = int(dimensions)
    data = _post_json(
        _endpoint(provider, "/embeddings", config),
        payload,
        key,
        config,
        store,
        timeout=timeout,
    )
    rows = data.get("data") if isinstance(data.get("data"), list) else []
    vectors = [
        row["embedding"]
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("embedding"), list)
    ]
    if len(vectors) != len(texts):
        raise ProviderProtocolError("embedding 返回数量与输入不一致")
    return {
        "vectors": vectors,
        "dimensions": len(vectors[0]) if vectors else 0,
        "usage": data.get("usage") if isinstance(data.get("usage"), dict) else {},
        "model": str(data.get("model") or model),
    }


class ProviderError(RuntimeError):
    def __init__(self, message: str, *, status: int = 0, body: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.body = body


class ProviderHTTPError(ProviderError):
    def __init__(self, status: int, message: str, body: Any = None) -> None:
        super().__init__(message, status=status, body=body)


class ProviderNetworkError(ProviderError):
    pass


class ProviderProtocolError(ProviderError):
    pass


def _resolve_chat_key(provider: Provider, store: SecretStore, api_key: str | None) -> str:
    key = (api_key or "").strip() or resolve_api_key(provider, store)
    if provider.requires_key and not key:
        envs = " / ".join(provider.env_names)
        raise ValueError(
            f"{provider.name} 尚未配置 API Key。请到「设置 → 模型与密钥」加密保存，"
            f"或设置环境变量 {envs}。"
        )
    return key or "ollama"


def _chat_attempts(
    provider: Provider,
    *,
    model: str,
    messages: list[dict[str, Any]],
    temperature: float | None,
    max_tokens: int | None,
    reasoning_effort: str,
    response_format: str,
    tools: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    payload = build_payload(
        provider,
        model=model,
        messages=messages,
        temperature=temperature,
        max_tokens=max_tokens,
        reasoning_effort=reasoning_effort,
        response_format=response_format,
        tools=tools,
    )
    return [
        payload,
        _strip_optional(payload),
        {"model": model, "messages": messages, "stream": False},
    ]


def _retryable_parameter_error(exc: ProviderHTTPError) -> bool:
    if exc.status != 400:
        return False
    text = str(exc).lower()
    return any(
        token in text
        for token in (
            "unknown",
            "unsupported",
            "invalid",
            "not support",
            "extra",
            "parameter",
            "temperature",
            "response_format",
        )
    )


def _post_with_fallback(
    url: str,
    attempts: list[dict[str, Any]],
    api_key: str,
    config: AppConfig,
    store: SecretStore,
    timeout: float | None,
) -> dict[str, Any]:
    last_error: ProviderError | None = None
    for index, candidate in enumerate(attempts):
        if index and candidate == attempts[index - 1]:
            continue
        try:
            return _post_json(url, candidate, api_key, config, store, timeout=timeout)
        except ProviderHTTPError as exc:
            if not _retryable_parameter_error(exc):
                raise
            last_error = exc
            log.info("提供商拒绝可选参数，自动降级重试：%s", exc)
    raise last_error or ProviderProtocolError("模型请求失败")


def _chat_result(
    data: dict[str, Any],
    *,
    provider: Provider,
    model: str,
    elapsed_ms: int,
) -> dict[str, Any]:
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        error = data.get("error")
        if isinstance(error, dict):
            raise ProviderProtocolError(str(error.get("message") or error))
        raise ProviderProtocolError(
            f"响应中没有 choices：{json.dumps(data, ensure_ascii=False)[:500]}"
        )
    first = choices[0] if isinstance(choices[0], dict) else {}
    message = first.get("message") if isinstance(first.get("message"), dict) else {}
    text = _message_text(message.get("content")).strip()
    reasoning = _message_text(
        message.get("reasoning_content") or message.get("reasoning")
    ).strip()
    tool_calls = message.get("tool_calls")
    if not isinstance(tool_calls, list):
        tool_calls = []
    if not text and not reasoning and not tool_calls:
        raise ProviderProtocolError("模型返回了空内容")
    return {
        "text": text,
        "reasoning": reasoning,
        "tool_calls": tool_calls,
        "finish_reason": first.get("finish_reason"),
        "usage": data.get("usage") if isinstance(data.get("usage"), dict) else {},
        "model": data.get("model") or model,
        "provider": provider.id,
        "provider_name": provider.name,
        "elapsed_ms": elapsed_ms,
        "raw": data,
    }


def chat(
    *,
    provider_id: str,
    model: str,
    messages: list[dict[str, Any]],
    config: AppConfig,
    store: SecretStore,
    api_key: str | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    reasoning_effort: str = "auto",
    response_format: str = "text",
    tools: list[dict[str, Any]] | None = None,
    timeout: float | None = None,
) -> dict[str, Any]:
    provider = get_provider(provider_id)
    model = (model or "").strip()
    if not model:
        raise ValueError("请填写模型名称")
    key = _resolve_chat_key(provider, store, api_key)
    attempts = _chat_attempts(
        provider,
        model=model,
        messages=messages,
        temperature=temperature,
        max_tokens=max_tokens,
        reasoning_effort=reasoning_effort,
        response_format=response_format,
        tools=tools,
    )
    started = time.perf_counter()
    data = _post_with_fallback(
        _endpoint(provider, config=config), attempts, key, config, store, timeout
    )
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    return _chat_result(data, provider=provider, model=model, elapsed_ms=elapsed_ms)


def test_connection(
    *,
    provider_id: str,
    model: str,
    config: AppConfig,
    store: SecretStore,
    api_key: str | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    result = chat(
        provider_id=provider_id,
        model=model,
        messages=[
            {"role": "system", "content": "You are a connectivity probe. Reply with exactly: pong"},
            {"role": "user", "content": "ping"},
        ],
        config=config,
        store=store,
        api_key=api_key,
        temperature=0.0,
        max_tokens=16,
        reasoning_effort="auto",
        response_format="text",
        timeout=timeout,
    )
    return {
        "ok": True,
        "latency_ms": result["elapsed_ms"],
        "reply": result["text"][:200],
        "model": result["model"],
        "usage": result["usage"],
    }


def _extract_model_ids(data: Any) -> list[str]:
    """兼容 OpenAI `/models` 与少数厂商的变体返回。"""
    items: Any = []
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        for key in ("data", "models", "model_list"):
            candidate = data.get(key)
            if isinstance(candidate, list):
                items = candidate
                break
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        if isinstance(item, str):
            value = item
        elif isinstance(item, dict):
            value = item.get("id") or item.get("name") or item.get("model")
        else:
            value = None
        if value is None:
            continue
        value = str(value).strip()
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result


def _get_error_message(raw: bytes, api_key: str) -> str:
    text = raw.decode("utf-8", errors="replace").strip()
    message = ""
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or error.get("code") or "")
        elif error:
            message = str(error)
        message = message or str(data.get("message") or data.get("detail") or "")
    message = message or text[:500]
    if api_key:
        message = message.replace(api_key, "***")
    return message


def _balance_endpoint(provider: Provider) -> str:
    base = provider.base_url.rstrip("/")
    if provider.id == "deepseek":
        return base.removesuffix("/v1") + "/user/balance"
    return base + "/users/me/balance"


def _balance_unsupported(provider: Provider) -> dict[str, Any] | None:
    if provider.id in {"deepseek", "kimi"}:
        return None
    return {
        "supported": False,
        "provider": provider.id,
        "name": provider.name,
        "message": f"{provider.name} 未开放余额查询接口，请到厂商控制台查看。",
    }


def _balance_fields(provider: Provider, data: dict[str, Any]) -> tuple[str, str, list[dict[str, str]]]:
    if provider.id == "deepseek":
        infos = data.get("balance_infos")
        info = infos[0] if isinstance(infos, list) and infos and isinstance(infos[0], dict) else {}
        details = [
            {"label": "赠送", "value": str(info.get("granted_balance") or "0")},
            {"label": "充值", "value": str(info.get("topped_up_balance") or "0")},
        ]
        return str(info.get("currency") or "CNY"), str(info.get("total_balance") or ""), details
    info = data.get("data") if isinstance(data.get("data"), dict) else data
    details = [
        {"label": "现金", "value": str(info.get("cash_balance") or "0")},
        {"label": "代金券", "value": str(info.get("voucher_balance") or "0")},
    ]
    return "CNY", str(info.get("available_balance") or info.get("balance") or ""), details


def fetch_balance(
    *,
    provider_id: str,
    config: AppConfig,
    store: SecretStore,
    api_key: str | None = None,
    timeout: float = 8.0,
) -> dict[str, Any]:
    """查询厂商余额；仅实现公开了 Billing 接口的厂商，其余返回 supported=False。"""
    provider = get_provider(provider_id)
    unsupported = _balance_unsupported(provider)
    if unsupported is not None:
        return unsupported
    key = (api_key or "").strip() or resolve_api_key(provider, store)
    if provider.requires_key and not key:
        raise ValueError(f"{provider.name} 尚未配置 API Key")
    request = urllib.request.Request(
        _balance_endpoint(provider),
        method="GET",
        headers={
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            "User-Agent": "FlowOrder/0.6 (+local)",
        },
    )
    opener = build_opener(config.network, store)
    try:
        with opener.open(request, timeout=float(timeout)) as response:
            raw = response.read(2 * 1024 * 1024)
    except urllib.error.HTTPError as exc:
        raw = exc.read(1 * 1024 * 1024)
        message = _get_error_message(raw, key)
        raise ProviderHTTPError(exc.code, message or f"HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise ProviderNetworkError(describe_error(exc).replace(key, "***")) from exc
    except TimeoutError as exc:
        raise ProviderNetworkError("余额查询超时") from exc
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise ProviderProtocolError("余额接口返回的不是 JSON") from exc
    if not isinstance(data, dict):
        raise ProviderProtocolError("余额接口返回格式异常")
    currency, total, details = _balance_fields(provider, data)
    return {
        "supported": True,
        "provider": provider.id,
        "name": provider.name,
        "currency": currency,
        "total": total,
        "details": details,
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }


def _models_fallback(
    provider: Provider, started: float, note: str, status: int = 0
) -> dict[str, Any]:
    result = {
        "ok": True,
        "provider": provider.id,
        "models": list(provider.models),
        "count": len(provider.models),
        "fallback": True,
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "note": note,
    }
    if status:
        result["status"] = status
    return result


def list_models(
    *,
    provider_id: str,
    config: AppConfig,
    store: SecretStore,
    api_key: str | None = None,
    timeout: float = 20.0,
) -> dict[str, Any]:
    """读取提供商可用模型；部分厂商不开放列表接口时回退到内置建议。"""
    provider = get_provider(provider_id)
    key = (api_key or "").strip() or resolve_api_key(provider, store)
    if provider.requires_key and not key:
        envs = " / ".join(provider.env_names)
        raise ValueError(
            f"{provider.name} 尚未配置 API Key。请粘贴 Key 后测试，或先加密保存；"
            f"也可以设置环境变量 {envs}。"
        )
    if not provider.requires_key and not key:
        key = "ollama"

    url = _endpoint(provider, "/models", config)
    request = urllib.request.Request(
        url,
        method="GET",
        headers={
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            "User-Agent": "FlowOrder/0.2 (+local)",
        },
    )
    opener = build_opener(config.network, store)
    started = time.perf_counter()
    try:
        with opener.open(request, timeout=float(timeout)) as response:
            raw = response.read(8 * 1024 * 1024)
            status = int(response.status)
    except urllib.error.HTTPError as exc:
        raw = exc.read(4 * 1024 * 1024)
        status = int(exc.code)
        message = _get_error_message(raw, key)
        if status in (404, 405):
            return _models_fallback(
                provider,
                started,
                "该提供商未开放 /models 列表接口，已回退到内置模型建议；请按控制台实际模型名填写。",
                status=status,
            )
        raise ProviderHTTPError(status, message or f"HTTP {status}") from exc
    except urllib.error.URLError as exc:
        raise ProviderNetworkError(describe_error(exc).replace(key, "***")) from exc
    except TimeoutError as exc:
        raise ProviderNetworkError("读取模型列表超时") from exc

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise ProviderProtocolError(
            f"模型列表响应不是 JSON：{raw.decode('utf-8', errors='replace')[:300]}"
        ) from exc
    models = _extract_model_ids(data)
    if not models:
        return _models_fallback(
            provider, started, "接口返回了空模型列表，已回退到内置模型建议。"
        )
    return {
        "ok": True,
        "provider": provider.id,
        "models": models,
        "count": len(models),
        "fallback": False,
        "latency_ms": elapsed_ms,
        "status": status,
        "note": "",
    }
