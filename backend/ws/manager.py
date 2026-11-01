"""WebSocket 连接池与线程安全广播。

执行引擎在工作线程里运行，不能直接 ``await``；
统一通过 :meth:`broadcast_threadsafe` 切回事件循环。
每个连接有独立的小队列，慢客户端只会丢自己的旧消息，
不会阻塞广播或拖垮内存。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from starlette.websockets import WebSocket

log = logging.getLogger("floworder.ws")


@dataclass
class _Connection:
    ws: WebSocket
    queue: asyncio.Queue
    task: asyncio.Task


class ConnectionManager:
    QUEUE_SIZE = 256

    def __init__(self) -> None:
        self._connections: dict[WebSocket, _Connection] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self.dropped = 0

    @property
    def loop(self) -> asyncio.AbstractEventLoop | None:
        return self._loop

    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        queue: asyncio.Queue = asyncio.Queue(maxsize=self.QUEUE_SIZE)
        task = asyncio.create_task(self._sender(ws, queue), name="floworder-ws-sender")
        self._connections[ws] = _Connection(ws=ws, queue=queue, task=task)

    async def _sender(self, ws: WebSocket, queue: asyncio.Queue) -> None:
        try:
            while True:
                message = await queue.get()
                if message is None:
                    return
                await ws.send_json(message)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.debug("WebSocket 发送失败，移除连接", exc_info=True)
        finally:
            conn = self._connections.pop(ws, None)
            if conn is not None and conn.task is not asyncio.current_task():
                conn.task.cancel()

    async def disconnect(self, ws: WebSocket) -> None:
        conn = self._connections.pop(ws, None)
        if conn is not None:
            conn.task.cancel()
            try:
                await conn.task
            except (asyncio.CancelledError, Exception):
                pass

    async def send(self, ws: WebSocket, message: dict[str, Any]) -> None:
        conn = self._connections.get(ws)
        if conn is None:
            return
        self._put(conn, message)

    async def broadcast(self, message: dict[str, Any]) -> None:
        for conn in list(self._connections.values()):
            self._put(conn, message)

    def _put(self, conn: _Connection, message: dict[str, Any]) -> None:
        try:
            conn.queue.put_nowait(message)
        except asyncio.QueueFull:
            # 丢弃最旧的一条，保证界面还能看到最新状态。
            try:
                conn.queue.get_nowait()
                self.dropped += 1
            except asyncio.QueueEmpty:
                pass
            try:
                conn.queue.put_nowait(message)
            except asyncio.QueueFull:
                self.dropped += 1

    def broadcast_threadsafe(self, message: dict[str, Any]) -> None:
        loop = self._loop
        if loop is None or loop.is_closed() or not loop.is_running():
            return
        try:
            future = asyncio.run_coroutine_threadsafe(self.broadcast(message), loop)
        except RuntimeError:
            return

        def _done(fut) -> None:
            try:
                fut.result()
            except Exception:
                log.debug("跨线程广播失败", exc_info=True)

        future.add_done_callback(_done)

    @property
    def count(self) -> int:
        return len(self._connections)

    async def close_all(self) -> None:
        for conn in list(self._connections.values()):
            conn.task.cancel()
        self._connections.clear()
