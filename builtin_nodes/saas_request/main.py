from __future__ import annotations

import json
import os
from typing import Any
from urllib.parse import urlencode

from backend.integrations import build_request, get_integration
from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import input_text, parse_json
from backend.safe_http import SsrfError, request


def _path(params: dict[str, Any], inputs: dict[str, Any]) -> str:
    raw = inputs.get("path")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return str(params.get("path") or "").strip() or input_text(inputs).strip()


def _body(params: dict[str, Any], inputs: dict[str, Any]) -> bytes | None:
    raw = inputs.get("body")
    if raw is None:
        raw = params.get("body")
    if raw is None or raw == "":
        return None
    value = raw if isinstance(raw, (dict, list)) else parse_json(raw, None)
    if value is None:
        raise ValueError("body 必须是合法 JSON")
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


@register
class SaasRequestNode(BaseNode):
    type_name = "saas_request"
    display_name = "SaaS 请求"
    description = "用 access token 调用 GitHub/GitLab/Notion/Google Workspace/Microsoft 365 REST API。"
    category = "网络"
    icon = "☁"
    input_ports = [
        PortSpec("path", "string", "路径"),
        PortSpec("body", "any", "请求体"),
    ]
    output_ports = [
        PortSpec("status", "integer", "HTTP 状态"),
        PortSpec("data", "any", "解析结果"),
        PortSpec("text", "string", "响应文本"),
        PortSpec("url", "string", "请求 URL"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "integration": {
                "type": "string",
                "title": "服务",
                "enum": ["github", "gitlab", "notion", "google", "microsoft"],
                "default": "github",
            },
            "method": {
                "type": "string",
                "title": "方法",
                "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"],
                "default": "GET",
            },
            "path": {"type": "string", "title": "路径", "default": "/user"},
            "token": {"type": "string", "title": "Access Token", "default": ""},
            "base_url": {
                "type": "string",
                "title": "Base URL（自建 GitLab 等）",
                "default": "",
            },
            "query": {
                "type": "string",
                "title": "Query（JSON 对象）",
                "format": "textarea",
                "default": "{}",
            },
            "body": {
                "type": "string",
                "title": "Body（JSON）",
                "format": "textarea",
                "default": "",
            },
            "timeout": {"type": "number", "title": "超时（秒）", "default": 30},
        },
    }

    def _secret_token(self, services: dict[str, Any], integration: str) -> str:
        secrets = services.get("secrets")
        if secrets is not None:
            try:
                value = secrets.get(f"saas_{integration}")
            except (AttributeError, KeyError):
                value = ""
            if value:
                return str(value).strip()
        return str(
            os.environ.get(f"FLOWORDER_{integration.upper()}_TOKEN") or ""
        ).strip()

    def _request_parts(self, inputs: dict[str, Any], services: dict[str, Any]):
        integration = str(self.params.get("integration") or "github").lower()
        get_integration(integration)
        method = str(self.params.get("method") or "GET")
        path = _path(self.params, inputs)
        token = str(self.params.get("token") or "").strip() or self._secret_token(
            services, integration
        )
        url, headers = build_request(
            integration,
            method=method,
            path=path,
            token=token,
            base_url=str(self.params.get("base_url") or ""),
        )
        query = parse_json(self.params.get("query"), {})
        if isinstance(query, dict) and query:
            url = f"{url}{'&' if '?' in url else '?'}{urlencode(query, doseq=True)}"
        body = _body(self.params, inputs)
        if body is not None:
            headers["Content-Type"] = "application/json"
        return integration, method, path, url, headers, body

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        services = getattr(context, "services", {}) or {}
        integration, method, path, url, headers, body = self._request_parts(
            inputs, services
        )
        try:
            response = request(
                url,
                method=method,
                headers=headers,
                body=body,
                timeout=float(self.params.get("timeout") or 30),
                max_bytes=10 * 1024 * 1024,
            )
        except SsrfError as exc:
            raise ValueError(f"请求被安全沙箱拒绝：{exc}") from exc
        text = response.text()[:200_000]
        try:
            data = response.json()
        except ValueError:
            data = None
        context.log("", f"{integration} {response.status} {path}", "info")
        return {
            "status": int(response.status),
            "data": data,
            "text": text,
            "url": url,
        }
