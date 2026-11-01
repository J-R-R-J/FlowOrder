from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from backend.network import build_opener, describe_error
from backend.node_base import BaseNode, PortSpec, register

MAX_BODY_BYTES = 2_000_000


@register
class HttpRequestNode(BaseNode):
    type_name = "http_request"
    display_name = "HTTP 请求"
    description = "调用 HTTP(S) 接口，返回状态码、响应头与响应体。"
    category = "网络"
    icon = "⇄"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [PortSpec("response", "dict", "响应")]
    params_schema = {
        "type": "object",
        "properties": {
            "url": {"type": "string", "title": "请求地址", "default": ""},
            "method": {
                "type": "string",
                "title": "方法",
                "enum": ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"],
                "default": "GET",
            },
            "headers": {
                "type": "string",
                "title": "请求头（JSON）",
                "default": "{}",
                "format": "textarea",
            },
            "body": {
                "type": "string",
                "title": "请求体",
                "default": "",
                "format": "textarea",
            },
            "timeout": {
                "type": "integer",
                "title": "超时（秒）",
                "default": 20,
                "minimum": 1,
                "maximum": 300,
            },
        },
        "required": ["url"],
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        url = str(self.params.get("url") or "").strip()
        if not url:
            raise ValueError("请填写请求地址")
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in {"http", "https"}:
            raise ValueError("仅支持 http/https 地址")

        method = str(self.params.get("method") or "GET").upper()
        raw_headers = self.params.get("headers") or "{}"
        try:
            headers = json.loads(raw_headers) if isinstance(raw_headers, str) else raw_headers
        except ValueError as exc:
            raise ValueError(f"请求头不是合法 JSON：{exc}") from exc
        if not isinstance(headers, dict):
            raise ValueError("请求头必须是 JSON 对象")
        headers = {str(key): str(value) for key, value in headers.items()}

        body = self.params.get("body") or ""
        if isinstance(body, (dict, list)):
            body_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers.setdefault("Content-Type", "application/json; charset=utf-8")
        else:
            body_bytes = str(body).encode("utf-8") if body else None

        try:
            timeout = float(self.params.get("timeout", 20))
        except (TypeError, ValueError):
            timeout = 20.0
        timeout = min(max(timeout, 1.0), 300.0)

        context.check_cancelled()
        services = getattr(context, "services", {}) or {}
        config = services.get("config")
        secrets = services.get("secrets")
        opener = build_opener(config.network, secrets) if config is not None and secrets is not None else urllib.request.build_opener()
        request = urllib.request.Request(
            url, data=body_bytes, headers=headers, method=method
        )
        start = time.perf_counter()
        status = 0
        reason = ""
        response_headers: dict[str, str] = {}
        raw = b""
        try:
            with opener.open(request, timeout=timeout) as response:
                status = int(response.status)
                reason = str(response.reason or "")
                response_headers = {key: value for key, value in response.headers.items()}
                raw = response.read(MAX_BODY_BYTES + 1)
        except urllib.error.HTTPError as exc:
            status = int(exc.code)
            reason = str(exc.reason or "")
            response_headers = {key: value for key, value in exc.headers.items()}
            raw = exc.read(MAX_BODY_BYTES + 1)
        except urllib.error.URLError as exc:
            raise RuntimeError(f"请求失败：{describe_error(exc)}") from exc
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        context.check_cancelled()

        truncated = len(raw) > MAX_BODY_BYTES
        if truncated:
            raw = raw[:MAX_BODY_BYTES]
        text = raw.decode("utf-8", errors="replace")
        content_type = response_headers.get("Content-Type", "")
        parsed_json: Any = None
        if "json" in content_type.lower() or text[:1] in "[{":
            try:
                parsed_json = json.loads(text) if text else None
            except ValueError:
                parsed_json = None

        context.log(
            "",
            f"{method} {parsed.netloc}{parsed.path} → {status}（{elapsed_ms} ms）",
            "info" if status < 400 else "warning",
        )
        return {
            "status": status,
            "reason": reason,
            "headers": response_headers,
            "body": text,
            "json": parsed_json,
            "url": url,
            "elapsed_ms": elapsed_ms,
            "truncated": truncated,
        }

    def on_close(self) -> None:
        pass
