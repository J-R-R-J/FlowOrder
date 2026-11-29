"""服务分组：对齐 ``core/src/service-group.js`` 的 ``listCatalog`` / ``buildGroups``。

输出结构与源码一致（只保留代理模块会用到的字段）::

    {
      "groups": [{"name": 组名, "items": [item, ...]}, ...],
      "enhanced": {"enabled": bool, "groups": [{"name": ..., "items": [...]}]},
    }

其中 item 为 ``{id, name, group, parts, enabled, partial}``，part 为
``{section, label, type, path, key/value, enabled}``。配置路径 ``path`` 按源码放在
part 上（源码 item 上并没有 path 字段）。

已知差异：源码的组名来自 ``config.json`` 的 ``//`` 注释，纯 JSON 的 setting.json
没有注释，因此这里所有条目都落在默认组「未分组」。
"""

from __future__ import annotations

from typing import Mapping

from .defaults import DEFAULT_GROUP, ENHANCED_SECTIONS, SECTIONS


def _get(config: Mapping[str, object], path: tuple[str, ...]) -> object:
    """按路径取配置值，任意一层不是对象时返回 None（不抛异常）。"""
    current: object = config
    for key in path:
        if not isinstance(current, Mapping):
            return None
        current = current.get(key)
    return current


def _is_enabled_value(value: object) -> bool:
    """与源码 isEnabledValue 一致：未定义/null 视为停用，false 值视为停用。"""
    return value is not None and value is not False and value != "false"


def _add_part(items: dict[str, dict], part: dict) -> None:
    """把同一个服务的配置项（part）挂到对应 item 上。"""
    prefix = part.pop("_prefix")
    name = part.pop("_name")
    item_id = f"{prefix}{name}"
    item = items.get(item_id)
    if item is None:
        item = {"id": item_id, "name": name, "group": DEFAULT_GROUP, "parts": []}
        items[item_id] = item
    item["parts"].append(part)


def _collect_map(config: Mapping[str, object], section: Mapping[str, object], prefix: str, items: dict) -> None:
    values = _get(config, section["path"])
    if not isinstance(values, Mapping):
        return
    key_prefix = section.get("keyPrefix")
    for key, value in values.items():
        name = key[len(key_prefix):] if isinstance(key_prefix, str) and key.startswith(key_prefix) else key
        part = {
            "_prefix": prefix,
            "_name": name,
            "section": section["name"],
            "label": section["label"],
            "type": "mapKey",
            "path": list(section["path"]),
            "key": key,
            "value": value,
            "enabled": _is_enabled_value(value),
        }
        _add_part(items, part)


def _collect_array(config: Mapping[str, object], section: Mapping[str, object], prefix: str, items: dict) -> None:
    values = _get(config, section["path"])
    if not isinstance(values, (list, tuple)):
        return
    for value in values:
        if value is None:
            continue
        part = {
            "_prefix": prefix,
            "_name": str(value),
            "section": section["name"],
            "label": section["label"],
            "type": "arrayItem",
            "path": list(section["path"]),
            "value": value,
            "enabled": True,  # 数组里的条目存在即启用
        }
        _add_part(items, part)


def collect_items(config: Mapping[str, object], sections, section_prefix: str) -> dict[str, dict]:
    """收集某个分区下的所有服务（源码 collectItems 的简化版）。"""
    items: dict[str, dict] = {}
    for section in sections:
        if section["type"] == "map":
            _collect_map(config, section, section_prefix, items)
        else:
            _collect_array(config, section, section_prefix, items)
    for item in items.values():
        _finalize_item(item)
    return items


def _finalize_item(item: dict) -> None:
    """计算服务级开关：任意配置项启用即启用；部分启用时标记 partial。"""
    parts = item["parts"]
    item["enabled"] = any(part["enabled"] is True for part in parts)
    item["partial"] = item["enabled"] and any(part["enabled"] is not True for part in parts)


def build_groups(items: Mapping[str, dict]) -> list[dict]:
    """按源码 buildGroups：组按首次出现顺序排列，「未分组」固定最后，组内按名称排序。"""
    buckets: dict[str, list[dict]] = {}
    for item in items.values():
        buckets.setdefault(item["group"] or DEFAULT_GROUP, []).append(item)
    names = [name for name in buckets if name != DEFAULT_GROUP]
    if DEFAULT_GROUP in buckets:
        names.append(DEFAULT_GROUP)
    return [{"name": name, "items": sorted(buckets[name], key=lambda item: item["name"])} for name in names]


def build_service_groups(config: Mapping[str, object], enhanced_enabled: bool) -> dict[str, object]:
    """纯函数：按增强模式开关生成服务分组目录（不读写磁盘）。"""
    groups = build_groups(collect_items(config, SECTIONS, "service::"))
    enhanced_groups = []
    if enhanced_enabled is True:
        enhanced_groups = build_groups(collect_items(config, ENHANCED_SECTIONS, "overwall::"))
    return {"groups": groups, "enhanced": {"enabled": enhanced_enabled is True, "groups": enhanced_groups}}
