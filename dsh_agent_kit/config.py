"""运行时配置。所有可调项都能用环境变量覆盖，方便直接丢进容器或 CI。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_bool(name: str, default: bool = False) -> bool:
    raw = _env(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Config:
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-chat"
    api_key: str | None = None
    max_tokens: int = 8192
    temperature: float = 0.3
    max_steps: int = 40
    budget_tokens: int = 0  # 单次会话的 token 上限，0 表示不限
    timeout: float = 180.0
    workdir: Path = field(default_factory=Path.cwd)
    auto_approve: bool = False
    stream: bool = False
    stream_usage: bool = True  # 流式请求是否带 stream_options.include_usage
    subagent_max_steps: int = 15
    continuous_mode: bool = field(default_factory=lambda: _env_bool('DSH_CONTINUOUS', True))
    project_memory: str = field(default_factory=lambda: (_env('DSH_PROJECT_MEMORY') or '')[:2000])
    context_threshold: float = field(default_factory=lambda: _env_float('DSH_CONTEXT_THRESHOLD', 0.8))
    context_target: float = field(default_factory=lambda: _env_float('DSH_CONTEXT_TARGET', 0.6))
    context_summary: bool = field(default_factory=lambda: _env_bool('DSH_CONTEXT_SUMMARY', True))

    @classmethod
    def from_env(cls, **overrides) -> "Config":
        cfg = cls(
            base_url=_env("DSH_BASE_URL", "https://api.deepseek.com"),
            model=_env("DSH_MODEL", "deepseek-chat"),
            api_key=_env("DSH_API_KEY") or _env("DEEPSEEK_API_KEY") or _env("OPENAI_API_KEY"),
            max_tokens=_env_int("DSH_MAX_TOKENS", 8192),
            temperature=_env_float("DSH_TEMPERATURE", 0.3),
            max_steps=_env_int("DSH_MAX_STEPS", 40),
            budget_tokens=_env_int("DSH_BUDGET_TOKENS", 0),
            timeout=_env_float("DSH_TIMEOUT", 180.0),
            auto_approve=_env_bool("DSH_AUTO_APPROVE", False),
            stream=_env_bool("DSH_STREAM", False),
            stream_usage=_env_bool("DSH_STREAM_USAGE", True),
            subagent_max_steps=_env_int("DSH_SUBAGENT_MAX_STEPS", 15),
            continuous_mode=_env_bool("DSH_CONTINUOUS", True),
        )
        if _env("DSH_WORKDIR"):
            cfg.workdir = Path(_env("DSH_WORKDIR"))
        for key, value in overrides.items():
            if value is not None and hasattr(cfg, key):
                setattr(cfg, key, value)
        cfg.workdir = Path(cfg.workdir).resolve()
        return cfg

    @property
    def chat_url(self) -> str:
        base = self.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        if base.endswith("/v1") or base.endswith("/beta"):
            return base + "/chat/completions"
        return base + "/v1/chat/completions"
