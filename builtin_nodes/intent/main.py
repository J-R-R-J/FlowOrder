from __future__ import annotations

import json
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import parse_json, pick_path, render_template


def _extract_json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        pass
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        try:
            return json.loads("\n".join(lines).strip())
        except ValueError:
            pass
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        end = text.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except ValueError:
                continue
    return None


def _input_text(inputs: dict[str, Any], field: str = "") -> str:
    payload = pick_path(inputs, field, None) if field else inputs.get("input")
    if payload is None:
        payload = inputs.get("input")
    if isinstance(payload, str):
        return payload
    if isinstance(payload, dict):
        for key in ("text", "content", "message", "query", "input"):
            if key in payload and isinstance(payload[key], str):
                return payload[key]
    if payload is None:
        return ""
    return json.dumps(payload, ensure_ascii=False)


@register
class IntentNode(BaseNode):
    type_name = "intent"
    display_name = "意图识别 / 问题分类"
    description = "用大模型将输入匹配到预设意图，并激活对应分类分支。"
    category = "AI 模型"
    icon = "◈"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [
        PortSpec("result", "dict", "分类结果"),
        PortSpec("case_1", "any", "分类 1"),
        PortSpec("case_2", "any", "分类 2"),
        PortSpec("case_3", "any", "分类 3"),
        PortSpec("case_4", "any", "分类 4"),
        PortSpec("else", "any", "未命中"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "provider": {
                "type": "string",
                "title": "模型提供商",
                "enum": ["deepseek", "kimi", "qwen", "glm", "volcengine", "openai"],
                "default": "deepseek",
            },
            "model": {"type": "string", "title": "模型 / 接入点", "default": ""},
            "categories": {
                "type": "string",
                "title": "分类定义",
                "format": "textarea",
                "default": "[]",
            },
            "input_field": {"type": "string", "title": "输入字段路径", "default": ""},
            "query": {
                "type": "string",
                "title": "分类文本模板",
                "format": "textarea",
                "default": "",
            },
            "system_prompt": {
                "type": "string",
                "title": "系统提示词",
                "format": "textarea",
                "default": "你是一个严格的文本分类器。只返回 JSON，不要解释。",
            },
            "temperature": {"type": "number", "title": "温度", "default": 0.0, "minimum": 0, "maximum": 2},
            "max_tokens": {"type": "integer", "title": "最大输出 Token", "default": 512, "minimum": 1, "maximum": 65536},
            "timeout": {"type": "number", "title": "超时（秒）", "default": 60},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        from backend.providers import chat, get_provider

        services = getattr(context, "services", {}) or {}
        config = services.get("config")
        secrets = services.get("secrets")
        if config is None or secrets is None:
            raise RuntimeError("意图识别节点缺少运行服务（config/secrets）")

        raw_categories = parse_json(self.params.get("categories"), [])
        if isinstance(raw_categories, dict):
            raw_categories = raw_categories.get("categories", [])
        if not isinstance(raw_categories, list):
            raise ValueError("分类定义必须是 JSON 数组")
        categories: list[dict[str, str]] = []
        for item in raw_categories[:8]:
            if isinstance(item, str):
                categories.append({"label": item, "description": ""})
            elif isinstance(item, dict):
                label = str(item.get("label") or item.get("name") or "").strip()
                if label:
                    categories.append(
                        {
                            "label": label,
                            "description": str(
                                item.get("description") or item.get("desc") or ""
                            ),
                        }
                    )
        if not categories:
            raise ValueError("请至少配置一个分类")

        field = str(self.params.get("input_field") or "").strip()
        raw_query = str(self.params.get("query") or "").strip()
        query = (
            render_template(raw_query, inputs).strip()
            if raw_query
            else _input_text(inputs, field)
        )
        if not query.strip():
            raise ValueError("分类输入为空")

        provider_id = str(
            self.params.get("provider") or config.agent.default_provider or "deepseek"
        )
        provider = get_provider(provider_id)
        model = str(self.params.get("model") or "").strip()
        if not model:
            default_model = config.agent.default_model.strip()
            if default_model and config.agent.default_provider != provider.id:
                default_model = ""
            model = default_model or (provider.models[0] if provider.models else "")
        if not model:
            raise ValueError("请填写模型名称")

        catalog = "\n".join(
            f"{index + 1}. {item['label']}"
            + (f"：{item['description']}" if item["description"] else "")
            for index, item in enumerate(categories)
        )
        system_prompt = str(
            self.params.get("system_prompt") or "你是一个严格的文本分类器。只返回 JSON。"
        )
        prompt = (
            "把下面的输入分类到给定类别中。\n"
            f"类别：\n{catalog}\n\n"
            f"输入：\n{query}\n\n"
            '只返回 JSON：{"classificationId": 1, "label": "类别名", "reason": "简短原因"}。'
            '无法归类时 classificationId 使用 0，label 使用 "未命中"。'
        )
        result = chat(
            provider_id=provider_id,
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ],
            config=config,
            store=secrets,
            temperature=max(0.0, min(2.0, float(self.params.get("temperature", 0.0)))),
            max_tokens=max(1, min(65536, int(self.params.get("max_tokens") or 512))),
            reasoning_effort="auto",
            response_format="json",
            timeout=float(self.params.get("timeout") or 60),
        )
        parsed = _extract_json(result["text"]) or {}
        if isinstance(parsed, list) and parsed:
            parsed = parsed[0]
        if not isinstance(parsed, dict):
            parsed = {}

        classification_id = 0
        for key in ("classificationId", "classification_id", "id", "index", "categoryId"):
            try:
                candidate = int(parsed.get(key))
            except (TypeError, ValueError):
                continue
            if 1 <= candidate <= len(categories):
                classification_id = candidate
                break
        label = str(parsed.get("label") or parsed.get("intent") or "").strip()
        if not classification_id and label:
            for index, item in enumerate(categories):
                if item["label"].lower() == label.lower():
                    classification_id = index + 1
                    break
        if not classification_id:
            lowered = (result["text"] or "").lower()
            for index, item in enumerate(categories):
                if item["label"].lower() in lowered:
                    classification_id = index + 1
                    label = item["label"]
                    break
        if classification_id:
            label = categories[classification_id - 1]["label"]
        else:
            label = label or "未命中"
        reason = str(parsed.get("reason") or "").strip()[:500]
        port = f"case_{classification_id}" if 1 <= classification_id <= 4 else "else"
        context.log(
            "",
            f"意图分类 → {label}（ID {classification_id}，{provider.name} {result['elapsed_ms']} ms）",
            "info",
        )
        payload = {
            "intent": label,
            "classificationId": classification_id,
            "reason": reason,
            "port": port,
            "provider": result["provider"],
            "model": result["model"],
        }
        return {
            "result": payload,
            "intent": label,
            "classificationId": classification_id,
            "reason": reason,
            "port": port,
            "provider": result["provider"],
            "model": result["model"],
            "usage": result["usage"],
            "_active_ports": [port],
        }
