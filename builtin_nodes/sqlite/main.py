from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from backend.files import resolve_under
from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import parse_json, render_template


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
    description = "查询或写入本地 SQLite 数据库。"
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
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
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
        read_only = bool(self.params.get("read_only", False))
        sql = render_template(str(self.params.get("sql") or ""), inputs).strip()
        if not sql:
            raise ValueError("SQL 为空")
        raw_params = render_template(str(self.params.get("params") or "[]"), inputs)
        params = parse_json(raw_params, [])
        if params is None:
            params = []
        max_rows = max(1, min(int(self.params.get("max_rows") or 200), 2000))

        if read_only:
            connection = sqlite3.connect(
                f"{target.as_uri()}?mode=ro",
                uri=True,
                timeout=10,
            )
        else:
            connection = sqlite3.connect(target, timeout=10)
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
                f"SQLite {self.params.get('operation') or 'query'} · {name} · {len(rows)} 行",
                "info",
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
            raise ValueError(f"SQLite 执行失败：{exc}") from exc
        finally:
            connection.close()
