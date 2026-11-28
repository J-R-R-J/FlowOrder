"""独立安全模式：与主程序互斥的维护通道。

能力：改端口 / 重启 / 退出 / 临时禁用插件 / 清缓存 / 清数据（先备份，
只动缓存/临时/日志）/ 更新检查与下载（固定到 Downloads、SHA256 校验、
失败回滚）。所有动作写 ``logs/safe-mode.log``。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .config import AppConfig, AppPaths, save_config
from .util import now_iso

LOCK_NAME = "safe_mode.lock"
APP_LOCK_NAME = "app.lock"
LOG_NAME = "safe-mode.log"
CACHE_DIRS = ("cache", "tmp", "outputs/tmp", "logs")
MAX_CACHE_BYTES = 2 * 1024 * 1024 * 1024
DEFAULT_RELEASE_API = "https://api.github.com/repos/J-R-R-J/FlowOrder/releases/latest"


class SafeModeError(RuntimeError):
    """安全模式动作被拒绝或失败。"""


@dataclass
class SafeModeLock:
    path: Path
    pid: int = 0
    started_at: str = ""
    acquired: bool = False


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


class SafeModeService:
    def __init__(
        self,
        paths: AppPaths,
        *,
        version: str = "0.0.0",
        launcher: Callable[[list[str]], Any] | None = None,
        fetcher: Callable[[str], bytes] | None = None,
    ) -> None:
        self.paths = paths
        self.version = str(version)
        self._launcher = launcher
        self._fetcher = fetcher
        self.lock = SafeModeLock(path=Path(paths.root) / LOCK_NAME)
        self._actions: list[dict[str, Any]] = []

    # ---- 锁与互斥 -------------------------------------------------
    def acquire(self) -> dict[str, Any]:
        self.paths.root.mkdir(parents=True, exist_ok=True)
        if self.lock.path.exists():
            data = self._read_lock()
            if _pid_alive(int(data.get("pid") or 0)):
                raise SafeModeError(
                    f"安全模式已在运行（PID {data.get('pid')}），不能重复启动"
                )
            self.lock.path.unlink(missing_ok=True)
        self.lock.path.write_text(
            json.dumps({"pid": os.getpid(), "started_at": now_iso()}),
            encoding="utf-8",
        )
        self.lock.acquired = True
        self.lock.pid = os.getpid()
        self.lock.started_at = now_iso()
        return self.status()

    def release(self) -> None:
        if self.lock.path.exists():
            self.lock.path.unlink(missing_ok=True)
        self.lock.acquired = False

    def _read_lock(self) -> dict[str, Any]:
        try:
            return json.loads(self.lock.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def main_running(self) -> bool:
        data = self._read_lock()
        pid = int(data.get("pid") or 0)
        return pid != os.getpid() and _pid_alive(pid)

    def _alive_holder(self, path: Path) -> bool:
        if not path.exists():
            return False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        pid = int(data.get("pid") or 0)
        return pid != os.getpid() and _pid_alive(pid)

    def safe_mode_running(self) -> bool:
        """另一个进程是否正持有安全模式锁。"""
        return self._alive_holder(self.lock.path)

    # ---- 主程序锁 -------------------------------------------------
    def _app_lock_path(self) -> Path:
        return Path(self.paths.root) / APP_LOCK_NAME

    def app_running(self) -> bool:
        return self._alive_holder(self._app_lock_path())

    def acquire_app_lock(self) -> None:
        if self.app_running():
            raise SafeModeError("主程序已在运行，不能重复启动")
        self._app_lock_path().write_text(
            json.dumps({"pid": os.getpid(), "started_at": now_iso()}), encoding="utf-8"
        )

    def release_app_lock(self) -> None:
        path = self._app_lock_path()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if int(data.get("pid") or 0) == os.getpid():
                path.unlink(missing_ok=True)
        except (OSError, ValueError):
            path.unlink(missing_ok=True)

    def status(self) -> dict[str, Any]:
        return {
            "active": self.lock.acquired,
            "pid": self.lock.pid,
            "started_at": self.lock.started_at,
            "main_running": self.main_running(),
            "version": self.version,
            "data_dir": str(self.paths.root),
            "actions": self._actions[-20:],
        }

    # ---- 日志 -----------------------------------------------------
    def log_action(self, action: str, **detail: Any) -> None:
        entry = {"ts": now_iso(), "action": action, **detail}
        self._actions.append(entry)
        folder = Path(self.paths.root) / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        try:
            with (folder / LOG_NAME).open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False)[:4000] + "\n")
        except OSError:
            pass

    # ---- 端口 / 进程 ---------------------------------------------
    def change_port(self, port: int) -> dict[str, Any]:
        value = int(port)
        if not 1 <= value <= 65535:
            raise SafeModeError("端口必须在 1..65535 之间")
        config = self._load_config()
        config.server.port = value
        config.server.port_mode = "fixed"
        save_config(self.paths, config)
        self.log_action("change_port", port=value)
        return {"ok": True, "port": value, "restart_required": True}

    def _load_config(self) -> AppConfig:
        path = self.paths.config_path
        if path.is_file():
            try:
                return AppConfig.model_validate_json(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        return AppConfig()

    def restart(self, args: list[str] | None = None) -> dict[str, Any]:
        if self._launcher is None:
            raise SafeModeError("当前环境不支持自动重启（缺少启动器）")
        command = list(args or [])
        self.log_action("restart", command=command)
        self.release()
        self._launcher(command)
        return {"ok": True, "restarted": True}

    def exit(self) -> dict[str, Any]:
        self.log_action("exit")
        self.release()
        return {"ok": True, "exit": True}

    # ---- 插件 -----------------------------------------------------
    def disable_plugins(self, loader: Any) -> dict[str, Any]:
        disabled: list[str] = []
        for record in list(getattr(loader, "records", {}).values()):
            if record.source == "builtin" or not record.enabled:
                continue
            result = loader.set_enabled(record.id, False)
            if result.get("ok"):
                disabled.append(record.id)
        self.log_action("disable_plugins", ids=disabled)
        return {"ok": True, "disabled": disabled}

    # ---- 清理（先备份） -------------------------------------------
    def _cache_targets(self) -> list[Path]:
        root = Path(self.paths.root).resolve()
        targets: list[Path] = []
        for name in CACHE_DIRS:
            path = (root / name).resolve()
            try:
                path.relative_to(root)
            except ValueError:
                continue
            if path.name in {"templates", "knowledge", "databases", "outputs"}:
                continue
            if path.is_dir():
                targets.append(path)
        return targets

    def clear_cache(self, *, confirm: bool = False) -> dict[str, Any]:
        if not confirm:
            raise SafeModeError('清理缓存需要二次确认：请求体传入 {"confirm": true}')
        targets = self._cache_targets()
        sizes = sum(_dir_size(path) for path in targets)
        if sizes > MAX_CACHE_BYTES:
            raise SafeModeError(f"缓存 {sizes} 字节超过 2GB 上限，请手动处理")
        backup = self._backup(targets)
        removed = 0
        for path in targets:
            shutil.rmtree(path, ignore_errors=True)
            removed += 1
        self.log_action("clear_cache", removed=removed, backup=backup, bytes=sizes)
        return {
            "ok": True,
            "removed": removed,
            "bytes": sizes,
            "backup": backup,
            "kept": ["templates", "knowledge", "databases"],
        }

    def _backup(self, targets: list[Path]) -> str:
        backups = Path(self.paths.root) / "backups"
        backups.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = backups / f"safe-mode-{stamp}.zip"
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for folder in targets:
                for file in folder.rglob("*"):
                    if file.is_file():
                        archive.write(file, file.relative_to(self.paths.root))
        return str(target)

    # ---- 更新 -----------------------------------------------------
    def check_update(self, *, api_url: str = DEFAULT_RELEASE_API) -> dict[str, Any]:
        try:
            raw = self._fetch(api_url)
            data = json.loads(raw.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - 网络失败要转成可读提示
            self.log_action("check_update", error=str(exc))
            return {"ok": False, "error": f"检查更新失败：{exc}"}
        tag = str(data.get("tag_name") or "").lstrip("v")
        assets = data.get("assets") or []
        installer = next(
            (item for item in assets if str(item.get("name", "")).lower().endswith(".exe")),
            None,
        )
        if not tag:
            return {"ok": False, "error": "发布信息缺少版本号"}
        if not installer:
            self.log_action("check_update", version=tag, asset=None)
            return {
                "ok": True,
                "version": tag,
                "update_available": _newer(tag, self.version),
                "asset": None,
                "message": "发现新版本，但该 Release 没有安装包，请稍后再试。",
            }
        self.log_action("check_update", version=tag, asset=installer.get("name"))
        return {
            "ok": True,
            "version": tag,
            "update_available": _newer(tag, self.version),
            "asset": {
                "name": installer.get("name"),
                "url": installer.get("browser_download_url"),
                "sha256": _asset_sha(installer),
            },
        }

    def download_update(
        self, url: str, *, expected_sha256: str = "", target_dir: str | Path | None = None
    ) -> dict[str, Any]:
        if not str(url or "").startswith("https://"):
            raise SafeModeError("更新包只允许 https 下载地址")
        folder = Path(target_dir or (Path.home() / "Downloads"))
        folder.mkdir(parents=True, exist_ok=True)
        name = os.path.basename(str(url).split("?")[0]) or "FlowOrder-update.exe"
        final = folder / name
        try:
            data = self._fetch(url)
        except Exception as exc:  # noqa: BLE001
            self.log_action("download_update", url=url, error=str(exc))
            return {"ok": False, "error": f"下载失败：{exc}", "path": ""}
        digest = hashlib.sha256(data).hexdigest()
        if expected_sha256 and digest.lower() != expected_sha256.lower():
            self.log_action("download_update", url=url, error="sha256 mismatch")
            return {
                "ok": False,
                "error": f"SHA256 校验失败（期望 {expected_sha256[:12]}…，实际 {digest[:12]}…），已丢弃下载。",
                "path": "",
                "sha256": digest,
            }
        temp = final.with_suffix(final.suffix + ".part")
        temp.write_bytes(data)
        os.replace(temp, final)
        self.log_action("download_update", url=url, path=str(final), sha256=digest)
        return {"ok": True, "path": str(final), "sha256": digest, "bytes": len(data)}

    def _fetch(self, url: str) -> bytes:
        if self._fetcher is not None:
            return self._fetcher(url)
        from .safe_http import request

        response = request(url, timeout=30.0, max_bytes=64 * 1024 * 1024)
        if response.status != 200:
            raise SafeModeError(f"HTTP {response.status}")
        return response.body


def _dir_size(path: Path) -> int:
    total = 0
    for file in path.rglob("*"):
        try:
            if file.is_file():
                total += file.stat().st_size
        except OSError:
            continue
    return total


def _asset_sha(asset: dict[str, Any]) -> str:
    for key in ("sha256", "digest"):
        value = str(asset.get(key) or "").strip()
        if value.startswith("sha256:"):
            return value.split(":", 1)[1]
        if value:
            return value
    return ""


def _newer(candidate: str, current: str) -> bool:
    def parts(text: str) -> tuple[int, ...]:
        values: list[int] = []
        for chunk in str(text).replace("-", ".").split("."):
            digits = "".join(ch for ch in chunk if ch.isdigit())
            values.append(int(digits) if digits else 0)
        return tuple(values)

    return parts(candidate) > parts(current)


__all__ = [
    "DEFAULT_RELEASE_API",
    "SafeModeError",
    "SafeModeLock",
    "SafeModeService",
]
