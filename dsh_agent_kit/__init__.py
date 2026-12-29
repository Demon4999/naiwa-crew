"""dsh-agent-kit：OpenAI/DeepSeek 兼容的编码智能体核心包。"""

from .config import Config
from .runtime.loop import Agent

__version__ = "0.2.1"
__all__ = ["Agent", "Config", "__version__"]
