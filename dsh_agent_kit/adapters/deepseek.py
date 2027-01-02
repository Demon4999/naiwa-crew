"""DeepSeek 端点适配。

与通用 OpenAI 兼容层的差别集中在这里：
- `deepseek-chat` 与 `deepseek-reasoner` 的输出上限不同，要就地夹紧
- 思考模式会返回 `reasoning_content`，不能回灌到下一轮请求
- 不接受 `cache_control`、`thinking`、`parallel_tool_calls` 等私有字段
- 需要显式给 `Authorization: Bearer`，并且不接受 `tool_choice: {"type":"tool"}`
"""

from __future__ import annotations

from typing import Iterable

from ..config import Config
from .openai_compat import build_payload as _generic_payload

MODEL_MAX_TOKENS = {
    "deepseek-chat": 8192,
    "deepseek-reasoner": 65536,
}

UNSUPPORTED_KEYS = {"cache_control", "thinking", "parallel_tool_calls", "reasoning_effort"}


def clamp_max_tokens(model: str, wanted: int) -> int:
    limit = MODEL_MAX_TOKENS.get(model)
    if limit is None:
        return wanted
    return max(1, min(wanted, limit))


def is_reasoner(model: str) -> bool:
    return "reasoner" in model or "think" in model


def build_payload(
    cfg: Config,
    messages: Iterable[dict],
    tools: list[dict] | None = None,
    *,
    stream: bool = False,
    max_tokens: int | None = None,
    temperature: float | None = None,
) -> dict:
    wanted = max_tokens if max_tokens is not None else cfg.max_tokens
    payload = _generic_payload(
        cfg,
        messages,
        tools,
        stream=stream,
        max_tokens=clamp_max_tokens(cfg.model, wanted),
        temperature=temperature,
    )
    for key in UNSUPPORTED_KEYS:
        payload.pop(key, None)
    # 思考型模型的温度由服务端固定，传了也会被忽略，索性不传
    if is_reasoner(cfg.model):
        payload.pop("temperature", None)
    return payload


def headers(api_key: str | None) -> dict[str, str]:
    if not api_key:
        raise RuntimeError("缺少 API Key：设置 DSH_API_KEY 或 DEEPSEEK_API_KEY。")
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
