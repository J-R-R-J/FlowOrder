"""文件上传、下载、预览与“用默认应用打开”。"""

from __future__ import annotations

import mimetypes
import os
import subprocess
import sys
import webbrowser
from urllib.parse import quote, urlparse

from fastapi import APIRouter, Body, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from ..context import AppContext
from ..file_shell import describe as describe_default_app
from ..file_shell import icon_png
from ..files import FileError, download_target, recent_files, resolve_input, save_upload

MAX_PREVIEW_BYTES = 50 * 1024 * 1024


class UploadRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    filename: str = Field(default="file")
    data: str = Field(min_length=1)


class OpenRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    path: str = Field(min_length=1, max_length=4096)


class OpenUrlRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    url: str = Field(min_length=1, max_length=2048)


def build_router(ctx: AppContext) -> APIRouter:
    router = APIRouter(tags=["files"])

    @router.post("/api/files/upload")
    def upload(payload: UploadRequest = Body(...)) -> dict:
        try:
            result = save_upload(ctx.paths, ctx.config, payload.filename, payload.data)
        except FileError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"文件写入失败：{exc}") from exc
        return {"ok": True, "file": result}

    @router.get("/api/files")
    def list_files(limit: int = Query(default=30, ge=1, le=200)) -> dict:
        return {"files": recent_files(ctx.paths, limit)}

    @router.get("/api/files/download")
    def download(path: str = Query(..., min_length=1)) -> FileResponse:
        try:
            target = download_target(ctx.paths, path)
        except FileError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return FileResponse(target, filename=target.name)

    @router.get("/api/files/preview")
    def preview(path: str = Query(..., min_length=1)) -> FileResponse:
        """浏览器内联预览图片；download 端点仍保留下载文件名。"""
        try:
            target = download_target(ctx.paths, path)
        except FileError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        media_type = mimetypes.guess_type(target.name)[0] or ""
        if not media_type.startswith("image/") or media_type == "image/svg+xml":
            raise HTTPException(status_code=400, detail="只能预览位图图片")
        try:
            size = target.stat().st_size
        except OSError as exc:
            raise HTTPException(status_code=404, detail=f"读取文件失败：{exc}") from exc
        if size > MAX_PREVIEW_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"文件 {size / 1024 / 1024:.1f} MB，超过预览上限 {MAX_PREVIEW_BYTES // 1024 // 1024} MB",
            )
        return FileResponse(target, media_type=media_type)

    @router.get("/api/files/info")
    def info(path: str = Query(..., min_length=1)) -> dict:
        """预览前的元信息：存在性、大小、类型；前端据此决定缩略图或通用文件卡。"""
        try:
            target = resolve_input(ctx.paths, path)
        except (FileError, OSError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        try:
            stat = target.stat()
        except OSError as exc:
            raise HTTPException(status_code=404, detail=f"读取文件失败：{exc}") from exc
        media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        relative = ""
        try:
            relative = target.relative_to(ctx.paths.root).as_posix()
        except ValueError:
            relative = ""
        app = describe_default_app(target)
        return {
            "name": target.name,
            "path": str(path),
            "relative_path": relative,
            "absolute_path": str(target),
            "size": stat.st_size,
            "mime": media_type,
            "suffix": target.suffix.lower(),
            "is_image": media_type.startswith("image/") and media_type != "image/svg+xml",
            "is_previewable": bool(relative.split("/", 1)[0] in {"uploads", "outputs"}),
            "preview_limit": MAX_PREVIEW_BYTES,
            **app,
            "icon_url": f"/api/files/icon?path={quote(str(path))}",
        }

    @router.get("/api/files/icon")
    def file_icon(path: str = Query(..., min_length=1, max_length=4096)) -> Response:
        """默认应用/文件类型图标；读取失败返回 404，前端会退回扩展名徽标。"""
        try:
            target = resolve_input(ctx.paths, path)
        except (FileError, OSError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        data = icon_png(str(target))
        if not data:
            raise HTTPException(status_code=404, detail="无法读取文件图标")
        return Response(
            data,
            media_type="image/png",
            headers={"Cache-Control": "private, max-age=86400"},
        )

    @router.post("/api/files/open")
    def open_file(payload: OpenRequest = Body(...)) -> dict:
        """用系统默认程序打开文件；失败时返回可读错误，不静默。"""
        try:
            target = resolve_input(ctx.paths, payload.path)
        except (FileError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            if sys.platform == "win32":
                os.startfile(str(target))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(target)], close_fds=True)
            else:
                subprocess.Popen(["xdg-open", str(target)], close_fds=True)
        except OSError as exc:
            raise HTTPException(status_code=400, detail=f"没有可用的默认打开程序：{exc}") from exc
        except Exception as exc:  # os.startfile 可能抛出 Windows 错误
            raise HTTPException(status_code=400, detail=f"打开文件失败：{exc}") from exc
        return {"ok": True, "path": str(target)}

    @router.post("/api/open-url")
    def open_url(payload: OpenUrlRequest = Body(...)) -> dict:
        """只允许 http/https 链接交给系统浏览器，避免出现协议注入。"""
        parsed = urlparse(payload.url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise HTTPException(status_code=400, detail="只允许打开 http/https 链接")
        try:
            webbrowser.open(payload.url)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"打开链接失败：{exc}") from exc
        return {"ok": True, "url": payload.url}

    return router
