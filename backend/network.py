"""网络出口与代理。

代理密码不进入 config；由 SecretStore 管理，构建 opener 时临时拼接。
"""

from __future__ import annotations

import logging
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .config import NetworkConfig
from .secrets import SecretStore

log = logging.getLogger("floworder.network")

PROXY_SECRET_NAME = "proxy_password"


def _with_auth(url: str, username: str, password: str) -> str:
    if not username or not password:
        return url
    parsed = urllib.parse.urlsplit(url if "://" in url else f"http://{url}")
    netloc = f"{urllib.parse.quote(username, safe='')}:{urllib.parse.quote(password, safe='')}@{parsed.hostname or ''}"
    if parsed.port:
        netloc += f":{parsed.port}"
    return urllib.parse.urlunsplit((parsed.scheme or "http", netloc, parsed.path, parsed.query, parsed.fragment))


def proxy_urls(config: NetworkConfig, secrets: SecretStore) -> dict[str, str]:
    if config.proxy_mode == "none":
        return {}
    if config.proxy_mode == "system":
        return {}
    password = secrets.get(PROXY_SECRET_NAME) if config.use_proxy_password else ""
    proxies: dict[str, str] = {}
    if config.http_proxy.strip():
        proxies["http"] = _with_auth(config.http_proxy.strip(), config.proxy_username, password)
    if config.https_proxy.strip():
        proxies["https"] = _with_auth(config.https_proxy.strip(), config.proxy_username, password)
    return proxies


class _ConfigProxyHandler(urllib.request.ProxyHandler):
    """手动代理时遵循设置中的 no_proxy，而不是只看系统环境变量。"""

    def __init__(self, proxies: dict[str, str], no_proxy: str) -> None:
        super().__init__(proxies)
        self._bypass = [
            item.strip().lower().lstrip("*")
            for item in str(no_proxy or "").replace(";", ",").split(",")
            if item.strip()
        ]

    def proxy_open(self, req, proxy, type):  # noqa: ANN001, A003
        host = (req.host or "").split(":", 1)[0].lower()
        for item in self._bypass:
            item = item.lstrip(".")
            if not item:
                continue
            if host == item or host.endswith("." + item):
                return None
        return super().proxy_open(req, proxy, type)


def build_opener(config: NetworkConfig, secrets: SecretStore) -> urllib.request.OpenerDirector:
    if config.proxy_mode == "none":
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    if config.proxy_mode == "manual":
        return urllib.request.build_opener(
            _ConfigProxyHandler(proxy_urls(config, secrets), config.no_proxy)
        )
    return urllib.request.build_opener()


def network_public(config: NetworkConfig, secrets: SecretStore) -> dict[str, Any]:
    proxies = proxy_urls(config, secrets)
    safe_proxies = {}
    for key, value in proxies.items():
        parsed = urllib.parse.urlsplit(value)
        host = parsed.hostname or ""
        port = f":{parsed.port}" if parsed.port else ""
        safe_proxies[key] = f"{parsed.scheme}://{host}{port}"
    return {
        "proxy_mode": config.proxy_mode,
        "http_proxy": config.http_proxy,
        "https_proxy": config.https_proxy,
        "no_proxy": config.no_proxy,
        "proxy_username": config.proxy_username,
        "password_configured": secrets.has(PROXY_SECRET_NAME),
        "effective": safe_proxies,
        "system_proxies": urllib.request.getproxies(),
    }


def describe_error(exc: BaseException) -> str:
    """把 urllib 的异常压缩成用户能读懂的文本，且不包含请求头。"""
    if isinstance(exc, urllib.error.HTTPError):
        body = ""
        try:
            body = exc.read(4000).decode("utf-8", errors="replace")
        except Exception:
            pass
        return f"HTTP {exc.code}：{body[:800] or exc.reason}"
    if isinstance(exc, urllib.error.URLError):
        return f"网络错误：{exc.reason}"
    return f"{type(exc).__name__}: {exc}"
