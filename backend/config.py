"""配置模型、数据目录与优先级解析。

优先级：命令行 > 环境变量 > ``%APPDATA%/FlowOrder/config.json`` > 默认值。
配置损坏时绝不让应用打不开：记录警告并使用默认值。
"""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .util import atomic_write_json, read_json

log = logging.getLogger("floworder.config")

HOST = "127.0.0.1"
DEFAULT_PORT = 33928


class ServerConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    host: str = HOST
    port: int = Field(default=DEFAULT_PORT, ge=0, le=65535)
    port_mode: Literal["fixed", "auto"] = "fixed"


class UIConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    window_title: str = "流序 FlowOrder"
    width: int = Field(default=1400, ge=900, le=3840)
    height: int = Field(default=800, ge=600, le=2160)


class ExecutorConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    max_concurrent_runs: int = Field(default=4, ge=1, le=32)
    node_workers: int = Field(default=2, ge=1, le=16)
    node_timeout: float = Field(default=120.0, ge=1.0, le=3600.0)
    on_error: Literal["abort", "continue"] = "abort"
    max_runs: int = Field(default=50, ge=5, le=500)
    log_limit: int = Field(default=500, ge=50, le=5000)


class StorageConfig(BaseModel):
    """本地数据清理策略；模板与节点插件永远不会被自动删除。"""

    model_config = ConfigDict(extra="ignore")

    auto_cleanup: bool = True
    retention_days: int = Field(default=7, ge=1, le=365)
    max_log_mb: int = Field(default=10, ge=1, le=500)
    max_upload_mb: int = Field(default=25, ge=1, le=200)
    max_uploads_mb: int = Field(default=500, ge=50, le=10000)
    keep_uploads: bool = True


class NetworkConfig(BaseModel):
    """网络出口设置。代理密码只保存在加密密钥库，不写入本配置。"""

    model_config = ConfigDict(extra="ignore")

    proxy_mode: Literal["system", "none", "manual"] = "system"
    http_proxy: str = ""
    https_proxy: str = ""
    no_proxy: str = "127.0.0.1,localhost"
    proxy_username: str = ""
    use_proxy_password: bool = True
    request_timeout: float = Field(default=60.0, ge=5.0, le=600.0)


class AutomationConfig(BaseModel):
    """触发器轮询策略；默认开启，但没有带触发节点的模板时不会运行。"""

    model_config = ConfigDict(extra="ignore")

    enabled: bool = True
    poll_seconds: int = Field(default=5, ge=2, le=300)
    schedule_enabled: bool = True
    process_enabled: bool = True
    allow_network_triggers: bool = True


class AgentConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    default_provider: str = "deepseek"
    default_model: str = ""
    default_reasoning: Literal["auto", "minimal", "low", "medium", "high"] = "auto"
    max_output_tokens: int = Field(default=4096, ge=64, le=65536)
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_router_model: str = ""
    router_timeout: float = Field(default=8.0, ge=1.0, le=120.0)


class SecurityConfig(BaseModel):
    """Agent 工具的权限等级与审批方式；豁免模式不落盘。"""

    model_config = ConfigDict(extra="ignore")

    permission_level: Literal["read_only", "scoped_write", "full"] = "read_only"
    approval_mode: Literal["human", "auto_ai"] = "human"
    allowed_write_dirs: list[str] = Field(default_factory=list, max_length=32)
    auto_provider: str = "deepseek"
    auto_model: str = "deepseek-chat"


class DesktopConfig(BaseModel):
    """桌面自动化：默认关闭，急停热键始终注册。"""

    model_config = ConfigDict(extra="ignore")

    estop_hotkey: str = "ctrl+alt+shift+f12"



class AppConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    schemaVersion: int = 2
    server: ServerConfig = Field(default_factory=ServerConfig)
    ui: UIConfig = Field(default_factory=UIConfig)
    executor: ExecutorConfig = Field(default_factory=ExecutorConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    network: NetworkConfig = Field(default_factory=NetworkConfig)
    automation: AutomationConfig = Field(default_factory=AutomationConfig)
    agent: AgentConfig = Field(default_factory=AgentConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    desktop: DesktopConfig = Field(default_factory=DesktopConfig)
    dev_mode: bool = False


@dataclass
class AppPaths:
    """运行时数据目录（默认 ``%APPDATA%/FlowOrder``）。"""

    root: Path
    config_file: Path | None = None

    def __post_init__(self) -> None:
        self.root = Path(self.root).expanduser().resolve()

    @property
    def config_path(self) -> Path:
        return Path(self.config_file) if self.config_file else self.root / "config.json"

    @property
    def nodes_dir(self) -> Path:
        return self.root / "nodes"

    @property
    def plugin_libs_dir(self) -> Path:
        """用户插件的第三方依赖目录（pip --target 到这里）。"""
        return self.root / "plugin_libs"

    @property
    def templates_dir(self) -> Path:
        return self.root / "templates"

    @property
    def logs_dir(self) -> Path:
        return self.root / "logs"

    @property
    def runs_dir(self) -> Path:
        return self.root / "runs"

    def ensure(self) -> None:
        for directory in (
            self.root,
            self.config_path.parent,
            self.nodes_dir,
            self.plugin_libs_dir,
            self.templates_dir,
            self.logs_dir,
            self.runs_dir,
            self.root / "knowledge",
            self.root / "databases",
        ):
            directory.mkdir(parents=True, exist_ok=True)


def platform_data_dir() -> Path:
    """固定位置：用于查找自定义数据目录的指针文件，不随自定义目录变化。"""
    appdata = os.environ.get("APPDATA", "").strip()
    if appdata:
        return Path(appdata) / "FlowOrder"
    return Path.home() / ".floworder"


def default_data_dir() -> Path:
    override = os.environ.get("FLOWORDER_DATA_DIR", "").strip()
    if override:
        return Path(override)
    return platform_data_dir()


def resource_root() -> Path:
    """内置节点、前端与示例模板所在目录（兼容 PyInstaller onedir）。"""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def builtin_nodes_dir() -> Path:
    return resource_root() / "builtin_nodes"


def builtin_templates_dir() -> Path:
    return resource_root() / "templates"


def frontend_dir() -> Path:
    return resource_root() / "frontend"


def _env_port() -> int | None:
    raw = os.environ.get("FLOWORDER_PORT", "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        log.warning("环境变量 FLOWORDER_PORT 不是整数：%s", raw)
        return None
    if not 0 <= value <= 65535:
        log.warning("环境变量 FLOWORDER_PORT 超出范围：%s", raw)
        return None
    return value


def _env_port_mode() -> str | None:
    raw = os.environ.get("FLOWORDER_PORT_MODE", "").strip().lower()
    return raw if raw in {"fixed", "auto"} else None


def _env_dev_mode() -> bool | None:
    raw = os.environ.get("FLOWORDER_DEV", "").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return None


def _load_existing_config(path: Path) -> tuple[AppConfig, list[str], bool]:
    """读取配置；返回 (config, warnings, 是否需要落盘)。"""
    warnings: list[str] = []
    config = AppConfig()
    if not path.exists():
        warnings.append("首次启动，已生成默认配置")
        return config, warnings, True
    try:
        raw = read_json(path)
        config = AppConfig.model_validate(raw)
        # 0.1 的默认窗口在 125% DPI 下会让画布过窄、节点文字过小；
        # 仅当用户仍停留在旧默认尺寸时迁移，保留自定义尺寸。
        if config.schemaVersion < 2:
            if config.ui.width == 1280 and config.ui.height == 800:
                config.ui.width = 1400
            config.schemaVersion = 2
            warnings.append("已将旧版默认窗口宽度迁移为 1400，提升画布可读性")
            return config, warnings, True
    except (OSError, ValueError, ValidationError) as exc:
        warnings.append(f"配置文件解析失败，已使用默认配置：{exc}")
        log.warning("配置文件解析失败：%s", exc)
        try:
            backup = path.with_suffix(path.suffix + ".bad")
            backup.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        except OSError:
            pass
        config = AppConfig()
    return config, warnings, False


def _apply_overrides(
    config: AppConfig,
    *,
    cli_port: int | None,
    cli_port_mode: str | None,
    cli_dev: bool | None,
) -> None:
    env_port = _env_port()
    env_mode = _env_port_mode()
    env_dev = _env_dev_mode()
    if env_port is not None:
        config.server.port = env_port
    if env_mode is not None:
        config.server.port_mode = env_mode  # type: ignore[assignment]
    if env_dev is not None:
        config.dev_mode = env_dev
    if cli_port is not None:
        config.server.port = cli_port
    if cli_port_mode in {"fixed", "auto"}:
        config.server.port_mode = cli_port_mode  # type: ignore[assignment]
    if cli_dev is not None:
        config.dev_mode = cli_dev
    if config.server.host != HOST:
        config.server.host = HOST


def load_config(
    paths: AppPaths,
    *,
    cli_port: int | None = None,
    cli_port_mode: str | None = None,
    cli_dev: bool | None = None,
) -> tuple[AppConfig, list[str]]:
    """读取并合并配置，返回 (配置, 警告列表)。"""
    config, warnings, save_needed = _load_existing_config(paths.config_path)
    if save_needed:
        save_config(paths, config)
    host_before = config.server.host
    _apply_overrides(
        config, cli_port=cli_port, cli_port_mode=cli_port_mode, cli_dev=cli_dev
    )
    if host_before != HOST:
        warnings.append("host 只能绑定 127.0.0.1，已强制修正")
    return config, warnings


def save_config(paths: AppPaths, config: AppConfig) -> None:
    atomic_write_json(paths.config_path, config.model_dump())
