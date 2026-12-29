"""通用 OpenAI 兼容适配层。

负责三件事：把内部消息折算成标准 chat/completions 载荷、把响应还原成内部
assistant 消息、把流式增量拼回完整消息。
"""

from __future__ import annotations

from typing import Any, Iterable

from ..config import Config
from ..runtime.messages import sanitize_outgoing


def build_payload(
    cfg: Config,
    messages: Iterable[dict],
    tools: list[dict] | None = None,
    *,
    stream: bool = False,
    max_tokens: int | None = None,
    temperature: float | None = None,
) -> dict:
    payload: dict[str, Any] = {
        "model": cfg.model,
        "messages": sanitize_outgoing(messages),
        "max_tokens": max_tokens if max_tokens is not None else cfg.max_tokens,
        "temperature": cfg.temperature if temperature is None else temperature,
        "stream": stream,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    if stream and getattr(cfg, "stream_usage", True):
        # OpenAI 兼容端点默认只在非流式响应里带 usage；流式需显式请求。
        payload["stream_options"] = {"include_usage": True}
    return payload


def parse_response(data: dict) -> dict:
    """把一个非流式响应体转成内部 assistant 消息。"""
    choices = data.get("choices") or []
    if not choices:
        raise ValueError(f"响应中没有 choices：{str(data)[:400]}")
    message = choices[0].get("message") or {}
    tool_calls = []
    for call in message.get("tool_calls") or []:
        fn = call.get("function") or {}
        arguments = fn.get("arguments")
        if isinstance(arguments, (dict, list)):
            import json

            arguments = json.dumps(arguments, ensure_ascii=False)
        tool_calls.append(
            {
                "id": call.get("id") or f"call_{len(tool_calls)}",
                "type": "function",
                "function": {"name": fn.get("name", ""), "arguments": arguments or "{}"},
            }
        )
    return {
        "role": "assistant",
        "content": message.get("content") or "",
        "tool_calls": tool_calls,
        "finish_reason": choices[0].get("finish_reason"),
        "reasoning_content": message.get("reasoning_content"),
        "usage": data.get("usage") or {},
    }


class StreamAccumulator:
    """把流式分片拼成一条完整 assistant 消息。"""

    def __init__(self) -> None:
        self.content: list[str] = []
        self.reasoning: list[str] = []
        self.calls: dict[int, dict] = {}
        self.finish_reason: str | None = None
        self.usage: dict = {}

    def feed(self, chunk: dict) -> str:
        """吃进一个分片，返回本片新增的正文（供界面实时打印）。"""
        usage = chunk.get("usage")
        if isinstance(usage, dict) and usage:
            self.usage.update(usage)
        choices = chunk.get("choices") or []
        if not choices:
            return ""
        choice = choices[0]
        delta = choice.get("delta") or {}
        piece = delta.get("content") or ""
        if piece:
            self.content.append(piece)
        if delta.get("reasoning_content"):
            self.reasoning.append(delta["reasoning_content"])
        for call in delta.get("tool_calls") or []:
            index = call.get("index", 0)
            slot = self.calls.setdefault(index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
            if call.get("id"):
                slot["id"] = call["id"]
            fn = call.get("function") or {}
            if fn.get("name"):
                slot["function"]["name"] += fn["name"]
            if fn.get("arguments"):
                slot["function"]["arguments"] += fn["arguments"]
        if choice.get("finish_reason"):
            self.finish_reason = choice["finish_reason"]
        return piece

    def message(self) -> dict:
        tool_calls = [self.calls[i] for i in sorted(self.calls)]
        for i, call in enumerate(tool_calls):
            if not call["id"]:
                call["id"] = f"call_{i}"
        return {
            "role": "assistant",
            "content": "".join(self.content),
            "tool_calls": tool_calls,
            "finish_reason": self.finish_reason,
            "reasoning_content": "".join(self.reasoning) or None,
            "usage": dict(self.usage),
        }
