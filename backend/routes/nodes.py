"""节点注册表相关路由。"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from ..context import AppContext

MAX_CARD_BYTES = 512 * 1024
CARD_KEYS = ("html", "css", "js")
CARD_MEDIA = {
    "html": "text/html; charset=utf-8",
    "css": "text/css; charset=utf-8",
    "js": "application/javascript; charset=utf-8",
}


def _card_file(ctx: AppContext, node_id: str, key: str) -> Path:
    record = ctx.loader.records.get(node_id)
    if record is None or not record.loaded:
        raise HTTPException(status_code=404, detail=f"节点未加载：{node_id}")
    card = record.manifest.get("card")
    if not isinstance(card, dict):
        raise HTTPException(status_code=404, detail="该节点没有自定义卡片")
    raw = card.get(key)
    if not raw:
        raise HTTPException(status_code=404, detail=f"卡片没有声明 {key}")
    base = Path(record.path).resolve()
    target = (base / str(raw)).resolve()
    try:
        target.relative_to(base)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"卡片文件越界：{key}") from exc
    if not target.is_file():
        raise HTTPException(status_code=404, detail=f"卡片文件不存在：{key}")
    try:
        if target.stat().st_size > MAX_CARD_BYTES:
            raise HTTPException(status_code=413, detail=f"卡片文件过大：{key}")
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"读取卡片失败：{exc}") from exc
    return target


def build_router(ctx: AppContext) -> APIRouter:
    router = APIRouter(tags=["nodes"])

    @router.get("/api/nodes")
    def list_nodes() -> dict:
        return {
            "nodes": ctx.registry.manifests(),
            "plugins": ctx.loader.describe(),
            "failures": ctx.loader.failures(),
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
            "mtime": mtime,
            "height": max(120, min(1200, height)),
            "files": files,
        }

    @router.get("/api/nodes/{node_id}/card/{asset}")
    def node_card_asset(node_id: str, asset: str) -> Response:
        if asset not in CARD_KEYS:
            raise HTTPException(status_code=404, detail="未知卡片资源")
        target = _card_file(ctx, node_id, asset)
        try:
            content = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise HTTPException(status_code=500, detail=f"卡片文件不是 UTF-8 文本：{asset}") from exc
        return Response(
            content,
            media_type=CARD_MEDIA[asset],
            headers={"Cache-Control": "no-store"},
        )

    return router
