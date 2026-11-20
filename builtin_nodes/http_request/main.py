from __future__ import annotations

import json
import os
import time
import urllib.parse
from typing import Any

from backend.audit import audit_context
from backend.node_base import BaseNode, PortSpec, register
from backend.safe_http import SsrfError
from backend.safe_http import request as safe_request

MAX_BODY_BYTES = 10 * 1024 * 1024


def _parse_target(params: dict[str, Any]) -> tuple[str, urllib.parse.ParseResult]:
    url = str(params.get("url") or "").strip()
    if not url:
        raise ValueError("请填写请求地址")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("仅支持 http/https 地址")
    return url, parsed


def _parse_headers(raw: Any) -> dict[str, str]:
    try:
        headers = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError as exc:
        raise ValueError(f"请求头不是合法 JSON：{exc}") from exc
    if not isinstance(headers, dict):
        raise ValueError("请求头必须是 JSON 对象")
    return {str(key): str(value) for key, value in headers.items()}


def _prepare_body(body: Any, headers: dict[str, str]) -> bytes | None:
    if isinstance(body, (dict, list)):
        headers.setdefault("Content-Type", "application/json; charset=utf-8")
        return json.dumps(body, ensure_ascii=False).encode("utf-8")
    return str(body).encode("utf-8") if body else None


def _parsed_json(text: str, content_type: str) -> Any:
    if "json" not in content_type.lower() and text[:1] not in "[{":
        return None
    try:
        return json.loads(text) if text else None
    except ValueError:
        return None


@register
class HttpRequestNode(BaseNode):
    type_name = "http_request"
    display_name = "HTTP 请求"
    description = "调用 HTTP(S) 接口，返回状态码、响应头与响应体；带 SSRF 校验、逐跳重定向校验与 10MB 流式上限。"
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
        if os.environ.get("FLOWORDER_IN_WORKER") != "1":
            from backend.isolate import run_node_isolated

            services = getattr(context, "services", {}) or {}
            paths = services.get("paths")
            try:
                timeout = float(self.params.get("timeout") or 20)
            except (TypeError, ValueError):
                timeout = 20.0
            return run_node_isolated(
                "http_request",
                self.params,
                inputs,
                timeout=min(max(timeout, 1.0), 300.0) + 10,
                data_dir=getattr(paths, "root", None),
            )
        return self._perform(inputs, context)

    def _perform(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        url, parsed = _parse_target(self.params)
        method = str(self.params.get("method") or "GET").upper()
        headers = _parse_headers(self.params.get("headers") or "{}")
        body_bytes = _prepare_body(self.params.get("body") or "", headers)
        try:
            timeout = float(self.params.get("timeout", 20))
        except (TypeError, ValueError):
            timeout = 20.0
        timeout = min(max(timeout, 1.0), 300.0)

        context.check_cancelled()
        start = time.perf_counter()
        try:
            response = safe_request(
                url,
                method=method,
                headers=headers,
                body=body_bytes,
                timeout=timeout,
                max_bytes=MAX_BODY_BYTES,
            )
        except SsrfError as exc:
            raise RuntimeError(f"请求被安全沙箱拒绝：{exc}") from exc
        except TimeoutError as exc:
            raise TimeoutError(f"请求超过 {timeout:g} 秒：{exc}") from exc
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"请求失败：{type(exc).__name__}: {exc}") from exc
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        context.check_cancelled()

        status = response.status
        reason = response.reason
        response_headers = response.headers
        truncated = response.truncated
        text = response.text()
        parsed_json = _parsed_json(text, response_headers.get("Content-Type", ""))

        context.log(
            "",
            f"{method} {parsed.netloc}{parsed.path} → {status}（{elapsed_ms} ms）",
            "info" if status < 400 else "warning",
        )
        audit_context(
            context,
            "node.http",
            action=method,
            target=f"{parsed.netloc}{parsed.path}"[:300],
            detail={"status": status, "truncated": truncated, "elapsed_ms": elapsed_ms},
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
