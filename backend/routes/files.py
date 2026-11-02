"""文件上传、下载与最近文件。"""

from __future__ import annotations

import mimetypes

from fastapi import APIRouter, Body, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from ..context import AppContext
from ..files import FileError, download_target, recent_files, save_upload


class UploadRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    filename: str = Field(default="file")
    data: str = Field(min_length=1)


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
        return FileResponse(target, media_type=media_type)

    return router
