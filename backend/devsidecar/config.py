"""DevSidecar core 配置层与「增强模式（overwall）」解锁开关的 Python 移植。

对齐的 Node 源码（只读参考 ``提示词/ds-core-.../core/src``）：

- ``config/index.js``：``defaultConfig`` 结构；``app.metaInfo.id = internal``；
- ``config/local-config-loader.js``：读取用户配置文件、解析失败回退 ``{}``（本模块记录 error 列表）；
- ``modules/plugin/*/config.js`` 与 ``modules/plugin/index.js``：插件注册表、``needUnlock`` 标记；
- ``service-group.js``：``listCatalog(config, {enhancedEnabled})`` 的分组结构；
- ``expose.js`` / ``modules/server/index.js``：``setting.overwall === true`` 才允许增强插件生效。

增强模式解锁键（以源码为准）：``setting.json`` 顶层的 ``overwall`` 布尔字段，且必须严格为
``true``。依据见 ``提示词/dev-sidecar-master/packages/gui/src/background.js`` 的
``readUserSetting`` / ``isOverwallUnlocked`` / ``getVisibleTrayPlugins``，
``bridge/api/backend.js`` 的 ``setting.load``（``overwall == null`` 时归一化为 false），
以及 ``dev-sidecar-master/packages/gui/src/view/pages/index.vue`` 的 ``created``。

设计约定：

- I/O 只发生在 :func:`load_config`；其余函数都是纯函数；
- 不持有全局可变状态，默认配置用 :func:`backend.devsidecar.defaults.default_config` 深拷贝；
- ``load_config`` 返回带 ``errors`` 属性的 dict 子类，调用方既可当配置字典用，也能读错误列表。

已知差异：不支持 ``.json5`` 兼容与 JSON 注释；数组按 JSON 语义整体覆盖，不做 lodash 的
按下标合并；不读取远程配置；``deleteNullItems`` 未执行（保留 null 以表达「用户停用」）。
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Mapping

from .defaults import DEFAULT_GROUP, PLUGIN_DEFAULTS, PLUGIN_KEYS, SETTING_FILE_NAME, default_config
from .service_group import build_service_groups

__all__ = [
    "DEFAULT_GROUP",
    "LoadedConfig",
    "enhanced_enabled",
    "load_config",
    "plugin_catalog",
    "service_groups",
    "unlock_enhanced",
]

#: setting.json 里的增强模式解锁键（源码：``setting.overwall === true``）
UNLOCK_KEY = "overwall"


class LoadedConfig(dict):
    """``load_config`` 的返回值：既是可以直接下标的配置字典，也携带加载错误列表。"""

    errors: list[str]

    def __init__(self, data: Mapping[str, object], errors: list[str] | None = None) -> None:
        super().__init__(data)
        self.errors = list(errors or [])


def _read_setting(path: Path, errors: list[str]) -> object | None:
    """读取 setting.json；文件不存在返回 None，读取/解析失败记为中文错误并返回 None。"""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        errors.append(f"读取配置文件失败：{path}（{exc}）")
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        errors.append(f"解析配置文件失败，不是合法的 JSON：{path}（第 {exc.lineno} 行第 {exc.colno} 列）")
        return None


def _merge(base: dict, override: Mapping[str, object]) -> None:
    """把 override 深合并进 base：对象递归合并，其余类型（含数组/null）整体覆盖。"""
    for key, value in override.items():
        current = base.get(key)
        if isinstance(value, Mapping) and isinstance(current, dict):
            _merge(current, value)
        else:
            base[key] = copy.deepcopy(value)


def load_config(data_dir: str | Path) -> LoadedConfig:
    """读取 ``data_dir/setting.json`` 并合并到内置默认配置之上。

    文件不存在时直接使用内置默认配置；坏 JSON / 读取失败 / 顶层不是对象时回退默认配置，
    并把中文错误信息追加到返回值的 ``errors`` 列表。
    """
    errors: list[str] = []
    config = default_config()
    setting = _read_setting(Path(data_dir) / SETTING_FILE_NAME, errors)
    if setting is not None and not isinstance(setting, dict):
        errors.append(f"配置文件顶层必须是 JSON 对象：{Path(data_dir) / SETTING_FILE_NAME}")
    elif setting is not None:
        _merge(config, setting)
    return LoadedConfig(config, errors)


def enhanced_enabled(config: Mapping[str, object]) -> bool:
    """增强模式是否已解锁：setting.json 顶层 ``overwall`` 必须严格为 true。"""
    return config.get(UNLOCK_KEY) is True


def unlock_enhanced(config: Mapping[str, object], enabled: bool = True) -> dict[str, object]:
    """返回一份解锁/上锁后的新配置（纯函数，不写盘、不改原对象）。"""
    unlocked = copy.deepcopy(dict(config))
    unlocked[UNLOCK_KEY] = bool(enabled)
    return unlocked


def service_groups(config: Mapping[str, object]) -> dict[str, object]:
    """生成服务分组目录，结构对齐 ``service-group.js`` 的 ``listCatalog`` 返回值。"""
    return build_service_groups(config, enhanced_enabled(config))


def _plugin_entry(config: Mapping[str, object], key: str) -> dict[str, object]:
    """取配置里的插件配置；缺失或类型不对时回退插件默认值。"""
    plugin = config.get("plugin")
    entry = plugin.get(key) if isinstance(plugin, Mapping) else None
    return dict(entry) if isinstance(entry, Mapping) else dict(PLUGIN_DEFAULTS.get(key, {}))


def plugin_catalog(config: Mapping[str, object]) -> list[dict[str, object]]:
    """按插件注册顺序生成插件清单：name/path/needUnlock/enabled。

    标记 ``needUnlock`` 的插件（overwall、share）在未解锁增强模式时一律 ``enabled=False``，
    与 ``expose.js`` / ``modules/server/index.js`` 的启动前强制关闭逻辑一致。
    """
    unlocked = enhanced_enabled(config)
    catalog = []
    for key in PLUGIN_KEYS:
        entry = _plugin_entry(config, key)
        need_unlock = entry.get("needUnlock") is True
        enabled = entry.get("enabled") is True and (unlocked or not need_unlock)
        catalog.append(
            {
                "name": entry.get("name") or key,
                "path": f"plugin.{key}",
                "needUnlock": need_unlock,
                "enabled": enabled,
            }
        )
    return catalog
