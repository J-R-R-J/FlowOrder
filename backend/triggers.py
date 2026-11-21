"""自动化触发器：定时、进程启动、窗口出现。

触发器不是 DAG 里的“等待节点”——它们由后台轮询器扫描用户模板，
在满足条件时直接启动一次运行；对应的触发节点在当前运行中只做透传，
让流程作者可以在画布上看见入口和参数。
"""

from __future__ import annotations

import asyncio
import ctypes
import hmac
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
        if node_type not in {"schedule_trigger", "process_trigger", "window_trigger", "webhook_trigger"}:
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


def _snapshot(record: dict[str, Any]) -> str:
    return json.dumps(record, ensure_ascii=False, sort_keys=True)


def _parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _transition(
    mode: str,
    *,
    current: bool,
    was: bool,
    active_mode: str,
    start_mode: str,
    stop_mode: str,
    active_reason: str,
    start_reason: str,
    stop_reason: str,
) -> tuple[bool, str]:
    if mode == active_mode and current:
        return True, active_reason
    if mode == start_mode and current and not was:
        return True, start_reason
    if mode == stop_mode and was and not current:
        return True, stop_reason
    return False, ""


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

    async def fire_webhook(self, secret: str, payload: dict[str, Any]):
        """按 webhook_trigger 的 secret 找到模板并启动运行。"""
        clean = str(secret or "").strip()
        if len(clean) < 8:
            return None
        for item in self.templates.list():
            template_id = str(item.get("id") or "")
            if not template_id:
                continue
            template = self.templates.get(template_id)
            if not isinstance(template, dict):
                continue
            for node in template.get("nodes") or []:
                if str(node.get("type")) != "webhook_trigger":
                    continue
                params = node.get("params") if isinstance(node.get("params"), dict) else {}
                if params.get("enabled") is False:
                    continue
                expected = str(params.get("secret") or "")
                if not expected or not hmac.compare_digest(expected, clean):
                    continue
                variables = dict(payload)
                variables["payload"] = payload
                variables["triggered_at"] = now_iso()
                return await self.run_service.start(template, variables)
        return None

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
    def _trigger_enabled(self, trigger: dict[str, Any]) -> bool:
        if trigger["type"] == "schedule_trigger":
            return bool(self.config.automation.schedule_enabled)
        if trigger["type"] in {"process_trigger", "window_trigger"}:
            return bool(self.config.automation.process_enabled)
        return True

    def _definition_item(
        self, template: dict[str, Any], trigger: dict[str, Any]
    ) -> dict[str, Any]:
        key = self._key(str(template["id"]), trigger["node_id"])
        record = self._record(key)
        next_time = (
            next_schedule_time(trigger["params"])
            if trigger["type"] == "schedule_trigger"
            else None
        )
        return {
            **trigger,
            "template_id": template["id"],
            "template_name": template.get("name"),
            "key": key,
            "last_fired": record.get("last_fired"),
            "next_at": next_time.isoformat(timespec="seconds") if next_time else None,
        }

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
                if self._trigger_enabled(trigger):
                    items.append(self._definition_item(template, trigger))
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
        before = _snapshot(record)
        params = item.get("params") or {}
        if self._repeat_cooldown(item, record, now):
            return
        fire, reason = self._condition_met(item, record, params, now)
        if not fire:
            if _snapshot(record) != before:
                self._save_state()
            return
        if self._has_active_run(item["template_id"]):
            return
        self._mark_fired(key, record, reason)
        await self._start_template(item, reason)

    def _repeat_cooldown(
        self, item: dict[str, Any], record: dict[str, Any], now: datetime
    ) -> bool:
        """持续运行/存在条件每轮都成立，5 分钟内不重复触发。"""
        mode = str((item.get("params") or {}).get("mode") or "")
        if item["type"] not in {"process_trigger", "window_trigger"}:
            return False
        if mode not in {"running", "present"}:
            return False
        last = _parse_time(record.get("last_fired"))
        return bool(last and now - last < timedelta(minutes=5))

    def _condition_met(
        self,
        item: dict[str, Any],
        record: dict[str, Any],
        params: dict[str, Any],
        now: datetime,
    ) -> tuple[bool, str]:
        if item["type"] == "schedule_trigger":
            return self._check_schedule(record, params, now)
        if item["type"] == "process_trigger":
            return self._check_process(item["key"], record, params)
        if item["type"] == "window_trigger":
            return self._check_window(item["key"], record, params)
        return False, ""

    def _check_schedule(
        self, record: dict[str, Any], params: dict[str, Any], now: datetime
    ) -> tuple[bool, str]:
        if not self.config.automation.schedule_enabled:
            return False, ""
        if schedule_due(params, _parse_time(record.get("last_fired")), now):
            return True, "定时"
        return False, ""

    def _check_process(
        self, key: str, record: dict[str, Any], params: dict[str, Any]
    ) -> tuple[bool, str]:
        if not self.config.automation.process_enabled:
            return False, ""
        target = str(params.get("process_name") or "")
        exact = bool(params.get("exact", False))
        running = any(match_process(name, target, exact) for name in self._processes)
        was = bool(record.get("process_running", False))
        record["process_running"] = running
        self._state[key] = record
        return _transition(
            str(params.get("mode") or "started"),
            current=running,
            was=was,
            active_reason="进程运行中",
            start_reason="进程启动",
            stop_reason="进程退出",
            active_mode="running",
            start_mode="started",
            stop_mode="stopped",
        )

    def _check_window(
        self, key: str, record: dict[str, Any], params: dict[str, Any]
    ) -> tuple[bool, str]:
        if not self.config.automation.process_enabled:
            return False, ""
        contains = str(params.get("title_contains") or "").strip().lower()
        matched = bool(contains and contains in self._window.lower())
        was = bool(record.get("window_matched", False))
        record["window_matched"] = matched
        record["window_title"] = self._window[:200]
        self._state[key] = record
        return _transition(
            str(params.get("mode") or "appeared"),
            current=matched,
            was=was,
            active_reason="窗口存在",
            start_reason="窗口出现",
            stop_reason="窗口消失",
            active_mode="present",
            start_mode="appeared",
            stop_mode="disappeared",
        )

    def _has_active_run(self, template_id: str) -> bool:
        return any(
            str(run.get("template_id")) == str(template_id)
            and run.get("status") in {"queued", "running", "cancelling"}
            for run in self.runs.list(50)
        )

    def _mark_fired(self, key: str, record: dict[str, Any], reason: str) -> None:
        record["last_fired"] = now_iso()
        record["last_reason"] = reason
        self._state[key] = record
        self._save_state()

    async def _start_template(self, item: dict[str, Any], reason: str) -> None:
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
