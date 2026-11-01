"""数据目录指针、存储统计、迁移与自动/手动清理。

设计边界：
- **模板**（templates/*.json）与**节点插件**（nodes/**）永远不自动删除；
- 只清理运行产物、轮转日志、临时文件和损坏配置备份；
- 自定义数据目录通过固定位置 ``%APPDATA%/FlowOrder/location.json`` 指针找到；
- 迁移默认“复制”，旧目录保留，由用户自行确认后删除。
"""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .config import AppPaths, StorageConfig, platform_data_dir
from .util import atomic_write_json, now_iso, read_json

log = logging.getLogger("floworder.storage")

POINTER_NAME = "location.json"
MAX_CLEANUP_ENTRIES = 5000


# ----------------------------------------------------------------------
# 数据目录指针
# ----------------------------------------------------------------------
def pointer_path() -> Path:
    return platform_data_dir() / POINTER_NAME


def read_pointer() -> tuple[Path | None, str]:
    path = pointer_path()
    if not path.exists():
        return None, ""
    try:
        data = read_json(path)
        value = str(data.get("data_dir") or "").strip()
        if not value:
            return None, "数据目录指针为空"
        target = Path(value).expanduser()
        if not target.is_absolute():
            return None, f"数据目录不是绝对路径：{value}"
        return target, ""
    except (OSError, ValueError) as exc:
        return None, f"数据目录指针解析失败：{exc}"


def resolve_data_dir(cli_value: str | Path | None) -> tuple[Path, str, list[str]]:
    """优先级：--data-dir > FLOWORDER_DATA_DIR > 指针文件 > 平台默认。"""
    warnings: list[str] = []
    if cli_value:
        return Path(cli_value).expanduser(), "cli", warnings
    env_value = os.environ.get("FLOWORDER_DATA_DIR", "").strip()
    if env_value:
        return Path(env_value).expanduser(), "env", warnings
    target, error = read_pointer()
    if target is not None:
        if target.is_dir():
            return target, "pointer", warnings
        warnings.append(f"自定义数据目录不存在，已回退默认目录：{target}")
        return platform_data_dir(), "default", warnings
    if error:
        warnings.append(error)
    return platform_data_dir(), "default", warnings


def write_pointer(target: Path | None) -> Path | None:
    path = pointer_path()
    if target is None:
        if path.exists():
            path.unlink(missing_ok=True)
        return None
    target = Path(target).expanduser().resolve()
    if target == platform_data_dir().resolve():
        if path.exists():
            path.unlink(missing_ok=True)
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, {"data_dir": str(target), "updated_at": now_iso()})
    return path


# ----------------------------------------------------------------------
# 日志与统计
# ----------------------------------------------------------------------
def trim_crash_log(logs_dir: Path, max_mb: int) -> int:
    """启动最早期调用：crash.log 超过上限时轮转，避免 faulthandler 无限追加。"""
    path = Path(logs_dir) / "crash.log"
    try:
        size = path.stat().st_size
        if size <= max(1, max_mb) * 1024 * 1024:
            return 0
        rotated = path.with_name("crash.log.1")
        if rotated.exists():
            rotated.unlink()
        os.replace(path, rotated)
        return size
    except OSError:
        return 0


def _section_stats(path: Path) -> dict[str, Any]:
    files = 0
    size = 0
    if path.is_file():
        try:
            return {"bytes": path.stat().st_size, "files": 1}
        except OSError:
            return {"bytes": 0, "files": 0}
    if not path.exists():
        return {"bytes": 0, "files": 0}
    try:
        for item in path.rglob("*"):
            if not item.is_file():
                continue
            try:
                if item.is_symlink():
                    continue
                size += item.stat().st_size
                files += 1
            except OSError:
                continue
    except OSError:
        pass
    return {"bytes": size, "files": files}


def storage_stats(paths: AppPaths) -> dict[str, Any]:
    sections = {
        "config": _section_stats(paths.config_path),
        "logs": _section_stats(paths.logs_dir),
        "runs": _section_stats(paths.runs_dir),
        "templates": _section_stats(paths.templates_dir),
        "nodes": _section_stats(paths.nodes_dir),
        "uploads": _section_stats(paths.root / "uploads"),
        "outputs": _section_stats(paths.root / "outputs"),
        "memory": _section_stats(paths.root / "memory"),
        "knowledge": _section_stats(paths.root / "knowledge"),
        "databases": _section_stats(paths.root / "databases"),
    }
    total_bytes = sum(item["bytes"] for item in sections.values())
    total_files = sum(item["files"] for item in sections.values())
    disk: dict[str, Any] = {}
    try:
        usage = shutil.disk_usage(paths.root)
        disk = {"total": usage.total, "free": usage.free, "used": usage.used}
    except OSError:
        pass
    pointer = pointer_path()
    return {
        "root": str(paths.root),
        "default_root": str(platform_data_dir()),
        "custom": paths.root.resolve() != platform_data_dir().resolve(),
        "pointer": str(pointer),
        "pointer_active": pointer.exists(),
        "sections": sections,
        "total_bytes": total_bytes,
        "total_files": total_files,
        "disk": disk,
        "generated_at": now_iso(),
    }


# ----------------------------------------------------------------------
# 清理
# ----------------------------------------------------------------------
@dataclass
class CleanupResult:
    removed_files: int = 0
    removed_bytes: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)
    details: list[str] = field(default_factory=list)

    def public(self) -> dict[str, Any]:
        return {
            "removed_files": self.removed_files,
            "removed_bytes": self.removed_bytes,
            "skipped": self.skipped,
            "errors": self.errors[:20],
            "details": self.details[:100],
        }


def _entry_size(path: Path) -> int:
    if path.is_file():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    total = 0
    try:
        for item in path.rglob("*"):
            if item.is_file() and not item.is_symlink():
                try:
                    total += item.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return total


def _remove(path: Path, result: CleanupResult, dry_run: bool, count: int) -> bool:
    size = _entry_size(path)
    relative = str(path)
    if not dry_run:
        try:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()
        except OSError as exc:
            result.errors.append(f"{relative}: {exc}")
            return False
    result.removed_files += count
    result.removed_bytes += size
    if len(result.details) < 100:
        result.details.append(relative)
    return True


def cleanup_data(
    paths: AppPaths,
    storage: StorageConfig,
    *,
    dry_run: bool = False,
    now: float | None = None,
) -> dict[str, Any]:
    """清理运行产物、轮转日志、.tmp 与损坏配置备份。

    模板和节点代码不在清理范围内。
    """
    result = CleanupResult()
    current = time.time() if now is None else now
    cutoff = current - max(1, storage.retention_days) * 86400
    temp_cutoff = current - 86400

    # 1) 运行产物
    runs_dir = paths.runs_dir
    if runs_dir.exists():
        try:
            for child in sorted(runs_dir.iterdir()):
                if len(result.details) >= MAX_CLEANUP_ENTRIES:
                    result.skipped += 1
                    break
                try:
                    if child.stat().st_mtime >= cutoff:
                        continue
                except OSError:
                    continue
                _remove(child, result, dry_run, 1)
        except OSError as exc:
            result.errors.append(f"runs: {exc}")

    # 2) 轮转日志与备份
    logs_dir = paths.logs_dir
    if logs_dir.exists():
        for child in sorted(logs_dir.iterdir()):
            name = child.name
            if name in {"app.log", "crash.log"}:
                continue
            if not (name.startswith("app.log.") or name.startswith("crash.log.")):
                if not name.endswith((".bad", ".old")):
                    continue
            try:
                if child.stat().st_mtime >= cutoff:
                    continue
            except OSError:
                continue
            _remove(child, result, dry_run, 1)

    # 3) 原子写入残留的 .tmp（不碰用户模板/节点目录）
    try:
        protected = (paths.templates_dir.resolve(), paths.nodes_dir.resolve())
        for child in paths.root.rglob("*.tmp"):
            if len(result.details) >= MAX_CLEANUP_ENTRIES:
                result.skipped += 1
                break
            try:
                resolved = child.resolve()
                if any(resolved == root or root in resolved.parents for root in protected):
                    continue
                if not child.is_file() or child.stat().st_mtime >= temp_cutoff:
                    continue
            except OSError:
                continue
            _remove(child, result, dry_run, 1)
    except OSError as exc:
        result.errors.append(f"tmp: {exc}")

    # 4) 损坏配置备份
    bad = paths.config_path.with_suffix(paths.config_path.suffix + ".bad")
    if bad.exists():
        try:
            if bad.stat().st_mtime < cutoff:
                _remove(bad, result, dry_run, 1)
        except OSError:
            pass

    return result.public()


class StorageJanitor(threading.Thread):
    """后台清理线程；只在 auto_cleanup=True 时执行。"""

    def __init__(
        self,
        paths: AppPaths,
        get_storage: Callable[[], StorageConfig],
        *,
        interval_hours: float = 6.0,
    ) -> None:
        super().__init__(name="floworder-storage-janitor", daemon=True)
        self.paths = paths
        self.get_storage = get_storage
        self.interval = max(0.05, interval_hours) * 3600
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()
        if self.is_alive():
            self.join(timeout=3.0)

    def run(self) -> None:
        while not self._stop.wait(self.interval):
            storage = self.get_storage()
            if not storage.auto_cleanup:
                continue
            try:
                result = cleanup_data(self.paths, storage)
                log.info(
                    "自动清理完成：%d 个文件，释放 %d 字节",
                    result["removed_files"],
                    result["removed_bytes"],
                )
                if result["errors"]:
                    log.warning("自动清理有 %d 个错误", len(result["errors"]))
            except Exception:
                log.exception("自动清理失败")


# ----------------------------------------------------------------------
# 迁移
# ----------------------------------------------------------------------
def migrate_data(paths: AppPaths, target_value: str, *, copy: bool = True) -> dict[str, Any]:
    current = paths.root.resolve()
    raw = str(target_value or "").strip()
    if not raw:
        raise ValueError("请填写目标目录")
    target = Path(raw).expanduser()
    if not target.is_absolute():
        raise ValueError("目标目录必须是绝对路径")
    target = target.resolve()
    if target == current:
        raise ValueError("目标目录与当前数据目录相同")
    if target.exists() and not target.is_dir():
        raise ValueError("目标路径已存在且不是目录")
    if target.is_relative_to(current) or current.is_relative_to(target):
        raise ValueError("目标目录不能与当前数据目录互相嵌套")
    target.mkdir(parents=True, exist_ok=True)
    probe = target / ".floworder-write-test"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise ValueError(f"目标目录不可写：{exc}") from exc

    copied = 0
    skipped = 0
    errors: list[str] = []

    def copy_file(source: Path, destination: Path) -> None:
        nonlocal copied, skipped
        if destination.exists():
            skipped += 1
            return
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(source, destination)
            copied += 1
        except OSError as exc:
            errors.append(f"{source}: {exc}")

    if copy:
        if paths.config_path.exists():
            copy_file(paths.config_path, target / "config.json")
        for name in ("templates", "nodes"):
            source_dir = paths.root / name
            if not source_dir.exists():
                continue
            for item in sorted(source_dir.rglob("*")):
                if not item.is_file():
                    continue
                if "__pycache__" in item.parts or item.suffix == ".pyc":
                    continue
                copy_file(item, target / name / item.relative_to(source_dir))

    pointer = write_pointer(target)
    log.info("数据目录已迁移到 %s（复制 %d，跳过 %d）", target, copied, skipped)
    return {
        "ok": True,
        "target": str(target),
        "copied_files": copied,
        "skipped_files": skipped,
        "errors": errors[:20],
        "pointer": str(pointer) if pointer else "",
        "restart_required": True,
        "old_dir": str(current),
        "old_dir_kept": True,
    }
