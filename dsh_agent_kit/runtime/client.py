"""模型调用客户端：负责重试、流式与非流式两条路径。"""

from __future__ import annotations

import json
import time
from typing import Callable

from ..adapters import get_adapter
from ..adapters.openai_compat import StreamAccumulator, parse_response
from ..config import Config

RETRY_STATUS = {408, 409, 429, 500, 502, 503, 504}


class ChatClient:
    def __init__(self, cfg: Config, max_retries: int = 3):
        self.cfg = cfg
        self.max_retries = max_retries
        self.adapter = get_adapter(cfg)

    def _headers(self) -> dict[str, str]:
        adapter = self.adapter
        if hasattr(adapter, "headers"):
            return adapter.headers(self.cfg.api_key)
        return {"Content-Type": "application/json"}

    def complete(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        *,
        stream: bool = False,
        on_text: Callable[[str], None] | None = None,
    ) -> dict:
        try:
            import httpx
        except ImportError as exc:  # pragma: no cover - 依赖缺失时给明确提示
            raise RuntimeError("需要 httpx：pip install httpx") from exc

        payload = self.adapter.build_payload(self.cfg, messages, tools, stream=stream)
        last_error: Exception | None = None

        for attempt in range(1, self.max_retries + 1):
            try:
                if stream:
                    return self._stream_call(payload, on_text)
                return self._plain_call(payload)
            except _Retryable as exc:
                last_error = exc
                time.sleep(min(2 ** attempt * 0.5, 8))
            except _Fatal as exc:
                raise RuntimeError(str(exc)) from exc

        raise RuntimeError(f"调用模型失败，已重试 {self.max_retries} 次：{last_error}")

    # ------------------------------------------------------------------ 内部

    def _request_kwargs(self) -> dict:
        return {"timeout": self.cfg.timeout, "headers": self._headers()}

    def _plain_call(self, payload: dict) -> dict:
        import httpx

        kwargs = self._request_kwargs()
        try:
            with httpx.Client(**kwargs) as client:
                resp = client.post(self.cfg.chat_url, json=payload)
        except httpx.HTTPError as exc:
            raise _Retryable(f"网络错误：{exc}") from exc
        if resp.status_code in RETRY_STATUS:
            raise _Retryable(f"HTTP {resp.status_code}: {resp.text[:300]}")
        if resp.status_code >= 400:
            raise _Fatal(f"HTTP {resp.status_code}: {resp.text[:600]}")
        return parse_response(resp.json())

    def _stream_call(self, payload: dict, on_text: Callable[[str], None] | None) -> dict:
        import httpx

        accumulator = StreamAccumulator()
        kwargs = self._request_kwargs()
        try:
            with httpx.Client(**kwargs) as client:
                with client.stream("POST", self.cfg.chat_url, json=payload) as resp:
                    if resp.status_code in RETRY_STATUS:
                        raise _Retryable(f"HTTP {resp.status_code}")
                    if resp.status_code >= 400:
                        raise _Fatal(f"HTTP {resp.status_code}: {resp.read()[:600]!r}")
                    for line in resp.iter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        chunk_raw = line[5:].strip()
                        if chunk_raw in {"", "[DONE]"}:
                            continue
                        try:
                            chunk = json.loads(chunk_raw)
                        except json.JSONDecodeError:
                            continue
                        piece = accumulator.feed(chunk)
                        if piece and on_text:
                            on_text(piece)
        except httpx.HTTPError as exc:
            raise _Retryable(f"网络错误：{exc}") from exc
        return accumulator.message()


class _Retryable(Exception):
    pass


class _Fatal(Exception):
    pass
