"""SQLite 连接护栏：只读默认、禁用扩展/ATTACH、限制危险 PRAGMA 与查询时长。

参数化查询只防值注入；表名/列名仍由 SQL 作者控制。这里用 SQLite
authorizer 在连接层拒绝跨库、扩展加载与只读模式下的写操作，并用
progress handler 给长查询一个硬截止时间。
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

# 只读模式允许的 PRAGMA（用于元数据查询），其余一律拒绝。
ALLOWED_PRAGMAS = frozenset(
    {"table_info", "table_xinfo", "index_list", "index_info", "foreign_key_list", "database_list"}
)
DENIED_FUNCTIONS = frozenset({"load_extension", "readfile", "writefile"})

_WRITE_ACTIONS = {
    getattr(sqlite3, name)
    for name in (
        "SQLITE_INSERT",
        "SQLITE_UPDATE",
        "SQLITE_DELETE",
        "SQLITE_CREATE_INDEX",
        "SQLITE_CREATE_TABLE",
        "SQLITE_CREATE_TEMP_INDEX",
        "SQLITE_CREATE_TEMP_TABLE",
        "SQLITE_CREATE_TEMP_TRIGGER",
        "SQLITE_CREATE_TEMP_VIEW",
        "SQLITE_CREATE_TRIGGER",
        "SQLITE_CREATE_VIEW",
        "SQLITE_CREATE_VTABLE",
        "SQLITE_DROP_INDEX",
        "SQLITE_DROP_TABLE",
        "SQLITE_DROP_TEMP_INDEX",
        "SQLITE_DROP_TEMP_TABLE",
        "SQLITE_DROP_TEMP_TRIGGER",
        "SQLITE_DROP_TEMP_VIEW",
        "SQLITE_DROP_TRIGGER",
        "SQLITE_DROP_VIEW",
        "SQLITE_DROP_VTABLE",
        "SQLITE_ALTER_TABLE",
        "SQLITE_REINDEX",
        "SQLITE_ANALYZE",
    )
    if hasattr(sqlite3, name)
}


def _authorizer(read_only: bool):
    def callback(action, arg1, arg2, dbname, trigger):  # noqa: ANN001
        if action in {sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH}:
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_PRAGMA:
            name = str(arg1 or arg2 or "").strip().lower()
            return sqlite3.SQLITE_OK if name in ALLOWED_PRAGMAS else sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_FUNCTION and str(arg2 or "").lower() in DENIED_FUNCTIONS:
            return sqlite3.SQLITE_DENY
        if read_only and action in _WRITE_ACTIONS:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    return callback


def open_database(
    path: Path,
    *,
    read_only: bool,
    timeout: float = 10.0,
    max_seconds: float = 10.0,
):
    """打开数据库并安装 authorizer / 查询截止时间。"""
    target = Path(path)
    if read_only:
        connection = sqlite3.connect(
            f"{target.as_uri()}?mode=ro", uri=True, timeout=timeout
        )
    else:
        connection = sqlite3.connect(target, timeout=timeout)
    try:
        connection.enable_load_extension(False)
        if read_only:
            connection.execute("PRAGMA query_only=ON")
        connection.set_authorizer(_authorizer(read_only))
        deadline = time.monotonic() + max(0.1, float(max_seconds))
        connection.set_progress_handler(
            lambda: 1 if time.monotonic() > deadline else 0, 10_000
        )
    except BaseException:
        connection.close()
        raise
    return connection
