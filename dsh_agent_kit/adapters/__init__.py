"""端点适配层。

`get_adapter()` 按 base_url / model 选一个适配器，主循环只跟统一接口打交道。
"""

from __future__ import annotations

from types import ModuleType

from ..config import Config
from . import deepseek, openai_compat


def get_adapter(cfg: Config) -> ModuleType:
    if "deepseek" in cfg.base_url or cfg.model.startswith("deepseek"):
        return deepseek
    return openai_compat
