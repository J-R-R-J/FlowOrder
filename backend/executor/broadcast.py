"""运行内广播总线。

广播只存在于一次运行内：发送端把数据包写入具名频道，接收端按名称读取。
发送端没有任何冷却；接收端自行维护冷却与丢弃策略（见 广播.txt）。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any

from ..util import json_safe

MAX_PACKETS_PER_CHANNEL = 1000


@dataclass
class BroadcastChannel:
    name: str
    packets: list[dict[str, Any]] = field(default_factory=list)
    closed: bool = False
    condition: threading.Condition = field(default_factory=threading.Condition)


class BroadcastBus:
    """线程安全、按名称分组的瞬时广播频道。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._channels: dict[str, BroadcastChannel] = {}
        self._sequence = 0

    def _channel(self, name: str) -> BroadcastChannel:
        with self._lock:
            channel = self._channels.get(name)
            if channel is None:
                channel = BroadcastChannel(name=name)
                self._channels[name] = channel
            return channel

    def publish(
        self,
        name: str,
        data: Any,
        *,
        duration: float = 0.0,
        sender: str = "",
    ) -> dict[str, Any]:
        """原子写入一个完整数据包，并唤醒所有等待者。"""
        channel_name = str(name or "").strip()
        if not channel_name:
            raise ValueError("广播名称不能为空")
        safe_duration = max(0.0, min(3600.0, float(duration or 0.0)))
        with self._lock:
            self._sequence += 1
            sequence = self._sequence
        channel = self._channel(channel_name)
        packet = {
            "seq": sequence,
            "name": channel_name,
            "data": json_safe(data, max_str=20000),
            "duration": safe_duration,
            "sender": sender,
            "sent_at": time.time(),
        }
        # 数据包在频道条件锁内一次写入，接收端不会看到半包。
        with channel.condition:
            if len(channel.packets) >= MAX_PACKETS_PER_CHANNEL:
                raise ValueError(f"广播「{channel_name}」数据包超过上限 {MAX_PACKETS_PER_CHANNEL}")
            channel.packets.append(packet)
            channel.condition.notify_all()
        return {
            "seq": sequence,
            "name": channel_name,
            "duration": safe_duration,
            "sender": sender,
        }

    def close(self, name: str) -> None:
        channel_name = str(name or "").strip()
        if not channel_name:
            return
        channel = self._channel(channel_name)
        with channel.condition:
            channel.closed = True
            channel.condition.notify_all()

    def close_all(self) -> None:
        with self._lock:
            channels = list(self._channels.values())
        for channel in channels:
            with channel.condition:
                channel.closed = True
                channel.condition.notify_all()

    def snapshot(self, name: str) -> tuple[list[dict[str, Any]], bool]:
        channel = self._channel(str(name or "").strip())
        with channel.condition:
            return list(channel.packets), channel.closed

    def wait(
        self,
        name: str,
        cursor: int,
        timeout: float,
    ) -> tuple[list[dict[str, Any]], bool, bool]:
        """等待新数据包；返回 (包列表, 是否关闭, 是否超时)。

        cursor 是调用方已见过的包数量。等待只观察该位置之后的新包。
        """
        channel = self._channel(str(name or "").strip())
        deadline = time.monotonic() + max(0.0, float(timeout or 0.0))
        with channel.condition:
            while len(channel.packets) <= cursor and not channel.closed:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return list(channel.packets), channel.closed, True
                channel.condition.wait(remaining)
            return list(channel.packets), channel.closed, False

    def stats(self) -> dict[str, Any]:
        with self._lock:
            channels = list(self._channels.values())
        result: dict[str, Any] = {}
        for channel in channels:
            with channel.condition:
                result[channel.name] = {
                    "packets": len(channel.packets),
                    "closed": channel.closed,
                }
        return {"channels": result}
