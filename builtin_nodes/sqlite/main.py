from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from backend.audit import audit_context
from backend.files import resolve_under
from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import parse_json, render_template
from backend.sqlite_guard import open_database

MAX_SQL_CHARS = 100_000


def _params(value: Any) -> Any:
    if value is None:
        return ()
    if isinstance(value, dict):
        return value
    if isinstance(value, (list, tuple)):
        return tuple(value)
    return (value,)


@register
class SQLiteNode(BaseNode):
    type_name = "sqlite"
    display_name = "SQLite 数据库"
    description = "查询或写入本地 SQLite 数据库；query 默认只读，禁用 ATTACH/扩展加载与危险 PRAGMA。"
    category = "数据"
    icon = "▤"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [
        PortSpec("rows", "array", "结果行"),
        PortSpec("columns", "array", "列名"),
        PortSpec("count", "integer", "行数"),
        PortSpec("affected", "integer", "影响行数"),
        PortSpec("last_insert_id", "integer", "最后插入 ID"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "database": {"type": "string", "title": "数据库文件", "default": "floworder.db"},
            "operation": {"type": "string", "title": "操作", "enum": ["query", "execute"], "default": "query"},
            "sql": {"type": "string", "title": "SQL", "format": "textarea", "default": "SELECT 1 AS ok"},
            "params": {"type": "string", "title": "参数", "format": "textarea", "default": "[]"},
            "read_only": {"type": "boolean", "title": "只读打开", "default": False},
            "max_rows": {"type": "integer", "title": "最多返回行数", "default": 200},
            "timeout": {"type": "number", "title": "查询超时（秒）", "default": 10},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        if os.environ.get("FLOWORDER_IN_WORKER") != "1":
            from backend.isolate import run_node_isolated

            services = getattr(context, "services", {}) or {}
            paths = services.get("paths")
            if paths is None:
                raise RuntimeError("SQLite 节点缺少数据目录服务")
            try:
                timeout = float(self.params.get("timeout") or 10)
            except (TypeError, ValueError):
                timeout = 10.0
            return run_node_isolated(
                "sqlite",
                self.params,
                inputs,
                timeout=max(1.0, min(timeout, 60.0)) + 10,
                data_dir=getattr(paths, "root", None),
            )
        return self._perform(inputs, context)

    def _perform(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        services = getattr(context, "services", {}) or {}
        paths = services.get("paths")
        if paths is None:
            raise RuntimeError("SQLite 节点缺少数据目录服务")
        name = Path(str(self.params.get("database") or "floworder.db")).name
        if not name:
            raise ValueError("请填写数据库文件名")
        root = Path(paths.root) / "databases"
        root.mkdir(parents=True, exist_ok=True)
        target = resolve_under(root, name)
        operation = str(self.params.get("operation") or "query")
        if operation not in {"query", "execute"}:
            raise ValueError(f"未知 SQLite 操作：{operation}")
        read_only = operation == "query" or bool(self.params.get("read_only", False))
        sql = render_template(str(self.params.get("sql") or ""), inputs).strip()
        if not sql:
            raise ValueError("SQL 为空")
        if len(sql) > MAX_SQL_CHARS:
            raise ValueError(f"SQL 超过 {MAX_SQL_CHARS} 字符上限")
        raw_params = render_template(str(self.params.get("params") or "[]"), inputs)
        params = parse_json(raw_params, [])
        if params is None:
            params = []
        max_rows = max(1, min(int(self.params.get("max_rows") or 200), 2000))
        max_seconds = float(self.params.get("timeout") or 10)
        connection = open_database(
            target, read_only=read_only, timeout=10, max_seconds=max_seconds
        )
        try:
            cursor = connection.cursor()
            cursor.execute(sql, _params(params))
            columns = [item[0] for item in (cursor.description or [])]
            rows: list[dict[str, Any]] = []
            for row in cursor.fetchmany(max_rows) if cursor.description else []:
                rows.append({columns[index]: value for index, value in enumerate(row)})
            affected = cursor.rowcount if cursor.rowcount is not None else -1
            last_id = cursor.lastrowid
            if not read_only:
                connection.commit()
            context.log(
                "",
                f"SQLite {operation} · {name} · {len(rows)} 行",
                "info",
            )
            audit_context(
                context,
                "node.sqlite",
                action=operation,
                target=name,
                detail={"rows": len(rows), "read_only": read_only},
            )
            return {
                "rows": rows,
                "columns": columns,
                "count": len(rows),
                "affected": affected,
                "last_insert_id": last_id,
            }
        except sqlite3.Error as exc:
            if not read_only:
                connection.rollback()
            audit_context(
                context,
                "node.sqlite",
                action=operation,
                target=name,
                outcome="denied",
                detail={"error": str(exc)[:300]},
            )
            raise ValueError(f"SQLite 执行失败：{exc}") from exc
        finally:
            connection.close()
