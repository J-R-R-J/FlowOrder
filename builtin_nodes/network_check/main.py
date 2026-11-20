from __future__ import annotations

import os
import socket
import time
import urllib.parse
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.safe_http import SsrfError, resolve_public
from backend.safe_http import request as safe_request


def _split_host_port(target: str, default_port: int) -> tuple[str, int]:
    host = target
    port = default_port
    if ":" in target and not target.startswith("["):
        parts = target.rsplit(":", 1)
        host = parts[0]
        try:
            port = int(parts[1])
        except ValueError:
            pass
    return host, port


def _check_dns(target: str) -> dict[str, Any]:
    host = urllib.parse.urlsplit(target if "://" in target else f"//{target}").hostname or target
    addresses = sorted({item[1][0] for item in resolve_public(host, 0)})
    return {"host": host, "addresses": addresses, "ok": bool(addresses)}


def _check_tcp(target: str, port: int, timeout: float) -> dict[str, Any]:
    host, resolved_port = _split_host_port(target, port)
    # TCP 检测同样受 SSRF 白名单约束，避免变成内网端口扫描器。
    resolve_public(host, resolved_port)
    with socket.create_connection((host, resolved_port), timeout=timeout):
        return {"host": host, "port": resolved_port, "ok": True}


def _check_http(target: str, timeout: float, follow: bool, expected: int) -> dict[str, Any]:
    url = target if "://" in target else f"https://{target}"
    response = safe_request(
        url,
        method="GET",
        headers={"User-Agent": "FlowOrder/0.6 network-check"},
        timeout=timeout,
        max_bytes=1024 * 1024,
        max_redirects=5 if follow else 0,
    )
    result: dict[str, Any] = {
        "url": url,
        "status": response.status,
        "final_url": response.url,
        "ok": response.status < 400,
    }
    if expected:
        result["ok"] = response.status == expected
    return result


@register
class NetworkCheckNode(BaseNode):
    type_name = "network_check"
    display_name = "网络检测"
    description = "检测 HTTP 状态、TCP 端口或 DNS 解析；所有检测共享 SSRF 内网拦截，只允许公网目标。"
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
        if os.environ.get("FLOWORDER_IN_WORKER") != "1":
            from backend.isolate import run_node_isolated

            try:
                timeout = float(self.params.get("timeout") or 10)
            except (TypeError, ValueError):
                timeout = 10.0
            return run_node_isolated(
                "network_check",
                self.params,
                inputs,
                timeout=max(1.0, min(timeout, 120.0)) + 10,
            )
        return self._perform(inputs, context)

    def _perform(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        target = str(self.params.get("target") or "").strip()
        if not target:
            raise ValueError("请填写检测目标")
        timeout = float(self.params.get("timeout") or 10)
        kind = str(self.params.get("check_type") or "http")
        started = time.perf_counter()
        result: dict[str, Any] = {"type": kind, "target": target, "ok": False}
        try:
            if kind == "dns":
                result.update(_check_dns(target))
            elif kind == "tcp":
                port = int(self.params.get("port") or 443)
                result.update(_check_tcp(target, port, timeout))
            else:
                result.update(
                    _check_http(
                        target,
                        timeout,
                        bool(self.params.get("follow_redirects", True)),
                        int(self.params.get("expected_status") or 0),
                    )
                )
        except (SsrfError, TimeoutError, OSError, ValueError) as exc:
            result["error"] = str(exc)
        result["latency_ms"] = int((time.perf_counter() - started) * 1000)
        context.log("", f"网络检测 {kind} {target} → {'可用' if result['ok'] else '不可用'}（{result['latency_ms']} ms）", "info" if result["ok"] else "warning")
        return {"ok": bool(result["ok"]), "result": result}
