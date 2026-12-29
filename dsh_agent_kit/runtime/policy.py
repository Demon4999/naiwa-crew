"""风险判定与确认。

原则：本地可逆的操作放行；不可逆、影响共享状态、越出工作目录的操作要确认；
明确危险且与任务无关的操作直接拒绝。
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ..tools.handlers import READONLY_TOOLS

DANGEROUS_SHELL = [
    (r"\brm\s+-[a-z]*r[a-z]*f|\brm\s+-[a-z]*f[a-z]*r", "递归强制删除"),
    (r"\bRemove-Item\b.*-Recurse.*-Force", "递归强制删除"),
    (r"\bgit\s+reset\s+--hard", "丢弃未提交改动"),
    (r"\bgit\s+(push|push\s+--force|push\s+-f)\b", "推送远端"),
    (r"\bgit\s+clean\s+-[a-z]*f", "清理未跟踪文件"),
    (r"\bgit\s+checkout\s+--\s|\bgit\s+restore\s+", "覆盖工作区改动"),
    (r"\b(drop|truncate)\s+(table|database)\b", "破坏数据结构"),
    (r"\bformat\s+[a-z]:|\bmkfs\b", "格式化磁盘"),
    (r"\bshutdown\b|\breboot\b", "关机重启"),
    (r":\(\)\s*\{.*\};\s*:", "fork 炸弹"),
    (r"\bcurl\b[^|]*\|\s*(ba)?sh", "下载即执行"),
    (r"\bnpm\s+publish|\btwine\s+upload|\bpip\s+install\s+--break-system", "对外发布或全局改动"),
    (r"\bchmod\s+-R\s+777", "全局放开权限"),
]

HARMLESS_SHELL_PREFIX = re.compile(
    r"^\s*(?:(?:ls|dir|cat|type|head|tail|wc|pwd|whoami|echo)\b|"
    r"git\s+(?:status|log|diff|show|stash\s+list)\b|"
    r"pytest\b|python\s+-m\s+(?:pytest|unittest)\b|"
    r"npm\s+(?:test|run\s+(?:test|lint|build|typecheck))\b|"
    r"pnpm\s+(?:test|run\s+(?:test|lint|build|typecheck))\b|"
    r"yarn\s+(?:test|run\s+(?:test|lint|build|typecheck))\b|"
    r"go\s+(?:test|build|vet)\b|cargo\s+(?:test|build|check)\b|"
    r"dotnet\s+(?:build|test)\b|tsc\b|ruff\b|eslint\b)",
    re.IGNORECASE,
)
# 连接、管道、重定向、命令替换、换行和环境变量展开都可能改变实际执行内容。
SHELL_CONTROL = re.compile(r"[;&|<>`\r\n]|\$\(|\$|%[^%\s]+%")
LOCAL_PATH_TOOLS = {"read_file", "list_dir", "glob_files", "grep_text"}
SHELL_PATH_ARG_TOOLS = {"ls", "dir", "cat", "type", "head", "tail", "wc"}


@dataclass
class Decision:
    level: str  # allow | confirm | deny
    reason: str = ""


def _outside_workdir(path: Path, workdir: Path) -> bool:
    try:
        path.resolve().relative_to(workdir.resolve())
        return False
    except (ValueError, OSError):
        return True


def _path_allowed(raw: str | None, workdir: Path) -> bool:
    if not raw:
        return True
    try:
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = workdir / path
        return not _outside_workdir(path, workdir)
    except (ValueError, OSError):
        return False


def _shell_paths_allowed(command: str, workdir: Path) -> bool:
    """粗查无害命令里的路径参数；发现越界或无法解析就交给用户确认。"""
    try:
        tokens = shlex.split(command, posix=False)
    except ValueError:
        return False
    for index, token in enumerate(tokens):
        if index == 0:
            continue
        candidates = [token]
        if token.startswith("-") and "=" in token:
            # --basetemp=../outside 这类写法也要检查等号后面的值。
            candidates = [token.split("=", 1)[1]]
        elif token.startswith("-"):
            continue
        raw = candidates[0].strip("\"'")
        if raw and not _path_allowed(raw, workdir):
            return False
    return True


def classify(tool: str, args: dict, workdir: Path) -> Decision:
    if tool in LOCAL_PATH_TOOLS:
        raw = args.get("path") if tool in {"read_file", "list_dir"} else args.get("root")
        if _path_allowed(raw, workdir):
            return Decision("allow")
        return Decision("confirm", f"读取工作目录之外：{raw}")

    if tool == "web_fetch":
        # 由 web_fetch 处理器校验公网地址、重定向和响应上限；这里放行公网读取。
        return Decision("allow")

    if tool == "update_todo":
        return Decision("allow")

    if tool in {"write_file", "edit_file"}:
        raw = args.get("path", "")
        if not _path_allowed(raw, workdir):
            return Decision("confirm", f"写入工作目录之外：{raw}")
        return Decision("allow")

    if tool == "delegate":
        return Decision("allow") if args.get("role") in {"explore", "plan"} else Decision("confirm", "派执行型子智能体将改动文件")

    if tool == "run_shell":
        cmd = str(args.get("command", ""))
        cwd = args.get("cwd")
        if cwd and not _path_allowed(str(cwd), workdir):
            return Decision("confirm", f"在工作目录之外执行命令：{cwd}")
        for pattern, label in DANGEROUS_SHELL:
            if re.search(pattern, cmd, re.IGNORECASE):
                return Decision("confirm", f"包含高危动作：{label}")
        if SHELL_CONTROL.search(cmd):
            return Decision("confirm", "命令包含连接、重定向、命令替换或环境变量展开")
        if HARMLESS_SHELL_PREFIX.match(cmd) and "--force" not in cmd:
            if not _shell_paths_allowed(cmd, workdir):
                return Decision("confirm", "命令可能访问工作目录之外的路径")
            return Decision("allow")
        return Decision("confirm", "执行任意命令")

    return Decision("confirm", "未知工具默认确认")


class Approver:
    """默认在终端里问一句；非交互环境或 auto_approve 打开时按策略放行。"""

    def __init__(self, auto_approve: bool = False, callback: Callable[[str, str], bool] | None = None):
        self.auto_approve = auto_approve
        self.callback = callback

    def ask(self, tool: str, detail: str) -> bool:
        if self.auto_approve:
            return True
        if self.callback is not None:
            return bool(self.callback(tool, detail))
        try:
            answer = input(f"\n[需确认] {tool}：{detail}\n继续？[y/N] ").strip().lower()
        except EOFError:
            return False
        return answer in {"y", "yes"}
