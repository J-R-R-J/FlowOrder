"""DevSidecar 规则层：域名匹配、路由决策与插件规则合并（纯逻辑，无 I/O）。

对齐的 Node 源码（只读参考 ``提示词/ds-core-.../``）：

- ``core/src/config/index.js``：``server.intercepts`` / ``whiteList`` / ``preSetIpList`` /
  ``dns.providers`` / ``dns.mapping`` 的默认结构；``proxy.excludeIpList`` 的语义
  （``true`` 才排除，``null``/``false`` 表示「用户显式不排除」）；
- ``mitmproxy/src/utils/util.match.js``：``domainMapRegexply`` 把域名模式转成
  ``^...$`` 正则（``.`` 转义、``*`` 转 ``.*``）；``matchHostname`` 的优先级
  （精确匹配 → ``*.host`` → ``*host`` → 其余模式按插入顺序）；
- ``mitmproxy/src/lib/interceptor/impl/req/{abort,sni,proxy}.js``：拦截规则里的
  ``abort`` / ``sni`` / ``proxy`` 字段含义；
- ``core/src/modules/server/index.js``：启动前把「已启用插件」的 ``intercepts`` /
  ``dns`` 合并进 ``server`` 配置（插件覆盖同名项）；
- ``core/src/modules/plugin/overwall/config.js`` 与 ``.../overwall/index.js``：
  增强模式的 ``targets`` 表示「这些域名走增强服务器」，``server`` 的第一台服务器是主服务器；
- ``core/src/modules/plugin/git/config.js``：``setting.noProxyUrls`` 表示这些地址不走代理。

设计的取舍（与上游的差异）：

- 上游在 MITM 层按「域名 + 路径正则」匹配拦截器；Python 端没有 TLS 解密，因此本模块
  只保留**域名级**路由：同一域名下多条路径规则按 ``block > proxy > direct`` 取最严格的一条，
  并把 ``sni`` 记录在 :class:`Route` 里（无 MITM 时无法改写 SNI，见 docs 的「仍未移植」）；
- 上游 ``whiteList`` 表示「跳过 MITM 直连」，这里与 ``proxy.excludeIpList``、git 的
  ``noProxyUrls`` 一起并入 :attr:`Rules.exclude`（命中即直连）；
- 插件规则只镜像声明式数据（overwall 的 targets、git 的 noProxyUrls），不启动任何进程；
- 内置默认排除项（本机/内网/国内域名）在上游属于默认配置；这里作为常量兜底，
  与 setting.json 的排除项取并集。

返回 :class:`Rules` 的所有入口都不会因为配置畸形而抛异常：非法条目被忽略。
"""

from __future__ import annotations

import fnmatch
import urllib.parse
from dataclasses import dataclass, field
from typing import Mapping

from .config import enhanced_enabled, plugin_catalog

__all__ = [
    "BUILTIN_EXCLUDE",
    "Route",
    "Rules",
    "glob_match",
    "load_rules",
]

#: 路由动作：直连 / 拦截（403）/ 经上游代理
ACTIONS: tuple[str, str, str] = ("direct", "block", "proxy")

#: 命中多条规则时的优先级：越靠前越严格
_PRECEDENCE: dict[str, int] = {"block": 0, "proxy": 1, "direct": 2}

#: 上游默认配置里的本机/内网/国内域名排除项（``proxy.excludeIpList`` 的代表性子集）
BUILTIN_EXCLUDE: tuple[str, ...] = (
    "localhost",
    "localhost.*",
    "127.*.*.*",
    "10.*.*.*",
    "192.168.*.*",
    "*.cn",
    "cn.*",
    "test.*",
)


@dataclass(frozen=True)
class Route:
    """某个域名的路由决策。

    - ``action``：``direct`` 直连、``block`` 直接返回 403、``proxy`` 经上游代理；
    - ``provider``：``proxy`` 动作使用的上游标识（overwall 主服务器域名或规则里的 proxy 目标）；
    - ``sni``：上游拦截规则里的 SNI 改写值（仅记录，无 MITM 时无法生效）；
    - ``preset_ips``：``server.preSetIpList`` 命中的预设 IP（直连时优先尝试）。
    """

    action: str = "direct"
    provider: str | None = None
    sni: str | None = None
    preset_ips: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.action not in ACTIONS:
            raise ValueError(f"未知的路由动作：{self.action!r}")


def _normalise_host(value: object) -> str:
    """统一域名格式：去空白、转小写、去掉末尾的点（FQDN 写法）。"""
    return str(value or "").strip().lower().rstrip(".")


def glob_match(pattern: str, host: str) -> bool:
    """域名通配匹配：``*.cn`` / ``cn.*`` / ``*google*``，大小写不敏感。

    与上游 ``domainRegexply`` + ``RegExp`` 的语义一致（``.`` 转义、``*`` 转 ``.*``），
    但用 :func:`fnmatch.fnmatchcase` 实现，不会出现正则回溯爆炸。
    """
    if not pattern or not host:
        return False
    text = pattern.strip().lower()
    if text.startswith("."):
        # 上游把 ``.example.com`` 归一化为 ``*.example.com``
        text = "*" + text
    return fnmatch.fnmatchcase(_normalise_host(host), text)


def _is_on(value: object) -> bool:
    """配置开关的真值判断：``false``/``null``/``0``/``"false"``/``"0"`` 视为停用。"""
    return value is not None and value is not False and value != "false" and value != "0"


def _mapping(value: object) -> Mapping[str, object]:
    """把可能不是对象的配置值安全地当成映射返回。"""
    return value if isinstance(value, Mapping) else {}


def _match_table(table: Mapping[str, object], host: str) -> object | None:
    """按上游 ``matchHostname`` 的优先级在模式表里取第一个命中的值。"""
    if host in table:
        return table[host]
    for pattern, value in table.items():
        if isinstance(pattern, str) and glob_match(pattern, host):
            return value
    return None


def _merge_intercepts(target: dict[str, Mapping], raw: object) -> None:
    """把一层 ``host -> {路径正则: 规则}`` 的拦截配置合并进 target（后写覆盖）。"""
    for host, path_rules in _mapping(raw).items():
        if isinstance(host, str) and host and isinstance(path_rules, Mapping):
            target[host] = path_rules


def _enabled_ips(values: object) -> tuple[str, ...]:
    """把预置 IP 表（``{ip: true}``）转成启用 IP 的元组。"""
    if not isinstance(values, Mapping):
        return ()
    return tuple(
        str(address) for address, enabled in values.items() if isinstance(address, str) and _is_on(enabled)
    )


def _preset_map(raw: object) -> dict[str, tuple[str, ...]]:
    """归一化 ``server.preSetIpList``：``{域名模式: (IP, ...)}``。"""
    presets: dict[str, tuple[str, ...]] = {}
    for pattern, values in _mapping(raw).items():
        ips = _enabled_ips(values)
        if isinstance(pattern, str) and pattern and ips:
            presets[pattern] = ips
    return presets


def _route_from_rule(rule: object, preset_ips: tuple[str, ...]) -> Route | None:
    """把一条路径级拦截规则翻译成域名级路由；``null``/非对象表示停用。"""
    if not isinstance(rule, Mapping):
        return None
    if _is_on(rule.get("abort")):
        return Route(action="block", preset_ips=preset_ips)
    sni = rule.get("sni")
    sni = sni if isinstance(sni, str) else None
    proxy = rule.get("proxy")
    if isinstance(proxy, str) and proxy.strip():
        return Route(action="proxy", provider=proxy.strip(), sni=sni, preset_ips=preset_ips)
    return Route(action="direct", sni=sni, preset_ips=preset_ips)


def _host_route(path_rules: object, preset_ips: tuple[str, ...]) -> Route | None:
    """同一域名的多条路径规则取最严格动作（block > proxy > direct）。"""
    if not isinstance(path_rules, Mapping):
        return None
    best: Route | None = None
    for rule in path_rules.values():
        route = _route_from_rule(rule, preset_ips)
        if route is None:
            continue
        if best is None or _PRECEDENCE[route.action] < _PRECEDENCE[best.action]:
            best = route
    return best


def _routes_for(intercepts: Mapping[str, Mapping], presets: Mapping[str, tuple[str, ...]]) -> dict[str, Route]:
    """把 ``host -> 路径规则`` 的拦截表批量翻译成 ``host -> Route``。"""
    routes: dict[str, Route] = {}
    for host, path_rules in intercepts.items():
        ips = _matched_presets(presets, host)
        route = _host_route(path_rules, ips)
        if route is not None:
            routes[host] = route
    return routes


def _matched_presets(presets: Mapping[str, tuple[str, ...]], host: str) -> tuple[str, ...]:
    """取域名命中的预设 IP 列表。"""
    value = _match_table(dict(presets), _normalise_host(host))
    return value if isinstance(value, tuple) else ()


def _dns_mapping(raw: object) -> dict[str, str]:
    """归一化 ``dns.mapping``：值可以是 DNS 名称字符串，也可以是 ``{dnsName}`` 对象。"""
    mapping: dict[str, str] = {}
    for host, value in _mapping(raw).items():
        name = value if isinstance(value, str) else value.get("dnsName") if isinstance(value, Mapping) else None
        if isinstance(host, str) and host and isinstance(name, str) and name:
            mapping[host] = name
    return mapping


def _provider_entry(conf: object) -> dict[str, object] | None:
    """校验单个 DNS provider 配置：必须有字符串 server/host。"""
    if not isinstance(conf, Mapping):
        return None
    server = conf.get("server") or conf.get("host")
    if not isinstance(server, str) or not server.strip():
        return None
    return dict(conf)


def _providers(raw: object) -> dict[str, dict[str, object]]:
    """归一化 ``dns.providers``：忽略缺少 server/host 的条目。"""
    providers: dict[str, dict[str, object]] = {}
    for name, conf in _mapping(raw).items():
        entry = _provider_entry(conf)
        if isinstance(name, str) and name and entry is not None:
            providers[name] = entry
    return providers


def _patterns(table: object) -> tuple[str, ...]:
    """取表里「启用」的模式键（``{pattern: true}``）。"""
    if not isinstance(table, Mapping):
        return ()
    return tuple(str(key) for key, value in table.items() if isinstance(key, str) and key and _is_on(value))


def _host_of_url(value: str) -> str | None:
    """把 ``https://gitee.com`` 之类的地址归一化成主机名。"""
    text = value.strip()
    parsed = urllib.parse.urlsplit(text)
    if parsed.hostname:
        return parsed.hostname
    return text or None


def _no_proxy_patterns(entry: Mapping[str, object]) -> tuple[str, ...]:
    """git 插件的 ``setting.noProxyUrls``：这些地址不走代理（直连）。"""
    setting = _mapping(entry.get("setting"))
    urls = setting.get("noProxyUrls")
    if isinstance(urls, Mapping):
        hosts = (_host_of_url(str(key)) for key, enabled in urls.items() if _is_on(enabled))
        return tuple(host for host in hosts if host)
    if isinstance(urls, (list, tuple)):
        hosts = (_host_of_url(item) for item in urls if isinstance(item, str))
        return tuple(host for host in hosts if host)
    return ()


def _overwall_provider(entry: Mapping[str, object]) -> str:
    """增强模式主服务器标识：``server`` 的第一台服务器域名，缺省用 ``overwall``。"""
    server = entry.get("server")
    if isinstance(server, Mapping) and server:
        return str(next(iter(server)))
    return "overwall"


def _overwall_routes(entry: Mapping[str, object]) -> dict[str, Mapping[str, object]]:
    """增强模式的 ``targets``：启用的域名一律经上游代理。"""
    targets = entry.get("targets")
    if not isinstance(targets, Mapping):
        return {}
    provider = _overwall_provider(entry)
    return {
        pattern: {"*": {"proxy": provider}}
        for pattern, enabled in targets.items()
        if isinstance(pattern, str) and pattern and _is_on(enabled)
    }


def _plugin_rules_for(key: str, entry: Mapping[str, object]) -> tuple[dict[str, Mapping], tuple[str, ...]]:
    """单个已启用插件贡献的（拦截规则, 直连排除项）。"""
    if key == "overwall":
        return _overwall_routes(entry), ()
    if key == "git":
        return {}, _no_proxy_patterns(entry)
    return {}, ()


def _enabled_plugin_entries(config: Mapping[str, object]) -> dict[str, Mapping[str, object]]:
    """按 ``plugin_catalog`` 的启用判定（含 needUnlock 解锁门槛）取插件配置。"""
    plugin = _mapping(config.get("plugin"))
    names = [
        str(item.get("path", "")).split(".", 1)[-1]
        for item in plugin_catalog(config)
        if item.get("enabled") is True
    ]
    entries: dict[str, Mapping[str, object]] = {}
    for name in names:
        entry = plugin.get(name)
        if isinstance(entry, Mapping):
            entries[name] = entry
    return entries


def _plugin_contributions(
    config: Mapping[str, object],
) -> tuple[dict[str, Mapping], tuple[str, ...], dict[str, Mapping[str, int]]]:
    """汇总所有已启用插件的规则贡献与统计（供 /api/devsidecar/rules 展示）。"""
    intercepts: dict[str, Mapping] = {}
    exclude: list[str] = []
    summary: dict[str, Mapping[str, int]] = {}
    entries = _enabled_plugin_entries(config)
    if not enhanced_enabled(config):
        # 与上游 server/index.js 一致：setting.json 未解锁增强模式时 overwall 插件不生效
        entries.pop("overwall", None)
    for key, entry in entries.items():
        routes, no_proxy = _plugin_rules_for(key, entry)
        intercepts.update(routes)
        exclude.extend(no_proxy)
        summary[key] = {"routes": len(routes), "exclude": len(no_proxy)}
    return intercepts, tuple(dict.fromkeys(exclude)), summary


@dataclass(frozen=True)
class Rules:
    """一次加载后不可变的规则快照。"""

    intercepts: Mapping[str, Route] = field(default_factory=dict)
    dns_mapping: Mapping[str, str] = field(default_factory=dict)
    providers: Mapping[str, Mapping[str, object]] = field(default_factory=dict)
    exclude: tuple[str, ...] = ()
    plugin_rules: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
    preset_ips: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def is_excluded(self, host: str) -> bool:
        """命中的排除项（本机/内网/国内域名/白名单）一律直连。"""
        name = _normalise_host(host)
        return bool(name) and any(glob_match(pattern, name) for pattern in self.exclude)

    def route_for(self, host: str) -> Route:
        """域名 -> 路由决策；没有规则时为直连，并带上命中的预设 IP。"""
        name = _normalise_host(host)
        if not name:
            return Route()
        if self.is_excluded(name):
            return Route(preset_ips=_matched_presets(self.preset_ips, name))
        route = _match_table(dict(self.intercepts), name)
        if isinstance(route, Route):
            return route
        return Route(preset_ips=_matched_presets(self.preset_ips, name))

    def provider_for(self, host: str) -> str | None:
        """域名 -> 命中的 DNS provider 名称（不存在时返回 None）。"""
        name = _normalise_host(host)
        if not name:
            return None
        provider = _match_table(dict(self.dns_mapping), name)
        if isinstance(provider, str) and provider in self.providers:
            return provider
        return None

    def summary(self, limit: int = 20) -> dict[str, object]:
        """给路由接口用的摘要：只含数量与少量主机名，不含任何秘密。"""
        return {
            "intercepts": {"count": len(self.intercepts), "hosts": list(self.intercepts)[:limit]},
            "dns_mapping": {"count": len(self.dns_mapping), "hosts": list(self.dns_mapping)[:limit]},
            "providers": sorted(self.providers),
            "exclude": {"count": len(self.exclude), "patterns": list(self.exclude)[:limit]},
            "preset_ips": {"count": len(self.preset_ips), "hosts": list(self.preset_ips)[:limit]},
            "plugins": {key: dict(value) for key, value in self.plugin_rules.items()},
        }


def load_rules(config_data: Mapping) -> Rules:
    """从合并后的配置构建规则快照：内置默认 < setting.json < 已启用插件。

    ``config_data`` 不是对象时返回空规则；任何畸形条目都被忽略，不抛异常。
    """
    config = config_data if isinstance(config_data, Mapping) else {}
    server = _mapping(config.get("server"))
    dns = _mapping(server.get("dns"))
    intercept_map: dict[str, Mapping] = {}
    _merge_intercepts(intercept_map, server.get("intercepts"))
    plugin_intercepts, plugin_exclude, plugin_rules = _plugin_contributions(config)
    _merge_intercepts(intercept_map, plugin_intercepts)
    presets = _preset_map(server.get("preSetIpList"))
    exclude = tuple(
        dict.fromkeys(
            BUILTIN_EXCLUDE
            + _patterns(_mapping(config.get("proxy")).get("excludeIpList"))
            + _patterns(server.get("whiteList"))
            + plugin_exclude
        )
    )
    return Rules(
        intercepts=_routes_for(intercept_map, presets),
        dns_mapping=_dns_mapping(dns.get("mapping")),
        providers=_providers(dns.get("providers")),
        exclude=exclude,
        plugin_rules=plugin_rules,
        preset_ips=presets,
    )
