"""消息构造与上下文裁剪。

内部统一用 OpenAI 风格的消息字典，适配层再按目标端点做折算。
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterable

CJK = re.compile(r"[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]")


def estimate_tokens(text: str) -> int:
    """粗估 token 数：中日韩字符约 1 字 1 token，其余约 4 字符 1 token。"""
    if not text:
        return 0
    cjk = len(CJK.findall(text))
    return cjk + max(0, (len(text) - cjk) // 4)


def system_message(text: str) -> dict:
    return {"role": "system", "content": text}


def user_message(text: str) -> dict:
    return {"role": "user", "content": text}


def assistant_message(content: str | None, tool_calls: list[dict] | None = None) -> dict:
    msg: dict[str, Any] = {"role": "assistant", "content": content or ""}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return msg


def tool_result_message(tool_call_id: str, content: str, name: str | None = None) -> dict:
    msg: dict[str, Any] = {"role": "tool", "tool_call_id": tool_call_id, "content": content}
    if name:
        msg["name"] = name
    return msg


def wrap_environment(info: dict) -> str:
    """把环境信息拼成一段纯文本，避免依赖任何私有字段。"""
    lines = [f"{k}: {v}" for k, v in info.items() if v not in (None, "")]
    return "<environment>\n" + "\n".join(lines) + "\n</environment>"


def _as_arguments_string(value: Any) -> str:
    """调用参数在网络协议里必须是 JSON 字符串，部分端点会直接回对象。"""
    if value is None or value == "":
        return "{}"
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def sanitize_outgoing(messages: Iterable[dict]) -> list[dict]:
    """去掉不该回灌的字段，并修正空 content 的类型。

    思考型模型返回的 reasoning_content 属于本轮输出，重放会让上游接口报错，
    这里统一剔除；同时保证 assistant 带 tool_calls 时 content 是字符串。
    """
    cleaned: list[dict] = []
    for msg in messages:
        role = msg.get("role")
        if role == "assistant":
            item = {"role": "assistant", "content": msg.get("content") or ""}
            if msg.get("tool_calls"):
                item["tool_calls"] = [
                    {
                        "id": call.get("id"),
                        "type": "function",
                        "function": {
                            "name": call["function"]["name"],
                            "arguments": _as_arguments_string(call["function"].get("arguments")),
                        },
                    }
                    for call in msg["tool_calls"]
                ]
            cleaned.append(item)
        elif role == "tool":
            cleaned.append(
                {
                    "role": "tool",
                    "tool_call_id": msg.get("tool_call_id"),
                    "content": str(msg.get("content") or ""),
                }
            )
        else:
            cleaned.append({"role": role, "content": msg.get("content") or ""})
    return cleaned


def _message_tokens(msg: dict) -> int:
    total = estimate_tokens(str(msg.get("content") or ""))
    for call in msg.get("tool_calls") or []:
        total += estimate_tokens(json.dumps(call.get("function", {}), ensure_ascii=False))
    return total + 4


def trim_messages(messages: list[dict], budget: int, keep_last: int = 6) -> list[dict]:
    """按预算裁剪历史：保留 system 与最近若干条，从最早的非系统消息开始丢。

    单条工具结果过长时先原地缩略，再考虑整条丢弃，尽量保住「谁调了什么」的骨架。
    """
    if budget <= 0:
        return messages
    total = sum(_message_tokens(m) for m in messages)
    if total <= budget:
        return messages

    trimmed = list(messages)
    for i, msg in enumerate(trimmed):
        if msg.get("role") != "tool":
            continue
        content = str(msg.get("content") or "")
        if estimate_tokens(content) <= 2000:
            continue
        head = content[:4000]
        trimmed[i] = {**msg, "content": head + "\n...[工具输出已缩略]..."}
    total = sum(_message_tokens(m) for m in trimmed)
    if total <= budget:
        return trimmed

    head_msgs = [m for m in trimmed if m.get("role") == "system"]
    rest = [m for m in trimmed if m.get("role") != "system"]
    keep = rest[-keep_last:]
    droppable = rest[:-keep_last]

    while droppable and total > budget:
        dropped = droppable.pop(0)
        total -= _message_tokens(dropped)
        # 丢弃 assistant 调用后，对应的 tool 结果也一并丢，避免出现孤立的 tool 消息
        if dropped.get("tool_calls"):
            ids = {c.get("id") for c in dropped["tool_calls"]}
            droppable = [d for d in droppable if not (d.get("role") == "tool" and d.get("tool_call_id") in ids)]
            total = sum(_message_tokens(m) for m in droppable + keep + head_msgs)

    return head_msgs + droppable + keep
