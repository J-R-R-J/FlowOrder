"""自动化触发器：定时、进程启动、窗口出现。

触发器不是 DAG 里的“等待节点”——它们由后台轮询器扫描用户模板，
在满足条件时直接启动一次运行；对应的触发节点在当前运行中只做透传，
让流程作者可以在画布上看见入口和参数。
"""

from __future__ import annotations

import asyncio
import ctypes
import json
import logging
import os
import threading
import time
from ctypes import wintypes
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .config import AppConfig, AppPaths
from .templates_store import TemplateStore
from .util import atomic_write_json, now_iso, read_json

log = logging.getLogger("floworder.triggers")

STATE_FILE = "triggers.json"


# ----------------------------------------------------------------------
# Windows 进程 / 窗口探测（标准库 ctypes，不依赖 psutil）
# ----------------------------------------------------------------------
def list_process_names() -> set[str]:
    if os.name != "nt":
        return set()
    kernel32 = ctypes.windll.kernel32
    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)
    if snapshot == -1:
        return set()
    names: set[str] = set()

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
    try:
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            names.add(str(entry.szExeFile).lower())
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return names


def active_window_title() -> str:
    if os.name != "nt":
        return ""
    user32 = ctypes.windll.user32
    handle = user32.GetForegroundWindow()
    if not handle:
        return ""
    length = user32.GetWindowTextLengthW(handle)
    if length <= 0:
        return ""
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(handle, buffer, length + 1)
    return buffer.value


# ----------------------------------------------------------------------
# 触发器定义与时间计算
# ----------------------------------------------------------------------
def parse_trigger_nodes(template: dict[str, Any]) -> list[dict[str, Any]]:
    triggers: list[dict[str, Any]] = []
    for node in template.get("nodes") or []:
        node_type = str(node.get("type") or "")
        if node_type not in {"schedule_trigger", "process_trigger", "window_trigger"}:
            continue
        params = node.get("params") if isinstance(node.get("params"), dict) else {}
        if params.get("enabled") is False:
            continue
        triggers.append(
            {
                "node_id": str(node.get("id")),
                "type": node_type,
                "label": str(node.get("label") or node_type),
                "params": params,
            }
        )
    return triggers


def _weekdays(value: Any) -> set[int]:
    if isinstance(value, (list, tuple)):
        raw = value
    else:
        raw = str(value or "1,2,3,4,5").replace("，", ",").split(",")
    days: set[int] = set()
    for item in raw:
        try:
            day = int(str(item).strip())
            if 1 <= day <= 7:
                days.add(day)
        except ValueError:
            continue
    return days or {1, 2, 3, 4, 5}


def _at_time(now: datetime, text: str) -> datetime | None:
    try:
        hour, minute = [int(part) for part in str(text or "09:00").split(":", 1)]
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            return None
    except (ValueError, TypeError):
        return None
    return now.replace(hour=hour, minute=minute, second=0, microsecond=0)


def next_schedule_time(params: dict[str, Any], now: datetime | None = None) -> datetime | None:
    now = now or datetime.now()
    mode = str(params.get("mode") or "daily")
    if mode == "interval":
        try:
            minutes = max(1, int(float(params.get("interval_minutes") or 30)))
        except (TypeError, ValueError):
            minutes = 30
        base = now.replace(second=0, microsecond=0)
        return base + timedelta(minutes=minutes)
    at = _at_time(now, str(params.get("time") or "09:00"))
    if at is None:
        return None
    if mode == "weekly":
        days = _weekdays(params.get("weekdays"))
        for offset in range(0, 8):
            candidate = at + timedelta(days=offset)
            if candidate.isoweekday() in days and candidate > now:
                return candidate
        return at + timedelta(days=7)
    if at <= now:
        at += timedelta(days=1)
    return at


def schedule_due(params: dict[str, Any], last_fire: datetime | None, now: datetime | None = None) -> bool:
    now = now or datetime.now()
    mode = str(params.get("mode") or "daily")
    if mode == "interval":
        try:
            minutes = max(1, int(float(params.get("interval_minutes") or 30)))
        except (TypeError, ValueError):
            minutes = 30
        if last_fire is None:
            return True
        return now - last_fire >= timedelta(minutes=minutes)
    at = _at_time(now, str(params.get("time") or "09:00"))
    if at is None or now < at:
        return False
    if mode == "weekly" and now.isoweekday() not in _weekdays(params.get("weekdays")):
        return False
    if last_fire is None:
        return True
    return last_fire < at


def match_process(name: str, text: str, exact: bool = False) -> bool:
    wanted = str(text or "").strip().lower()
    if not wanted:
        return False
    current = name.lower()
    return current == wanted if exact else wanted in current


class TriggerService:
    def __init__(
        self,
        *,
        paths: AppPaths,
        config: AppConfig,
        templates: TemplateStore,
        runs: Any,
        run_service: Any,
        broadcaster: Any,
    ) -> None:
        self.paths = paths
        self.config = config
        self.templates = templates
        self.runs = runs
        self.run_service = run_service
        self.broadcaster = broadcaster
        self.state_path = paths.root / STATE_FILE
        self._state: dict[str, Any] = {}
        self._lock = threading.RLock()
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._last_scan = 0.0
        self._definitions: list[dict[str, Any]] = []
        self._processes: set[str] = set()
        self._window = ""
        self._load_state()

    # ---- 状态 -----------------------------------------------------
    def _load_state(self) -> None:
        if not self.state_path.exists():
            return
        try:
            data = read_json(self.state_path)
            self._state = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            self._state = {}

    def _save_state(self) -> None:
        try:
            atomic_write_json(self.state_path, self._state)
        except OSError:
            log.warning("触发器状态写入失败", exc_info=True)

    @staticmethod
    def _key(template_id: str, node_id: str) -> str:
        return f"{template_id}::{node_id}"

    def _record(self, key: str) -> dict[str, Any]:
        value = self._state.get(key)
        return value if isinstance(value, dict) else {}

    # ---- 生命周期 -------------------------------------------------
    async def start(self) -> None:
        if not self.config.automation.enabled:
            return
        self._stopping = False
        self._task = asyncio.create_task(self._loop(), name="floworder-triggers")
        log.info("自动化触发器已启动（轮询 %ss）", self.config.automation.poll_seconds)

    async def stop(self) -> None:
        self._stopping = True
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        while not self._stopping:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("触发器轮询异常")
            await asyncio.sleep(max(2, int(self.config.automation.poll_seconds)))

    # ---- 扫描与执行 -----------------------------------------------
    def definitions(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for template in self.templates.list():
            if template.get("source") != "user":
                continue
            try:
                full = self.templates.get(str(template["id"]))
            except (ValueError, OSError):
                continue
            if not full:
                continue
            for trigger in parse_trigger_nodes(full):
                if trigger["type"] == "schedule_trigger" and not self.config.automation.schedule_enabled:
                    continue
                if trigger["type"] in {"process_trigger", "window_trigger"} and not self.config.automation.process_enabled:
                    continue
                key = self._key(str(template["id"]), trigger["node_id"])
                record = self._record(key)
                next_time = None
                if trigger["type"] == "schedule_trigger":
                    next_time = next_schedule_time(trigger["params"])
                items.append(
                    {
                        **trigger,
                        "template_id": template["id"],
                        "template_name": template.get("name"),
                        "key": key,
                        "last_fired": record.get("last_fired"),
                        "next_at": next_time.isoformat(timespec="seconds") if next_time else None,
                    }
                )
        self._definitions = items
        return items

    async def tick(self) -> None:
        if not self.config.automation.enabled:
            return
        if time.monotonic() - self._last_scan > 15:
            self._last_scan = time.monotonic()
            self.definitions()
        if not self._definitions:
            return
        now = datetime.now()
        try:
            self._processes = list_process_names()
            self._window = active_window_title()
        except Exception:
            log.debug("进程/窗口探测失败", exc_info=True)
        for item in self._definitions:
            try:
                await self._evaluate(item, now)
            except Exception:
                log.exception("触发器执行失败：%s", item.get("key"))

    async def _evaluate(self, item: dict[str, Any], now: datetime) -> None:
        key = item["key"]
        record = self._record(key)
        before = json.dumps(record, ensure_ascii=False, sort_keys=True)
        params = item.get("params") or {}
        fire = False
        reason = ""
        mode = str(params.get("mode") or "")
        # “持续运行/持续存在”条件会在每轮都成立，加 5 分钟冷却，避免刷屏式启动。
        if item["type"] in {"process_trigger", "window_trigger"} and mode in {"running", "present"}:
            last_raw = record.get("last_fired")
            if last_raw:
                try:
                    if now - datetime.fromisoformat(str(last_raw)) < timedelta(minutes=5):
                        return
                except ValueError:
                    pass
        if item["type"] == "schedule_trigger":
            if not self.config.automation.schedule_enabled:
                return
            last_raw = record.get("last_fired")
            last = None
            if last_raw:
                try:
                    last = datetime.fromisoformat(str(last_raw))
                except ValueError:
                    last = None
            if schedule_due(params, last, now):
                fire = True
                reason = "定时"
        elif item["type"] == "process_trigger":
            if not self.config.automation.process_enabled:
                return
            target = str(params.get("process_name") or "")
            exact = bool(params.get("exact", False))
            running = any(match_process(name, target, exact) for name in self._processes)
            was = bool(record.get("process_running", False))
            mode = str(params.get("mode") or "started")
            if mode == "running" and running:
                fire = True
                reason = "进程运行中"
            elif mode == "started" and running and not was:
                fire = True
                reason = "进程启动"
            elif mode == "stopped" and was and not running:
                fire = True
                reason = "进程退出"
            record["process_running"] = running
            self._state[key] = record
        elif item["type"] == "window_trigger":
            if not self.config.automation.process_enabled:
                return
            contains = str(params.get("title_contains") or "").strip().lower()
            matched = bool(contains and contains in self._window.lower())
            was = bool(record.get("window_matched", False))
            mode = str(params.get("mode") or "appeared")
            if mode == "present" and matched:
                fire = True
                reason = "窗口存在"
            elif mode == "appeared" and matched and not was:
                fire = True
                reason = "窗口出现"
            elif mode == "disappeared" and was and not matched:
                fire = True
                reason = "窗口消失"
            record["window_matched"] = matched
            record["window_title"] = self._window[:200]
            self._state[key] = record
        if not fire:
            if json.dumps(record, ensure_ascii=False, sort_keys=True) != before:
                self._save_state()
            return
        # 同一模板正在运行时不叠加触发（除了“运行中”模式本身也限制为每轮一次）。
        active = [
            run
            for run in self.runs.list(50)
            if str(run.get("template_id")) == str(item["template_id"])
            and run.get("status") in {"queued", "running", "cancelling"}
        ]
        if active:
            return
        record["last_fired"] = now_iso()
        record["last_reason"] = reason
        self._state[key] = record
        self._save_state()
        template = self.templates.get(str(item["template_id"]))
        if not template:
            return
        variables = dict(template.get("variables") or {})
        variables.update(
            {
                "trigger_type": item["type"],
                "trigger_reason": reason,
                "trigger_node": item["node_id"],
                "triggered_at": now_iso(),
            }
        )
        state = await self.run_service.start(template, variables)
        self.broadcaster.broadcast_threadsafe(
            {
                "type": "trigger_fired",
                "template_id": item["template_id"],
                "node_id": item["node_id"],
                "reason": reason,
                "run_id": state.run_id,
                "ts": now_iso(),
            }
        )
        log.info("触发器启动流程 %s（%s）", item["template_id"], reason)

    def public_state(self) -> dict[str, Any]:
        return {
            "enabled": self.config.automation.enabled,
            "poll_seconds": self.config.automation.poll_seconds,
            "schedule_enabled": self.config.automation.schedule_enabled,
            "process_enabled": self.config.automation.process_enabled,
            "triggers": self.definitions(),
            "running_processes": len(self._processes),
            "active_window": self._window,
        }
