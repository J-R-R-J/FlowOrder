"""插件 UI 扩展：manifest 声明 + 受限 HTML 读取。

安全模型：
- 只有显式声明 ``permissions: ["ui"]`` 的已启用插件才能提供页面；
- 页面只能是插件目录内的 ``.html`` 文件，禁止符号链接/路径穿越/超大文件；
- 页面通过 iframe ``sandbox="allow-scripts"``（无 same-origin）加载，
  并附带严格 CSP，脚本无法访问宿主 DOM、Cookie 或网络；
- 设置项由前端放进 Shadow DOM，不向文档注入插件 CSS。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .loader import PluginRecord

MAX_UI_BYTES = 256 * 1024
MAX_SETTING_TOTAL_BYTES = 1024 * 1024
SETTING_DIR = "setting"
SETTING_FILES = ("setting.html", "setting.css", "setting.js")
UI_KINDS = ("tab", "settings")
DEFAULT_TITLES = {"tab": "插件页", "settings": "插件设置"}


class PluginUiError(RuntimeError):
    """插件 UI 不可用；status 对应 HTTP 状态码。"""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = int(status)


def _has_ui_permission(data: dict[str, Any]) -> bool:
    permissions = data.get("permissions")
    return isinstance(permissions, list) and "ui" in permissions


def _entry_of(item: Any, kind: str) -> dict[str, str] | None:
    if isinstance(item, str):
        item = {"entry": item}
    if not isinstance(item, dict):
        return None
    entry = str(item.get("entry") or "").strip()
    if not entry:
        return None
    title = str(item.get("title") or DEFAULT_TITLES[kind]).strip() or DEFAULT_TITLES[kind]
    return {"entry": entry, "title": title[:80]}


def ui_entries(manifest: dict[str, Any] | None) -> dict[str, dict[str, str]]:
    """解析 manifest.ui；没有 ui 权限或声明时返回空字典。"""
    data = manifest or {}
    if not _has_ui_permission(data):
        return {}
    raw = data.get("ui")
    if not isinstance(raw, dict):
        return {}
    entries: dict[str, dict[str, str]] = {}
    for kind in UI_KINDS:
        parsed = _entry_of(raw.get(kind), kind)
        if parsed is not None:
            entries[kind] = parsed
    return entries


def _check_record(record: PluginRecord) -> None:
    if not record.enabled or not record.loaded or record.quarantined:
        raise PluginUiError(404, "插件未启用或不可用")


def _resolve_entry(record: PluginRecord, entry: str) -> Path:
    base = record.path.resolve()
    target = (base / entry).resolve()
    try:
        target.relative_to(base)
    except ValueError as exc:
        raise PluginUiError(403, "插件 UI 路径越界") from exc
    if os.path.islink(base / entry):
        raise PluginUiError(403, "插件 UI 不允许符号链接")
    if target.suffix.lower() != ".html":
        raise PluginUiError(403, "插件 UI 只允许 .html 文件")
    if not target.is_file():
        raise PluginUiError(404, "插件 UI 文件不存在")
    return target


def read_ui(record: PluginRecord, kind: str, *, max_bytes: int = MAX_UI_BYTES) -> dict[str, str]:
    """读取插件页面 HTML；任何不满足安全条件的情况都抛 PluginUiError。"""
    if kind not in UI_KINDS:
        raise PluginUiError(404, "未知插件 UI 类型")
    _check_record(record)
    entry = settings_entry(record) if kind == "settings" else ui_entries(record.manifest).get(kind)
    if entry is None:
        raise PluginUiError(404, "插件未声明该 UI")
    if kind == "settings":
        return _read_settings(record, entry, max_bytes)
    target = _resolve_entry(record, entry["entry"])
    size = target.stat().st_size
    if size > max_bytes:
        raise PluginUiError(413, f"插件 UI 文件超过 {max_bytes // 1024} KB 上限")
    try:
        html = target.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise PluginUiError(500, f"插件 UI 读取失败：{exc}") from exc
    return {"html": html, "title": entry["title"]}


def _folder_setting(record: PluginRecord) -> dict[str, str] | None:
    """约定目录 ``setting/setting.html``：未声明权限也可提供设置页。"""
    folder = record.path / SETTING_DIR
    if os.path.islink(folder) or not folder.is_dir():
        return None
    if not (folder / "setting.html").is_file():
        return None
    title = str(record.manifest.get("name") or record.id).strip() or record.id
    return {"entry": f"{SETTING_DIR}/setting.html", "title": title[:80]}


def settings_entry(record: PluginRecord) -> dict[str, str] | None:
    """设置页来源：manifest.ui.settings 优先，其次 setting/ 目录约定。"""
    entry = ui_entries(record.manifest).get("settings")
    if entry is not None:
        return entry
    return _folder_setting(record)


def _read_text(path: Path, *, limit: int) -> str:
    if not path.is_file():
        return ""
    if path.stat().st_size > limit:
        raise PluginUiError(413, f"{path.name} 超过 {limit // 1024} KB 上限")
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise PluginUiError(500, f"插件设置读取失败：{exc}") from exc


def _read_settings(
    record: PluginRecord, entry: dict[str, str], max_bytes: int
) -> dict[str, str]:
    target = _resolve_entry(record, entry["entry"])
    css_path = target.parent / "setting.css"
    js_path = target.parent / "setting.js"
    if os.path.islink(css_path) or os.path.islink(js_path):
        raise PluginUiError(403, "插件设置不允许符号链接")
    css = _read_text(css_path, limit=max_bytes)
    js = _read_text(js_path, limit=max_bytes)
    html = _read_text(target, limit=max_bytes)
    combined = _inline_settings(html, css, js)
    if len(combined.encode("utf-8")) > MAX_SETTING_TOTAL_BYTES:
        raise PluginUiError(413, "插件设置页（含 CSS/JS）超过 1MB 上限")
    return {"html": combined, "title": entry["title"]}


def _inline_settings(html: str, css: str, js: str) -> str:
    """把同目录 setting.css / setting.js 内联进设置页（iframe 内执行）。

    CSS 放 head（不存在则前置），JS 放 body 末尾，保证 DOM 已解析。
    """
    style = "<style>" + css.replace("</style", "<\\/style") + "</style>" if css else ""
    script = "<script>" + js.replace("</script", "<\\/script") + "</script>" if js else ""
    output = html
    if style:
        lowered = output.lower()
        if "</head>" in lowered:
            index = lowered.index("</head>")
            output = output[:index] + style + output[index:]
        else:
            output = style + output
    if script:
        lowered = output.lower()
        if "</body>" in lowered:
            index = lowered.rindex("</body>")
            output = output[:index] + script + output[index:]
        else:
            output = output + script
    return output


def list_tabs(records: Any) -> list[dict[str, str]]:
    """列出可用的插件标签页（只读 manifest，不导入插件）。"""
    return list_ui(records)["tabs"]


def list_ui(records: Any) -> dict[str, list[dict[str, str]]]:
    """列出插件标签页与设置页；只读 manifest，不导入插件。"""
    tabs: list[dict[str, str]] = []
    settings: list[dict[str, str]] = []
    for record in records:
        try:
            _check_record(record)
        except PluginUiError:
            continue
        entries = ui_entries(record.manifest)
        name = str(record.manifest.get("name") or record.id)
        if "tab" in entries:
            tabs.append(
                {
                    "id": record.id,
                    "name": name,
                    "title": entries["tab"]["title"],
                    "url": f"/api/plugins/{record.id}/ui/tab",
                }
            )
        setting = settings_entry(record)
        if setting is not None:
            settings.append(
                {
                    "id": record.id,
                    "name": name,
                    "title": setting["title"],
                    "url": f"/api/plugins/{record.id}/ui/settings",
                }
            )
    return {
        "tabs": sorted(tabs, key=lambda item: item["id"]),
        "settings": sorted(settings, key=lambda item: item["id"]),
    }


def csp_headers() -> dict[str, str]:
    return {
        "Content-Security-Policy": (
            "default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
            "font-src data:; script-src 'unsafe-inline'; connect-src 'none'; "
            "form-action 'none'; base-uri 'none'; frame-ancestors 'self'"
        ),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cross-Origin-Resource-Policy": "same-origin",
        "Cache-Control": "no-store, max-age=0",
    }


__all__ = [
    "MAX_SETTING_TOTAL_BYTES",
    "MAX_UI_BYTES",
    "PluginUiError",
    "csp_headers",
    "list_tabs",
    "list_ui",
    "read_ui",
    "settings_entry",
    "ui_entries",
]
