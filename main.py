"""流序 FlowOrder 启动入口。

职责只有三件：解析端口 → 起 FastAPI → 开原生窗口。
工作流执行绝不在 pywebview 主线程里发生。
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path

# Windows 控制台默认可能是 GBK，日志里的中文/箭头会炸；尽量切到 UTF-8。
if sys.platform == "win32":
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="FlowOrder",
        description="流序 FlowOrder —— 本地可视化工作流工具",
    )
    parser.add_argument("--port", type=int, default=None, help="后端端口（覆盖配置）")
    parser.add_argument(
        "--auto-port", action="store_true", help="端口冲突时自动递增寻找"
    )
    parser.add_argument("--config", type=Path, default=None, help="配置文件路径")
    parser.add_argument("--data-dir", type=Path, default=None, help="运行时数据目录")
    parser.add_argument(
        "--no-window", action="store_true", help="只启动后端，不打开 pywebview 窗口"
    )
    parser.add_argument(
        "--browser", action="store_true", help="改用系统默认浏览器打开"
    )
    parser.add_argument("--dev", action="store_true", help="开发模式（插件热重载）")
    parser.add_argument(
        "--safe-mode", action="store_true", help="启动独立安全模式（与主程序互斥）"
    )
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--version", action="store_true", help="显示版本并退出")
    return parser.parse_args(argv)


def _wait_for_server(server, thread: threading.Thread, timeout: float = 15.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if server.started:
            return
        if not thread.is_alive():
            raise RuntimeError("后端线程已退出，无法启动")
        time.sleep(0.05)
    raise RuntimeError("后端启动超时（15 秒）")


def _actual_port(server, fallback: int) -> int:
    try:
        sockets = server.servers[0].sockets
        if sockets:
            return int(sockets[0].getsockname()[1])
    except (AttributeError, IndexError, OSError):
        pass
    return fallback


def _build_context(config, paths, version: str):
    from backend.context import AppContext
    from backend.executor.service import RunService
    from backend.executor.state import RunStore
    from backend.loader import PluginLoader
    from backend.providers import get_provider, provider_env_mapping, resolve_api_key
    from backend.registry import NodeRegistry
    from backend.secrets import SecretStore
    from backend.templates_store import TemplateStore
    from backend.tools import ApprovalGate, AutoApprover, SecurityService
    from backend.triggers import TriggerService
    from backend.ws.manager import ConnectionManager

    from backend.config import builtin_nodes_dir, builtin_templates_dir

    secrets = SecretStore(paths.root)
    secrets.load_into_env(provider_env_mapping())

    registry = NodeRegistry()
    # 用户插件的第三方依赖：pip install --target <数据目录>/plugin_libs
    plugin_libs = paths.plugin_libs_dir
    plugin_libs.mkdir(parents=True, exist_ok=True)
    if str(plugin_libs) not in sys.path:
        sys.path.insert(0, str(plugin_libs))
    loader = PluginLoader(registry, builtin_nodes_dir(), paths.nodes_dir)
    # 启动阶段只读 manifest；插件模块在第一次执行对应节点时才导入，
    # 避免顶层 import / 副作用 / 重型依赖拖慢启动。
    loaded = loader.scan_all()
    logging.getLogger("floworder").info(
        "节点清单扫描完成：%d 个可用，%d 个失败（插件将在首次运行时导入）",
        len(loaded),
        len(loader.failures()),
    )
    for record in loader.failures():
        logging.getLogger("floworder").warning(
            "插件不可用 %s：%s", record.get("id", "?"), record.get("error", "")
        )

    manager = ConnectionManager()
    runs = RunStore(config.executor.max_runs, config.executor.log_limit)
    templates = TemplateStore(builtin_templates_dir(), paths.templates_dir)
    approvals = ApprovalGate()

    def _deepseek_key() -> str:
        try:
            return resolve_api_key(get_provider("deepseek"), secrets)
        except Exception:  # noqa: BLE001 - 没有 Key 时自动审批降级为人工
            return ""

    security = SecurityService(
        approvals,
        config_provider=lambda: config.security,
        workspace_root=paths.root,
        approver=AutoApprover(key=_deepseek_key),
    )
    services = {
        "config": config,
        "secrets": secrets,
        "paths": paths,
        "templates": templates,
        "approvals": approvals,
        "security": security,
    }
    service = RunService(
        registry=registry,
        config=config.executor,
        broadcaster=manager,
        store=runs,
        services=services,
        resolver=loader.resolve,
        plugin_spec=loader.plugin_spec,
    )
    services["run_service"] = service
    trigger_service = TriggerService(
        paths=paths,
        config=config,
        templates=templates,
        runs=runs,
        run_service=service,
        broadcaster=manager,
    )
    return AppContext(
        paths=paths,
        config=config,
        registry=registry,
        loader=loader,
        manager=manager,
        templates=templates,
        runs=runs,
        run_service=service,
        secrets=secrets,
        triggers=trigger_service,
        version=version,
        approvals=approvals,
        security=security,
    )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.worker:
        from backend.worker import run_worker

        return run_worker()
    from backend import APP_TITLE, __version__

    if args.version:
        print(f"{APP_TITLE} {__version__}")
        return 0

    try:
        import uvicorn  # noqa: F401
        from backend.app import create_app
        from backend.config import AppPaths, load_config
        from backend.crash import close_handlers, install_handlers
        from backend.port import PortError, resolve_port
        from backend.storage import (
            StorageJanitor,
            cleanup_data,
            resolve_data_dir,
            trim_crash_log,
        )
    except ModuleNotFoundError as exc:
        print(f"缺少依赖：{exc.name}")
        print(
            "请先安装：python -m pip install fastapi uvicorn[standard] "
            "pydantic pywebview"
        )
        return 2

    from backend.config import save_config

    data_dir, data_source, data_warnings = resolve_data_dir(args.data_dir)
    paths = AppPaths(root=data_dir, config_file=args.config)
    paths.ensure()

    from backend.safe_mode import SafeModeError, SafeModeService

    safe_mode = None
    app_lock = None
    if args.safe_mode:
        safe_mode = SafeModeService(paths, version=__version__)
        if safe_mode.app_running():
            print("主程序正在运行，请先退出主程序再进入安全模式。")
            return 5
        try:
            safe_mode.acquire()
        except SafeModeError as exc:
            print(f"无法进入安全模式：{exc}")
            return 5
    else:
        app_lock = SafeModeService(paths, version=__version__)
        if app_lock.safe_mode_running():
            print("安全模式正在运行，请先退出安全模式再启动主程序。")
            return 5
        try:
            app_lock.acquire_app_lock()
        except SafeModeError as exc:
            print(f"启动失败：{exc}")
            return 5

    config, warnings = load_config(
        paths,
        cli_port=args.port,
        cli_port_mode="auto" if args.auto_port else None,
        cli_dev=True if args.dev else None,
    )
    # crash.log 必须在 faulthandler 打开前轮转，否则 Windows 上无法替换。
    trim_crash_log(paths.logs_dir, config.storage.max_log_mb)
    logger = install_handlers(paths.logs_dir, debug=bool(args.dev))
    logger.info("数据目录：%s（来源：%s）", paths.root, data_source)
    for warning in [*data_warnings, *warnings]:
        logger.info("配置：%s", warning)
    # 首次启动时若 CLI 覆盖了端口，不写回文件，保持“命令行临时覆盖”的语义。
    if not paths.config_path.exists():
        save_config(paths, config)
    if config.storage.auto_cleanup:
        startup_cleanup = cleanup_data(paths, config.storage)
        if startup_cleanup["removed_files"]:
            logger.info(
                "启动清理：%d 个文件，释放 %d 字节",
                startup_cleanup["removed_files"],
                startup_cleanup["removed_bytes"],
            )

    try:
        port = resolve_port(config.server.port, config.server.port_mode)
    except PortError as exc:
        logger.error("%s", exc)
        print(f"启动失败：{exc}")
        if app_lock is not None:
            app_lock.release_app_lock()
        if safe_mode is not None:
            safe_mode.release()
        return 3

    ctx = _build_context(config, paths, __version__)
    ctx.safe_mode = safe_mode
    ctx.active_port = port
    app = create_app(ctx)
    config_kwargs = dict(
        app=app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
        # 窗口版（PyInstaller console=False）没有 sys.stdout/stderr，
        # uvicorn 默认 formatter 会在 isatty() 上抛异常；日志已由
        # backend.crash 统一接管，因此禁用 uvicorn 的 dictConfig。
        log_config=None,
    )
    try:
        server = uvicorn.Server(uvicorn.Config(**config_kwargs))
    except TypeError:  # pragma: no cover - 兼容旧版 uvicorn
        server = uvicorn.Server(
            uvicorn.Config(
                app=app,
                host="127.0.0.1",
                port=port,
                log_level="warning",
                log_config=None,
            )
        )

    thread = threading.Thread(target=server.run, name="floworder-uvicorn", daemon=True)
    thread.start()
    try:
        _wait_for_server(server, thread)
    except Exception as exc:
        logger.error("后端启动失败：%s", exc)
        try:
            server.should_exit = True
        except Exception:
            pass
        close_handlers()
        print(f"启动失败：{exc}")
        if app_lock is not None:
            app_lock.release_app_lock()
        if safe_mode is not None:
            safe_mode.release()
        return 4

    bind_port = _actual_port(server, port)
    url = f"http://127.0.0.1:{bind_port}"
    window_url = f"{url}/safe-mode.html" if args.safe_mode else url
    ctx.config.server.port = bind_port
    ctx.active_port = bind_port
    logger.info("监听 %s", url)
    print(f"{APP_TITLE} {__version__}")
    print(f"  地址：{url}")
    print(f"  数据：{paths.root}（{data_source}）")
    print(f"  窗口：{'否（--no-window）' if args.no_window else 'pywebview'}")

    janitor = StorageJanitor(paths, lambda: ctx.config.storage)
    janitor.start()
    try:
        if args.no_window:
            _serve_forever(thread)
        elif args.browser:
            webbrowser.open(window_url)
            _serve_forever(thread)
        else:
            _open_window(ctx, window_url, thread)
    except KeyboardInterrupt:
        logger.info("收到中断，准备退出")
    finally:
        janitor.stop()
        try:
            server.should_exit = True
        except Exception:
            pass
        thread.join(timeout=5.0)
        ctx.loader.close()
        if safe_mode is not None:
            safe_mode.release()
        if app_lock is not None:
            app_lock.release_app_lock()
        close_handlers()
    return 0


def _serve_forever(thread: threading.Thread) -> None:
    try:
        while thread.is_alive():
            time.sleep(0.5)
    except KeyboardInterrupt:
        raise


class BridgeApi:
    """暴露给前端的少量原生能力：目录选择与打开数据目录。"""

    def __init__(self, paths) -> None:
        self.paths = paths

    def choose_directory(self) -> str | None:
        try:
            import webview

            windows = getattr(webview, "windows", [])
            if not windows:
                return None
            result = windows[0].create_file_dialog(webview.FOLDER_DIALOG)
            if not result:
                return None
            if isinstance(result, (list, tuple)):
                return str(result[0]) if result else None
            return str(result)
        except Exception:
            logging.getLogger("floworder").exception("选择目录失败")
            return None

    def open_data_dir(self) -> bool:
        try:
            if sys.platform == "win32":
                os.startfile(str(self.paths.root))  # type: ignore[attr-defined]
            else:
                webbrowser.open(self.paths.root.as_uri())
            return True
        except OSError:
            logging.getLogger("floworder").exception("打开数据目录失败")
            return False

    def data_dir(self) -> str:
        return str(self.paths.root)


def _open_window(ctx, url: str, server_thread: threading.Thread) -> None:
    logger = logging.getLogger("floworder")
    try:
        import webview
    except ImportError:
        logger.warning("未安装 pywebview，改用系统浏览器")
        webbrowser.open(url)
        _serve_forever(server_thread)
        return

    try:
        width = ctx.config.ui.width
        height = ctx.config.ui.height
        pos_x, pos_y = 48, 36
        try:
            screen = webview.screens[0]
            width = min(width, max(900, int(screen.width) - 120))
            height = min(height, max(600, int(screen.height) - 160))
            logger.info(
                "屏幕 %sx%s，窗口 %sx%s @ %s,%s",
                int(screen.width),
                int(screen.height),
                width,
                height,
                pos_x,
                pos_y,
            )
        except (AttributeError, IndexError):
            pass
        webview.create_window(
            ctx.config.ui.window_title,
            url,
            width=width,
            height=height,
            x=pos_x,
            y=pos_y,
            min_size=(1000, 640),
            text_select=True,
            confirm_close=False,
            js_api=BridgeApi(ctx.paths),
        )
        webview.start(
            gui="edgechromium",
            debug=bool(ctx.config.dev_mode),
            private_mode=False,
        )
    except Exception as exc:  # WebView2 缺失等
        logger.exception("创建原生窗口失败，改用系统浏览器：%s", exc)
        webbrowser.open(url)
        _serve_forever(server_thread)


if __name__ == "__main__":
    raise SystemExit(main())
