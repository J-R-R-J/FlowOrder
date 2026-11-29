"""DevSidecar DNS 解析层：DoH（DNS over HTTPS，JSON 接口）与 TTL 缓存。

对齐的 Node 源码（只读参考 ``提示词/ds-core-.../mitmproxy/src/lib/dns``）：

- ``index.js``：``server.dns.providers`` 里 ``https://`` 开头的 provider 走 DoH；
  ``server.dns.mapping`` 把域名映射到某个 provider；``preSetIpList`` 优先于动态解析；
- ``https.js``：DoH 查询兼容 JSON 接口（``application/dns-json``，字段 ``Answer`` /
  ``TTL`` / ``type`` 1=A、28=AAAA）；解析失败时上游回退系统 DNS，这里返回 ``[]``；
- ``base.js``：每个域名一份 IP 缓存，容量有上限（上游默认 1024）。

设计的取舍：

- 只用 JSON DoH 接口（无需构造 wire format，也没有第三方依赖）；默认 provider 使用
  阿里/腾讯/Cloudflare/Google 四个公开 DoH 端点，地址与上游 ``core/src/config`` 的
  语义一致（provider 配置为 ``{server: https://...}``，也支持纯主机名自动补 ``/dns-query``）；
- 上游按 ``familyMapping`` 区分 A/AAAA；这里查询 A 与 AAAA 合并返回（A 在前），
  由调用方按需选路；
- 缓存带 TTL（取应答里最小的 TTL 并夹在 [30, 3600] 秒），失败做 10 秒负缓存，
  容量超限淘汰最久未用的域名；缓存读写在锁内完成，网络请求在锁外；
- 注入 ``client(url, timeout) -> dict`` 让测试完全不联网；默认实现复用
  :func:`backend.safe_http.request`（SSRF 限制 + 大小上限）。
"""

from __future__ import annotations

import ipaddress
import threading
import time
import urllib.parse
from collections import OrderedDict
from typing import Callable, Mapping

from .rules import Rules, load_rules

__all__ = ["DEFAULT_PROVIDERS", "DohResolver"]

#: 默认 DoH provider（上游 provider 形状：``{server: https://...}``）
DEFAULT_PROVIDERS: dict[str, dict[str, str]] = {
    "aliyun": {"server": "https://dns.alidns.com/resolve"},
    "tencent": {"server": "https://doh.pub/dns-query"},
    "cloudflare": {"server": "https://cloudflare-dns.com/dns-query"},
    "google": {"server": "https://dns.google/resolve"},
}

DEFAULT_TIMEOUT = 4.0
DEFAULT_TTL = 300.0
MIN_TTL = 30.0
MAX_TTL = 3600.0
NEGATIVE_TTL = 10.0
DEFAULT_MAX_ENTRIES = 512
MAX_RESPONSE_BYTES = 256 * 1024

#: 支持的记录类型（A=1，AAAA=28）
_RECORD_TYPES: tuple[tuple[str, int], ...] = (("A", 1), ("AAAA", 28))

Client = Callable[[str, float], object]
Clock = Callable[[], float]


def _import_request() -> Callable[..., object]:
    """延迟导入 safe_http，避免 DNS 模块在导入期拉起重型依赖。"""
    from ..safe_http import request

    return request


def default_client(url: str, timeout: float) -> object:
    """默认 DoH 客户端：走 SSRF 安全的 ``safe_http.request``，返回解析后的 JSON。"""
    response = _import_request()(
        url,
        headers={"Accept": "application/dns-json"},
        timeout=timeout,
        max_bytes=MAX_RESPONSE_BYTES,
    )
    return response.json()


def _strip_brackets(value: str) -> str:
    """去掉 IPv6 字面量两边的中括号。"""
    text = value.strip()
    if text.startswith("[") and text.endswith("]"):
        return text[1:-1]
    return text


def ip_literal(host: object) -> str | None:
    """输入是 IP 字面量时返回规范化地址，否则返回 None。"""
    text = _strip_brackets(str(host or ""))
    if not text:
        return None
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        return None


def _normalise_host(host: object) -> str | None:
    """域名归一化；空值或 IP 字面量返回 None（IP 不参与解析）。"""
    text = str(host or "").strip().lower().rstrip(".")
    if not text or ip_literal(text) is not None:
        return None
    return text


def _doh_url(conf: object) -> str | None:
    """单个 provider 的 DoH 端点：仅接受 http(s) 地址，纯主机名补 ``/dns-query``。"""
    if not isinstance(conf, Mapping):
        return None
    server = conf.get("server") or conf.get("host")
    if not isinstance(server, str) or not server.strip():
        return None
    text = server.strip()
    if not text.startswith(("http://", "https://")):
        return None
    scheme, rest = text.split("://", 1)
    if not rest:
        return None
    if "/" not in rest:
        return f"{scheme}://{rest.rstrip('/')}/dns-query"
    return text


def provider_urls(providers: Mapping[str, object]) -> dict[str, str]:
    """把 provider 配置表翻译成 ``名称 -> DoH URL``（跳过非 DoH 条目）。"""
    urls: dict[str, str] = {}
    for name, conf in providers.items():
        url = _doh_url(conf)
        if isinstance(name, str) and name and url:
            urls[name] = url
    return urls


def query_url(endpoint: str, host: str, record: str) -> str:
    """拼接 JSON DoH 查询地址（``?name=...&type=A``）。"""
    query = urllib.parse.urlencode({"name": host, "type": record})
    separator = "&" if urllib.parse.urlsplit(endpoint).query else "?"
    return f"{endpoint}{separator}{query}"


def _answer_ip(item: object) -> str | None:
    """取一条应答记录的 IP：type 必须是 1/28 且 data 是合法地址。"""
    if not isinstance(item, Mapping):
        return None
    if item.get("type") not in (1, 28):
        return None
    data = item.get("data")
    if not isinstance(data, str):
        return None
    return ip_literal(data)


def _answer_ttl(item: object) -> float | None:
    """取一条应答记录的 TTL（秒）；缺失或非法返回 None。"""
    if not isinstance(item, Mapping):
        return None
    value = item.get("TTL")
    if isinstance(value, (int, float)) and value > 0:
        return float(value)
    return None


def _min_ttl(current: float | None, value: float | None) -> float | None:
    """合并多条记录的 TTL，取最小值。"""
    if value is None:
        return current
    if current is None or value < current:
        return value
    return current


def clamp_ttl(ttl: float | None) -> float:
    """把 TTL 夹在 [MIN_TTL, MAX_TTL]；缺失时用默认值。"""
    if ttl is None:
        return DEFAULT_TTL
    return min(MAX_TTL, max(MIN_TTL, ttl))


def parse_answers(payload: object) -> tuple[tuple[str, ...], float | None]:
    """解析 JSON DoH 应答：返回（去重后的 IP 元组, 最小 TTL）。"""
    answers = payload.get("Answer") if isinstance(payload, Mapping) else None
    if not isinstance(answers, list):
        return (), None
    ips: list[str] = []
    ttl: float | None = None
    for item in answers:
        address = _answer_ip(item)
        if address is None:
            continue
        ips.append(address)
        ttl = _min_ttl(ttl, _answer_ttl(item))
    return tuple(dict.fromkeys(ips)), ttl


class DohResolver:
    """按规则选择 DoH provider、带 TTL 缓存与负缓存的解析器（线程安全）。"""

    def __init__(
        self,
        config: Mapping | Rules,
        *,
        client: Client | None = None,
        clock: Clock | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        max_entries: int = DEFAULT_MAX_ENTRIES,
    ) -> None:
        self.rules = config if isinstance(config, Rules) else load_rules(config)
        self._client: Client = client or default_client
        self._clock: Clock = clock or time.monotonic
        self.timeout = max(0.1, float(timeout))
        self.max_entries = max(1, int(max_entries))
        self._lock = threading.Lock()
        self._cache: OrderedDict[str, tuple[float, tuple[str, ...]]] = OrderedDict()
        self._failed: dict[str, float] = {}
        providers: dict[str, Mapping] = dict(DEFAULT_PROVIDERS)
        providers.update(self.rules.providers)
        self.urls = provider_urls(providers)

    # ---- 公共接口 ----

    def resolve(self, host: str) -> list[str]:
        """解析域名；IP 字面量原样返回，任何失败都返回 ``[]``（绝不抛异常）。"""
        try:
            return list(self._resolve(host))
        except (OSError, ValueError, RuntimeError):
            return []
        except Exception:  # noqa: BLE001 - 兜底：注入的 client 可能抛任意异常
            return []

    # ---- 内部实现 ----

    def _resolve(self, host: object) -> tuple[str, ...]:
        literal = ip_literal(host)
        if literal is not None:
            return (literal,)
        name = _normalise_host(host)
        if name is None:
            return ()
        cached = self._cached(name)
        if cached is not None:
            return cached
        return self._lookup(name)

    def _cached(self, name: str) -> tuple[str, ...] | None:
        """命中缓存返回 IP 元组（失败缓存的空元组也算命中），未命中返回 None。"""
        now = self._clock()
        with self._lock:
            entry = self._cache.get(name)
            if entry is not None:
                expires, ips = entry
                if expires > now:
                    self._cache.move_to_end(name)
                    return ips
                del self._cache[name]
            failed_until = self._failed.get(name)
            if failed_until is not None and failed_until > now:
                return ()
        return None

    def _ordered_providers(self, name: str) -> tuple[str, ...]:
        """把 ``dns.mapping`` 命中的 provider 排到最前，其余按注册顺序兜底。"""
        order = list(self.urls)
        mapped = self.rules.provider_for(name)
        if mapped is not None and mapped in order:
            order.remove(mapped)
            order.insert(0, mapped)
        return tuple(order)

    def _lookup(self, name: str) -> tuple[str, ...]:
        for provider in self._ordered_providers(name):
            result = self._query(name, provider)
            if result is not None:
                ips, ttl = result
                self._store(name, ips, clamp_ttl(ttl))
                return ips
        self._store_failure(name)
        return ()

    def _query(self, name: str, provider: str) -> tuple[tuple[str, ...], float | None] | None:
        """查询 A 与 AAAA；没拿到任何 IP 返回 None。"""
        endpoint = self.urls.get(provider)
        if endpoint is None:
            return None
        ips: list[str] = []
        ttl: float | None = None
        for record, _code in _RECORD_TYPES:
            found, record_ttl = self._query_type(name, endpoint, record)
            ips.extend(found)
            ttl = _min_ttl(ttl, record_ttl)
        if not ips:
            return None
        return tuple(dict.fromkeys(ips)), ttl

    def _query_type(self, name: str, endpoint: str, record: str) -> tuple[tuple[str, ...], float | None]:
        """单条 DoH 查询；网络/格式错误都降级为空结果，便于切换下一个 provider。"""
        try:
            payload = self._client(query_url(endpoint, name, record), self.timeout)
        except (OSError, ValueError, RuntimeError, TimeoutError):
            return (), None
        except Exception:  # noqa: BLE001 - 注入的 client 可能抛任意异常
            return (), None
        return parse_answers(payload)

    def _store(self, name: str, ips: tuple[str, ...], ttl: float) -> None:
        now = self._clock()
        with self._lock:
            self._failed.pop(name, None)
            self._cache[name] = (now + ttl, ips)
            self._cache.move_to_end(name)
            while len(self._cache) > self.max_entries:
                self._cache.popitem(last=False)

    def _store_failure(self, name: str) -> None:
        now = self._clock()
        with self._lock:
            self._failed[name] = now + NEGATIVE_TTL
            while len(self._failed) > self.max_entries:
                self._failed.pop(next(iter(self._failed)))
