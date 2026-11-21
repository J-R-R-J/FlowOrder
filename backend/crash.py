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
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

_FAULT_FILE = None
_INSTALLED = False
_LOG_PATH: Path | None = None
_RETRY_DELAY = 0.05
log = logging.getLogger("floworder")


def log_file_path() -> Path | None:
    """当前实际写入的日志文件；全部候选不可写时为 ``None``。"""
    return _LOG_PATH


def _candidate_log_paths(log_dir: Path) -> list[Path]:
    """按优先级给出可写日志位置：主文件、带进程号的文件、系统临时目录。"""
    name = f"app-{os.getpid()}.log"
    candidates = [log_dir / "app.log", log_dir / name]
    try:
        candidates.append(Path(tempfile.gettempdir()) / "FlowOrder" / name)
    except OSError:  # pragma: no cover - 临时目录不可解析
        pass
    return candidates


def _open_file_handler(path: Path) -> logging.Handler:
    path.parent.mkdir(parents=True, exist_ok=True)
    return logging.handlers.RotatingFileHandler(
        path,
        maxBytes=1_000_000,
        backupCount=3,
        encoding="utf-8",
    )


def _open_with_retry(path: Path, attempts: int = 3) -> logging.Handler | None:
    # 杀毒软件/备份工具会短暂独占文件，先重试再换位置。
    for attempt in range(attempts):
        try:
            return _open_file_handler(path)
        except OSError:
            if attempt + 1 < attempts:
                time.sleep(_RETRY_DELAY * (attempt + 1))
    return None


def _install_file_handler(
    logger: logging.Logger,
    log_dir: Path,
    formatter: logging.Formatter,
) -> Path | None:
    global _LOG_PATH
    for path in _candidate_log_paths(log_dir):
        handler = _open_with_retry(path)
        if handler is None:
            continue
        handler.setFormatter(formatter)
        logger.addHandler(handler)
        _LOG_PATH = path
        return path
    return None


def setup_logging(log_dir: Path, *, debug: bool = False) -> logging.Logger:
    """安装日志；日志文件不可写时回退，绝不因日志问题阻止程序启动。"""
    logger = logging.getLogger("floworder")
    logger.setLevel(logging.DEBUG if debug else logging.INFO)
    logger.propagate = False
    if logger.handlers:
        return logger

    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    path = _install_file_handler(logger, log_dir, formatter)
    if path is None:
        logger.addHandler(logging.NullHandler())
        if sys.stderr is not None:
            print(f"日志目录不可写，已仅输出到控制台：{log_dir}", file=sys.stderr)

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
    selected = log_file_path()
    if selected is not None and selected != log_dir / "app.log":
        logger.warning("日志文件不可写，已回退到：%s", selected)
    _INSTALLED = True

    try:
        fault_dir = selected.parent if selected is not None else log_dir
        _FAULT_FILE = open(fault_dir / "crash.log", "a", encoding="utf-8", buffering=1)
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
