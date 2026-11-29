"""应用级依赖容器，避免路由之间互相 import。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import AppConfig, AppPaths
from .executor.service import RunService
from .executor.state import RunStore
from .loader import PluginLoader
from .registry import NodeRegistry
from .secrets import SecretStore
from .templates_store import TemplateStore
from .util import now_iso
from .ws.manager import ConnectionManager


@dataclass
class AppContext:
    paths: AppPaths
    config: AppConfig
    registry: NodeRegistry
    loader: PluginLoader
    manager: ConnectionManager
    templates: TemplateStore
    runs: RunStore
    run_service: RunService
    secrets: SecretStore | None = None
    triggers: Any = None
    version: str = "0.6.0"
    started_at: str = field(default_factory=now_iso)
    watcher: Any = None
    active_port: int = 0
    approvals: Any = None
    security: Any = None
    safe_mode: Any = None
    devsidecar: Any = None

    @property
    def frontend_dir(self) -> Path:
        from .config import frontend_dir

        return frontend_dir()

    def meta(self) -> dict[str, Any]:
        import platform
        import sys

        return {
            "app": "FlowOrder",
            "title": self.config.ui.window_title,
            "version": self.version,
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "data_dir": str(self.paths.root),
            "frontend_dir": str(self.frontend_dir),
            "node_count": self.loader.count(),
            "template_count": len(self.templates.list()),
            "dev_mode": self.config.dev_mode,
            "automation": self.config.automation.model_dump(),
            "agent": self.config.agent.model_dump(),
            "network": {
                "proxy_mode": self.config.network.proxy_mode,
                "http_proxy": self.config.network.http_proxy,
                "https_proxy": self.config.network.https_proxy,
            },
            "secrets_encrypted": bool(self.secrets and self.secrets.path.exists()),
            "started_at": self.started_at,
            "host": "127.0.0.1",
            "port": self.active_port or self.config.server.port,
            "configured_port": self.config.server.port,
            "port_mode": self.config.server.port_mode,
        }
