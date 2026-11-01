"""崩溃取证与日志。

必须在创建任何窗口/线程之前调用 :func:`install_handlers`：
1. 轮转文件日志；
2. ``faulthandler`` 捕获段错误等原生崩溃；
3. ``sys.excepthook`` / ``threading.excepthook`` 兜底 Python 异常。
"""

from __future__ import annotations

import faulthandler
import logging
import logging.handlers
import sys
import threading
from pathlib import Path

_FAULT_FILE = None
_INSTALLED = False
log = logging.getLogger("floworder")


def setup_logging(log_dir: Path, *, debug: bool = False) -> logging.Logger:
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("floworder")
    logger.setLevel(logging.DEBUG if debug else logging.INFO)
    logger.propagate = False
    if logger.handlers:
        return logger

    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler = logging.handlers.RotatingFileHandler(
        log_dir / "app.log",
        maxBytes=1_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    if sys.stdout is not None:
        stream = logging.StreamHandler(stream=sys.stdout)
        stream.setFormatter(formatter)
        logger.addHandler(stream)
    return logger


def install_handlers(log_dir: Path, *, debug: bool = False) -> logging.Logger:
    global _FAULT_FILE, _INSTALLED
    logger = setup_logging(log_dir, debug=debug)
    if _INSTALLED:
        return logger
    _INSTALLED = True

    try:
        _FAULT_FILE = open(log_dir / "crash.log", "a", encoding="utf-8", buffering=1)
        faulthandler.enable(file=_FAULT_FILE, all_threads=True)
    except OSError as exc:  # pragma: no cover - 磁盘不可写
        logger.warning("无法启用 faulthandler：%s", exc)

    def _log_uncaught(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            return
        logger.critical(
            "未捕获异常", exc_info=(exc_type, exc_value, exc_tb)
        )

    def _thread_uncaught(args) -> None:
        if issubclass(args.exc_type, SystemExit):
            return
        logger.critical(
            "线程 %s 未捕获异常",
            getattr(args.thread, "name", "?"),
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = _log_uncaught
    threading.excepthook = _thread_uncaught
    logger.info("崩溃取证已启用：%s", log_dir)
    return logger


def close_handlers() -> None:
    global _FAULT_FILE
    if _FAULT_FILE is not None:
        try:
            faulthandler.disable()
            _FAULT_FILE.close()
        except OSError:
            pass
        _FAULT_FILE = None
