"""节点注册表相关路由。"""

from __future__ import annotations

import mimetypes
import sys
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from ..context import AppContext

MAX_CARD_BYTES = 512 * 1024
# 插件可以携带脚本、DLL、图片等运行期文件；卡片资源仍单独限制为 512KB。
MAX_ASSET_BYTES = 64 * 1024 * 1024
CARD_KEYS = ("html", "css", "js")
CARD_MEDIA = {
    "html": "text/html; charset=utf-8",
    "css": "text/css; charset=utf-8",
    "js": "application/javascript; charset=utf-8",
}
TEXT_ASSET_SUFFIXES = {
    ".bat": "text/plain; charset=utf-8",
    ".cmd": "text/plain; charset=utf-8",
    ".ps1": "text/plain; charset=utf-8",
    ".psl": "text/plain; charset=utf-8",
    ".py": "text/x-python; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}


def _record(ctx: AppContext, node_id: str):
    record = ctx.loader.records.get(node_id)
    if record is None or not record.loaded:
        raise HTTPException(status_code=404, detail=f"节点未加载：{node_id}")
    return record


def _plugin_file(ctx: AppContext, node_id: str, raw_path: str, *, limit: int, label: str) -> Path:
    """把插件目录内的相对路径解析成真实文件，阻止越界与符号链接逃逸。"""
    record = _record(ctx, node_id)
    text = str(raw_path or "").strip().replace("\\", "/")
    if not text or text.startswith("/") or text.startswith("~"):
        raise HTTPException(status_code=400, detail=f"{label}路径不合法")
    base = Path(record.path).resolve()
    target = (base / text).resolve()
    try:
        target.relative_to(base)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"{label}路径越界") from exc
    if not target.is_file():
        raise HTTPException(status_code=404, detail=f"{label}不存在：{text}")
    try:
        size = target.stat().st_size
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"读取{label}失败：{exc}") from exc
    if size > limit:
        raise HTTPException(
            status_code=413,
            detail=f"{label}过大：{size} 字节（上限 {limit // 1024 // 1024} MB）",
        )
    return target


def _card_file(ctx: AppContext, node_id: str, key: str) -> Path:
    record = _record(ctx, node_id)
    card = record.manifest.get("card")
    if not isinstance(card, dict):
        raise HTTPException(status_code=404, detail="该节点没有自定义卡片")
    raw = card.get(key)
    if not raw:
        raise HTTPException(status_code=404, detail=f"卡片没有声明 {key}")
    return _plugin_file(ctx, node_id, str(raw), limit=MAX_CARD_BYTES, label=f"卡片文件 {key}")


def _asset_media(path: Path) -> str:
    media, _ = mimetypes.guess_type(path.name)
    if media:
        return media
    return TEXT_ASSET_SUFFIXES.get(path.suffix.lower(), "application/octet-stream")


def _asset_response(path: Path) -> Response:
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"读取插件资源失败：{exc}") from exc
    return Response(
        data,
        media_type=_asset_media(path),
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _newest_mtime(base: Path, limit: int = 4000) -> float:
    newest = 0.0
    try:
        for index, item in enumerate(base.rglob("*")):
            if index > limit:
                break
            if item.is_file():
                try:
                    newest = max(newest, item.stat().st_mtime)
                except OSError:
                    continue
    except OSError:
        return newest
    return newest


def build_router(ctx: AppContext) -> APIRouter:
    router = APIRouter(tags=["nodes"])

    @router.get("/api/nodes")
    def list_nodes() -> dict:
        return {
            "nodes": ctx.registry.manifests(),
            "plugins": ctx.loader.describe(),
            "failures": ctx.loader.failures(),
            "runtime": {
                "python": sys.version.split()[0],
                "implementation": sys.implementation.name,
                "abi": getattr(sys.implementation, "cache_tag", ""),
                "platform": sys.platform,
                "frozen": bool(getattr(sys, "frozen", False)),
                "plugin_libs": str(ctx.paths.plugin_libs_dir),
            },
        }

    @router.get("/api/nodes/{node_id}/card")
    def node_card(node_id: str) -> dict:
        """返回插件声明的 card.html/css/js；文件必须位于插件目录内。"""
        record = ctx.loader.records.get(node_id)
        if record is None or not record.loaded:
            raise HTTPException(status_code=404, detail=f"节点未加载：{node_id}")
        card = record.manifest.get("card")
        if not isinstance(card, dict):
            raise HTTPException(status_code=404, detail="该节点没有自定义卡片")
        files: dict[str, str] = {}
        mtime = 0.0
        for key in CARD_KEYS:
            if not card.get(key):
                continue
            target = _card_file(ctx, node_id, key)
            try:
                stat = target.stat()
                files[key] = target.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise HTTPException(status_code=500, detail=f"卡片文件不是 UTF-8 文本：{key}") from exc
            mtime = max(mtime, stat.st_mtime)
        if not files:
            raise HTTPException(status_code=404, detail="自定义卡片没有 html/css/js 文件")
        try:
            height = int(card.get("height") or 200)
        except (TypeError, ValueError):
            height = 200
        return {
            "id": node_id,
            "version": str(record.manifest.get("version") or "1.0.0"),
            "mtime": max(mtime, _newest_mtime(Path(record.path))),
            "height": max(120, min(1200, height)),
            "files": files,
        }

    @router.get("/api/nodes/{node_id}/card/{asset_path:path}")
    def node_card_asset(node_id: str, asset_path: str) -> Response:
        """卡片声明文件与卡片目录内的相对资源（图片、字体、helper.js 等）。"""
        record = _record(ctx, node_id)
        card = record.manifest.get("card")
        declared = asset_path in CARD_KEYS and isinstance(card, dict) and card.get(asset_path)
        if declared:
            target = _card_file(ctx, node_id, asset_path)
            try:
                content = target.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise HTTPException(status_code=500, detail=f"卡片文件不是 UTF-8 文本：{asset_path}") from exc
            return Response(
                content,
                media_type=CARD_MEDIA[asset_path],
                headers={"Cache-Control": "no-store"},
            )
        target = _plugin_file(
            ctx, node_id, asset_path, limit=MAX_ASSET_BYTES, label="插件资源"
        )
        return _asset_response(target)

    @router.get("/api/nodes/{node_id}/asset/{asset_path:path}")
    def node_asset(node_id: str, asset_path: str) -> Response:
        """通用插件资源：脚本、DLL、图片、数据文件等，全部限制在插件目录内。"""
        target = _plugin_file(
            ctx, node_id, asset_path, limit=MAX_ASSET_BYTES, label="插件资源"
        )
        return _asset_response(target)

    return router
