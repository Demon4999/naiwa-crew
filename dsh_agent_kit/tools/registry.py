"""工具注册表：加载 schema、校验入参、分发到执行器。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .handlers import HANDLERS, READONLY_TOOLS, ToolContext

_SCHEMA_PATH = Path(__file__).with_name("schemas.json")
_PARAM_TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict}


def load_schemas() -> list[dict]:
    with open(_SCHEMA_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)


def schema_map() -> dict[str, dict]:
    return {item["function"]["name"]: item["function"] for item in load_schemas()}


def select_tools(names: list[str] | None = None) -> list[dict]:
    """按名字过滤工具列表；names 为 None 时返回全部。"""
    schemas = load_schemas()
    if names is None:
        return schemas
    wanted = set(names)
    return [item for item in schemas if item["function"]["name"] in wanted]


def readonly_subset() -> list[dict]:
    return [item for item in load_schemas() if item["function"]["name"] in READONLY_TOOLS]


def validate_arguments(fn: dict, args: dict[str, Any]) -> str | None:
    """做最小可用校验：必填、类型、未知字段。返回错误文本或 None。"""
    params = fn.get("parameters", {})
    props: dict = params.get("properties", {})
    for key in params.get("required", []):
        if key not in args:
            return f"缺少必填参数 {key}"
    if params.get("additionalProperties") is False:
        for key in args:
            if key not in props:
                return f"出现未定义参数 {key}；允许的参数是 {', '.join(props) or '(无)'}"
    for key, value in args.items():
        spec = props.get(key)
        if not spec:
            continue
        expected = _PARAM_TYPES.get(spec.get("type", ""))
        if expected and not isinstance(value, expected):
            return f"参数 {key} 类型应为 {spec['type']}，收到 {type(value).__name__}"
        if "enum" in spec and value not in spec["enum"]:
            return f"参数 {key} 只能是 {spec['enum']} 之一"
    return None


def dispatch(name: str, args: dict[str, Any], ctx: ToolContext) -> str:
    handler = HANDLERS.get(name)
    if handler is None:
        return f"未知工具：{name}。可用工具：{', '.join(HANDLERS)}"
    err = validate_arguments(schema_map()[name], args)
    if err:
        return f"参数错误（{name}）：{err}"
    try:
        return handler(ctx, **args)
    except TypeError as exc:
        return f"参数不匹配（{name}）：{exc}"
    except Exception as exc:  # 工具内部异常要变成模型可读的结果，而不是中断循环
        return f"工具执行异常（{name}）：{type(exc).__name__}: {exc}"
