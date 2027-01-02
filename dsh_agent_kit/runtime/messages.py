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


def estimate_messages_tokens(messages: Iterable[dict]) -> int:
    """粗估一组消息的 token 数，供预算兜底与裁剪共用。"""
    return sum(_message_tokens(message) for message in messages)


def _group_messages(messages: list[dict]) -> list[list[dict]]:
    """把连续的 assistant(tool_calls) 与其 tool 结果绑成一个不可拆的组。"""
    groups: list[list[dict]] = []
    has_call = False
    for msg in messages:
        role = msg.get("role")
        if role == "assistant" and msg.get("tool_calls"):
            groups.append([msg])
            has_call = True
        elif role == "tool":
            if has_call:
                groups[-1].append(msg)
            else:
                # 输入里已有的孤立 tool 结果不应继续发给模型。
                continue
        else:
            groups.append([msg])
            has_call = False
    return groups


def trim_messages(messages: list[dict], budget: int, keep_last: int = 6, *,
                  threshold: float = 1.0, target: float | None = None,
                  summarize: bool = True) -> list[dict]:
    """按时间顺序保留系统消息和最近的完整组，必要时允许必保组超过软预算。

    threshold 是触发压缩的占用比例；触发后压到 target（默认 0.75 * threshold），
    避免只把上下文压回阈值边缘导致下一步立刻再次触发。
    """
    if budget <= 0:
        return messages
    trigger = max(1, int(budget * threshold)) if 0 < threshold <= 1 else budget
    if estimate_messages_tokens(messages) <= trigger:
        return messages
    target_ratio = target if target is not None and 0 < target < threshold else threshold * 0.75
    target_tokens = max(1, int(budget * target_ratio))

    head = [m for m in messages if m.get("role") == "system"]
    groups = _group_messages([m for m in messages if m.get("role") != "system"])
    remaining = target_tokens - estimate_messages_tokens(head)
    limit = max(1, remaining // 8)
    count = 0
    split = len(groups)
    for group in reversed(groups):
        for i, msg in enumerate(group):
            if msg.get("role") != "tool":
                continue
            text = str(msg.get("content") or "")
            if estimate_tokens(text) > limit:
                size = max(0, (limit - 10) // 2)
                excerpt = text[:size] + "...[工具输出已缩略]..." + (text[-size:] if size else "")
                group[i] = {**msg, "content": excerpt}
        cost = estimate_messages_tokens(group)
        if count >= max(1, keep_last) and cost > remaining:
            break
        split -= 1
        remaining -= cost
        count += len(group)

    if summarize and split and remaining > 20:
        excerpts = [g[0]["content"][:100] for g in groups[:split] if g[0].get("role") == "user"]
        if excerpts:
            text = "[较早请求摘要] " + " / ".join(excerpts[-3:])
            head.append(assistant_message(text[:remaining - 4]))
    return head + [msg for group in groups[split:] for msg in group]
