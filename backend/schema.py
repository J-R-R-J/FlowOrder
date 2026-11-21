"""工作流模板的结构校验与规范化。

模板是**纯数据**：只记录节点类型名、参数和连线，不含任何可执行代码。
这里的校验只关心结构是否自洽（ID 唯一、边引用存在、无环），
不关心节点类型是否已注册——未注册类型在加载时显示占位，
在执行时由引擎给出明确错误。
"""

from __future__ import annotations

import copy
from collections import deque
from typing import Any

SCHEMA_VERSION = "1.0.0"
MAX_NODES = 300
MAX_EDGES = 1200
MAX_GROUPS = 200


def _as_number(value: Any, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number:  # NaN
        return default
    return number


def _normalize_meta(
    template: dict[str, Any], errors: list[str], warnings: list[str]
) -> None:
    template.setdefault("schemaVersion", SCHEMA_VERSION)
    if not isinstance(template.get("schemaVersion"), str):
        template["schemaVersion"] = SCHEMA_VERSION
        warnings.append("schemaVersion 不是字符串，已回退为 1.0.0")

    name = template.get("name")
    if not isinstance(name, str) or not name.strip():
        template["name"] = "未命名流程"
        warnings.append("模板缺少 name，已使用“未命名流程”")
    template["description"] = str(template.get("description") or "")

    template_id = template.get("id")
    if template_id is not None and (
        not isinstance(template_id, str) or not template_id.strip()
    ):
        warnings.append("模板 id 为空，将在保存时生成")
        template.pop("id", None)

    variables = template.get("variables", {})
    if variables is None:
        variables = {}
    if not isinstance(variables, dict):
        errors.append("variables 必须是 JSON 对象")
        variables = {}
    template["variables"] = variables


def _normalize_nodes(
    raw_nodes: Any,
    errors: list[str],
    warnings: list[str],
    *,
    require_nodes: bool,
) -> list[dict[str, Any]] | None:
    if raw_nodes is None:
        raw_nodes = []
    if not isinstance(raw_nodes, list):
        errors.append("nodes 必须是数组")
        return None
    if len(raw_nodes) > MAX_NODES:
        errors.append(f"节点数量超过上限 {MAX_NODES}")
        return None
    if require_nodes and not raw_nodes:
        errors.append("流程至少需要一个节点")

    nodes: list[dict[str, Any]] = []
    seen_nodes: set[str] = set()
    for index, raw in enumerate(raw_nodes):
        if not isinstance(raw, dict):
            errors.append(f"第 {index + 1} 个节点不是对象")
            continue
        node_id = raw.get("id")
        if not isinstance(node_id, str) or not node_id.strip():
            node_id = f"n{index + 1}"
            warnings.append(f"第 {index + 1} 个节点缺少 id，已生成 {node_id}")
        node_id = node_id.strip()
        if node_id in seen_nodes:
            errors.append(f"节点 id 重复：{node_id}")
            continue
        seen_nodes.add(node_id)

        node_type = raw.get("type")
        if not isinstance(node_type, str) or not node_type.strip():
            errors.append(f"节点 {node_id} 缺少 type")
            continue

        params = raw.get("params", {})
        if params is None:
            params = {}
        if not isinstance(params, dict):
            errors.append(f"节点 {node_id} 的 params 必须是对象")
            params = {}

        label = raw.get("label")
        if label is not None and not isinstance(label, str):
            label = str(label)

        node = {
            "id": node_id,
            "type": node_type.strip(),
            "params": params,
            "x": _as_number(raw.get("x"), 80.0 + (index % 4) * 280.0),
            "y": _as_number(raw.get("y"), 80.0 + (index // 4) * 160.0),
        }
        if label:
            node["label"] = label[:120]
        if raw.get("muted") is True:
            node["muted"] = True
        if raw.get("bypassed") is True:
            node["bypassed"] = True
        if raw.get("collapsed") is True:
            node["collapsed"] = True
        if raw.get("cache") is True:
            node["cache"] = True
        param_ports = raw.get("param_ports")
        if isinstance(param_ports, list):
            clean_ports = [str(item) for item in param_ports if isinstance(item, str) and item]
            if clean_ports:
                node["param_ports"] = clean_ports[:64]
        nodes.append(node)
    return nodes


def _normalize_edges(
    raw_edges: Any,
    seen_nodes: set[str],
    errors: list[str],
    warnings: list[str],
) -> list[dict[str, Any]] | None:
    if raw_edges is None:
        raw_edges = []
    if not isinstance(raw_edges, list):
        errors.append("edges 必须是数组")
        return None
    if len(raw_edges) > MAX_EDGES:
        errors.append(f"连线数量超过上限 {MAX_EDGES}")
        return None

    edges: list[dict[str, Any]] = []
    seen_edges: set[tuple[str, str, str, str]] = set()
    for index, raw in enumerate(raw_edges):
        if not isinstance(raw, dict):
            errors.append(f"第 {index + 1} 条连线不是对象")
            continue
        source = raw.get("source")
        target = raw.get("target")
        if not isinstance(source, str) or source not in seen_nodes:
            errors.append(f"第 {index + 1} 条连线的 source 不存在")
            continue
        if not isinstance(target, str) or target not in seen_nodes:
            errors.append(f"第 {index + 1} 条连线的 target 不存在")
            continue
        if source == target:
            errors.append(f"节点 {source} 不能连接到自己")
            continue
        source_port = raw.get("source_port") or raw.get("sourcePort") or ""
        target_port = raw.get("target_port") or raw.get("targetPort") or ""
        key = (source, target, str(source_port), str(target_port))
        if key in seen_edges:
            warnings.append(f"忽略重复连线：{source} → {target}")
            continue
        seen_edges.add(key)
        edge_id = raw.get("id")
        if not isinstance(edge_id, str) or not edge_id:
            edge_id = f"e-{source}-{target}-{len(edges) + 1}"
        edges.append(
            {
                "id": edge_id,
                "source": source,
                "target": target,
                "source_port": str(source_port),
                "target_port": str(target_port),
            }
        )
    return edges


def _group_members(raw: dict[str, Any], seen_nodes: set[str]) -> list[str] | None:
    raw_ids = raw.get("node_ids")
    if not isinstance(raw_ids, list):
        return None
    members: list[str] = []
    for item in raw_ids:
        if isinstance(item, str) and item in seen_nodes and item not in members:
            members.append(item)
    return members


def _normalize_one_group(
    raw: Any, index: int, seen_nodes: set[str]
) -> tuple[dict[str, Any] | None, str]:
    if not isinstance(raw, dict):
        return None, f"第 {index + 1} 个分组不是对象，已忽略"
    group_id = str(raw.get("id") or f"g{index + 1}").strip() or f"g{index + 1}"
    members = _group_members(raw, seen_nodes)
    if members is None:
        return None, f"分组 {group_id} 缺少 node_ids，已忽略"
    if not members:
        return None, f"分组 {group_id} 没有有效节点，已忽略"
    title = str(raw.get("title") or "分组").strip()[:80] or "分组"
    return {"id": group_id, "title": title, "node_ids": members}, ""


def _normalize_groups(
    raw_groups: Any,
    seen_nodes: set[str],
    warnings: list[str],
) -> list[dict[str, Any]]:
    """分组只是画布标注：丢弃不存在的成员，不参与执行。"""
    if raw_groups is None:
        return []
    if not isinstance(raw_groups, list):
        warnings.append("groups 不是数组，已忽略")
        return []
    groups: list[dict[str, Any]] = []
    seen_groups: set[str] = set()
    for index, raw in enumerate(raw_groups[:MAX_GROUPS]):
        group, warning = _normalize_one_group(raw, index, seen_nodes)
        if warning:
            warnings.append(warning)
        if group is None:
            continue
        if group["id"] in seen_groups:
            warnings.append(f"分组 id 重复：{group['id']}，已忽略")
            continue
        seen_groups.add(group["id"])
        groups.append(group)
    if len(raw_groups) > MAX_GROUPS:
        warnings.append(f"分组数量超过上限 {MAX_GROUPS}，已截断")
    return groups


def validate_template(
    data: Any, *, require_nodes: bool = False
) -> tuple[dict[str, Any] | None, list[str], list[str]]:
    """返回 (规范化模板, 错误列表, 警告列表)。

    出现错误时第一个返回值是 ``None``；警告不阻止加载。
    """
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(data, dict):
        return None, ["模板必须是一个 JSON 对象"], warnings

    template = copy.deepcopy(data)
    _normalize_meta(template, errors, warnings)

    nodes = _normalize_nodes(
        template.get("nodes"), errors, warnings, require_nodes=require_nodes
    )
    if nodes is None:
        return None, errors, warnings
    template["nodes"] = nodes

    edges = _normalize_edges(
        template.get("edges"), {node["id"] for node in nodes}, errors, warnings
    )
    if edges is None:
        return None, errors, warnings
    template["edges"] = edges
    template["groups"] = _normalize_groups(
        template.get("groups"), {node["id"] for node in nodes}, warnings
    )

    cycle = find_cycle(template)
    if cycle:
        errors.append("流程存在环：" + " → ".join(cycle))
    if errors:
        return None, errors, warnings
    return template, [], warnings


def find_cycle(template: dict[str, Any]) -> list[str] | None:
    """Kahn 拓扑排序；若排不完，返回一条可读的环路径。"""
    nodes = [n["id"] for n in template.get("nodes", [])]
    indeg = {node_id: 0 for node_id in nodes}
    out: dict[str, list[str]] = {node_id: [] for node_id in nodes}
    for edge in template.get("edges", []):
        source = edge.get("source")
        target = edge.get("target")
        if source in indeg and target in indeg:
            indeg[target] += 1
            out[source].append(target)

    queue = deque(sorted(node_id for node_id, degree in indeg.items() if degree == 0))
    visited: list[str] = []
    while queue:
        node_id = queue.popleft()
        visited.append(node_id)
        for nxt in out[node_id]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                queue.append(nxt)

    if len(visited) == len(nodes):
        return None

    remaining = [node_id for node_id, degree in indeg.items() if degree > 0]
    # 从剩余节点沿出边找到回环，限制步数避免坏数据导致死循环。
    start = remaining[0]
    path = [start]
    current = start
    for _ in range(len(nodes) + 1):
        candidates = [nxt for nxt in out.get(current, []) if nxt in remaining]
        if not candidates:
            break
        current = candidates[0]
        if current in path:
            path = path[path.index(current) :] + [current]
            return path
        path.append(current)
    return remaining + [remaining[0]]


def topological_layers(template: dict[str, Any]) -> list[list[str]]:
    """给前端自动布局使用的分层结果。"""
    nodes = [n["id"] for n in template.get("nodes", [])]
    indeg = {node_id: 0 for node_id in nodes}
    out: dict[str, list[str]] = {node_id: [] for node_id in nodes}
    for edge in template.get("edges", []):
        if edge["source"] in indeg and edge["target"] in indeg:
            indeg[edge["target"]] += 1
            out[edge["source"]].append(edge["target"])
    layers: list[list[str]] = []
    current = sorted(node_id for node_id, degree in indeg.items() if degree == 0)
    seen: set[str] = set()
    while current:
        layers.append(current)
        seen.update(current)
        nxt: list[str] = []
        for node_id in current:
            for child in out[node_id]:
                indeg[child] -= 1
                if indeg[child] == 0 and child not in seen:
                    nxt.append(child)
        current = sorted(set(nxt))
    left = [node_id for node_id in nodes if node_id not in seen]
    if left:
        layers.append(left)
    return layers
