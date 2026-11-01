from __future__ import annotations

import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from backend.network import build_opener, describe_error, proxy_urls
from backend.node_base import BaseNode, PortSpec, register


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


@register
class NetworkCheckNode(BaseNode):
    type_name = "network_check"
    display_name = "网络检测"
    description = "检测 HTTP 状态、TCP 端口或 DNS 解析。"
    category = "网络"
    icon = "◎"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [
        PortSpec("ok", "boolean", "是否可用"),
        PortSpec("result", "dict", "结果"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "check_type": {"type": "string", "title": "检测类型", "enum": ["http", "tcp", "dns"], "default": "http"},
            "target": {"type": "string", "title": "地址 / 主机", "default": "https://www.baidu.com"},
            "port": {"type": "integer", "title": "TCP 端口", "default": 443},
            "timeout": {"type": "number", "title": "超时（秒）", "default": 10},
            "expected_status": {"type": "integer", "title": "期望 HTTP 状态码", "default": 0},
            "follow_redirects": {"type": "boolean", "title": "跟随重定向", "default": True},
        },
        "required": ["target"],
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        services = getattr(context, "services", {}) or {}
        config = services.get("config")
        secrets = services.get("secrets")
        target = str(self.params.get("target") or "").strip()
        if not target:
            raise ValueError("请填写检测目标")
        timeout = float(self.params.get("timeout") or 10)
        kind = str(self.params.get("check_type") or "http")
        started = time.perf_counter()
        result: dict[str, Any] = {"type": kind, "target": target, "ok": False}
        if kind == "dns":
            try:
                host = urllib.parse.urlsplit(target if "://" in target else f"//{target}").hostname or target
                addresses = sorted({item[4][0] for item in socket.getaddrinfo(host, None)})
                result.update({"host": host, "addresses": addresses, "ok": bool(addresses)})
            except OSError as exc:
                result.update({"error": str(exc)})
        elif kind == "tcp":
            host = target
            port = int(self.params.get("port") or 443)
            if ":" in target and not target.startswith("["):
                parts = target.rsplit(":", 1)
                host = parts[0]
                try:
                    port = int(parts[1])
                except ValueError:
                    pass
            try:
                with socket.create_connection((host, port), timeout=timeout):
                    result.update({"host": host, "port": port, "ok": True})
            except OSError as exc:
                result.update({"host": host, "port": port, "error": str(exc)})
        else:
            url = target if "://" in target else f"https://{target}"
            if config is None or secrets is None:
                raise RuntimeError("网络节点缺少运行服务（config/secrets）")
            opener = build_opener(config.network, secrets)
            if not self.params.get("follow_redirects", True):
                if config.network.proxy_mode == "none":
                    proxy_handler = urllib.request.ProxyHandler({})
                elif config.network.proxy_mode == "system":
                    proxy_handler = urllib.request.ProxyHandler()
                else:
                    proxy_handler = urllib.request.ProxyHandler(proxy_urls(config.network, secrets))
                opener = urllib.request.build_opener(proxy_handler, _NoRedirect())
            request = urllib.request.Request(url, method="GET", headers={"User-Agent": "FlowOrder/0.2 network-check"})
            try:
                with opener.open(request, timeout=timeout) as response:
                    status = int(response.status)
                    result.update({"url": url, "status": status, "final_url": response.geturl(), "ok": status < 400})
            except urllib.error.HTTPError as exc:
                status = int(exc.code)
                result.update({"url": url, "status": status, "ok": status < 400, "error": f"HTTP {status}"})
            except (urllib.error.URLError, OSError) as exc:
                result.update({"url": url, "error": describe_error(exc)})
            expected = int(self.params.get("expected_status") or 0)
            if expected:
                result["ok"] = int(result.get("status") or 0) == expected
        result["latency_ms"] = int((time.perf_counter() - started) * 1000)
        context.log("", f"网络检测 {kind} {target} → {'可用' if result['ok'] else '不可用'}（{result['latency_ms']} ms）", "info" if result["ok"] else "warning")
        return {"ok": bool(result["ok"]), "result": result}
