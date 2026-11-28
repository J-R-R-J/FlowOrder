"""FastAPI 应用：路由挂载、WebSocket、静态前端与生命周期。"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import APP_TITLE, APP_NAME, __version__
from .context import AppContext
from .routes import build_router
from .util import now_iso
from .watcher import PluginWatcher

log = logging.getLogger("floworder.app")


def create_app(ctx: AppContext) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        loop = asyncio.get_running_loop()
        ctx.manager.attach_loop(loop)
        log.info("服务已就绪：%s", app.title)
        from .desktop import estop

        hotkey = estop.install_hotkey(ctx.config.desktop.estop_hotkey)
        if not hotkey.get("ok"):
            log.warning("急停热键未注册：%s", hotkey.get("error") or hotkey.get("hotkey"))
        if ctx.triggers is not None:
            await ctx.triggers.start()
        if ctx.config.dev_mode:
            def on_reload(plugin_id: str, result: dict) -> None:
                ctx.manager.broadcast_threadsafe(
                    {
                        "type": "plugin_reloaded",
                        "id": plugin_id,
                        "ok": bool(result.get("ok")),
                        "error": result.get("error"),
                        "ts": now_iso(),
                    }
                )

            ctx.watcher = PluginWatcher(ctx.loader, on_reload)
            ctx.watcher.start()
        try:
            yield
        finally:
            if ctx.watcher is not None:
                ctx.watcher.stop()
            if ctx.triggers is not None:
                await ctx.triggers.stop()
            await ctx.run_service.shutdown()
            await ctx.manager.close_all()
            ctx.loader.close()
            estop.uninstall_hotkey()
            log.info("服务已关闭")

    app = FastAPI(
        title=APP_TITLE,
        version=__version__,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.ctx = ctx

    @app.middleware("http")
    async def no_cache_static(request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path == "/" or path.endswith((".js", ".css", ".html")):
            response.headers["Cache-Control"] = "no-store, max-age=0"
        return response

    app.include_router(build_router(ctx))

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket) -> None:
        await ctx.manager.connect(ws)
        try:
            await ws.send_json(
                {
                    "type": "hello",
                    "app": APP_NAME,
                    "version": __version__,
                    "ts": now_iso(),
                    "meta": ctx.meta(),
                    "nodes": ctx.loader.manifests(),
                    "plugins": ctx.loader.describe(),
                    "runs": ctx.runs.list(10),
                    "config": ctx.config.model_dump(),
                }
            )
            while True:
                text = await ws.receive_text()
                if text.strip().lower() in {"ping", '"ping"'}:
                    await ws.send_json({"type": "pong", "ts": now_iso()})
        except WebSocketDisconnect:
            pass
        except Exception:
            log.debug("WebSocket 连接异常", exc_info=True)
        finally:
            await ctx.manager.disconnect(ws)

    frontend = ctx.frontend_dir
    index = frontend / "index.html"
    if index.exists():
        app.mount("/", StaticFiles(directory=str(frontend), html=True), name="frontend")
    else:
        log.error("未找到前端目录：%s", frontend)

        @app.get("/", response_class=HTMLResponse)
        def missing_frontend() -> str:
            return (
                "<h1>流序 FlowOrder</h1><p>未找到前端文件，请确认 "
                f"<code>{frontend}</code> 存在。</p>"
            )

    @app.exception_handler(Exception)
    async def unhandled_exception(request, exc):  # pragma: no cover - 兜底
        log.exception("未处理的请求异常：%s", request.url.path)
        return JSONResponse(
            status_code=500,
            content={"detail": f"服务器内部错误：{type(exc).__name__}"},
        )

    return app
