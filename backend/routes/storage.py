"""存储统计、手动清理与数据目录迁移。"""

from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ..context import AppContext
from ..storage import cleanup_data, migrate_data, storage_stats
from ..util import now_iso


class CleanupRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    dry_run: bool = False


class MigrateRequest(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    path: str
    copy_files: bool = Field(default=True, alias="copy")


def build_router(ctx: AppContext) -> APIRouter:
    router = APIRouter(tags=["storage"])

    @router.get("/api/storage")
    def get_storage() -> dict:
        stats = storage_stats(ctx.paths)
        stats["storage_config"] = ctx.config.storage.model_dump()
        stats["config_path"] = str(ctx.paths.config_path)
        return stats

    @router.post("/api/storage/cleanup")
    def cleanup(payload: CleanupRequest | None = Body(default=None)) -> dict:
        request = payload or CleanupRequest()
        result = cleanup_data(ctx.paths, ctx.config.storage, dry_run=request.dry_run)
        if not request.dry_run:
            ctx.manager.broadcast_threadsafe(
                {
                    "type": "storage_cleaned",
                    "removed_files": result["removed_files"],
                    "removed_bytes": result["removed_bytes"],
                    "ts": now_iso(),
                }
            )
        return {
            "ok": True,
            "dry_run": request.dry_run,
            "result": result,
            "storage": storage_stats(ctx.paths),
        }

    @router.post("/api/storage/migrate")
    def migrate(payload: MigrateRequest = Body(...)) -> dict:
        try:
            result = migrate_data(ctx.paths, payload.path, copy=payload.copy_files)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"迁移失败：{exc}") from exc
        ctx.manager.broadcast_threadsafe(
            {"type": "storage_migrated", "target": result["target"], "ts": now_iso()}
        )
        result["storage"] = storage_stats(ctx.paths)
        return result

    return router
