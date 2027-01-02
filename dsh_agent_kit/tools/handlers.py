"""工具执行器：把模型发出的函数调用落到本地动作上。

每个处理器接收 ToolContext 和关键字参数，返回一段纯文本结果。返回文本会作为
tool 消息回到模型，所以它对模型可读性负责，而不是给人看。
"""

from __future__ import annotations

import fnmatch
import html
import json
import ipaddress
import os
import re
import socket
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlsplit

SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    "dist", "build", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".idea",
}

MAX_OUTPUT_CHARS = 30_000
MAX_FETCH_BYTES = 2_000_000
MAX_REDIRECTS = 5
REDIRECT_STATUS = {301, 302, 303, 307, 308}


@dataclass
class ToolContext:
    workdir: Path
    todo: list[dict] = field(default_factory=list)
    read_paths: set[str] = field(default_factory=set)
    delegate: object | None = None  # callable(role, task, max_steps) -> str
    ask_user: object | None = None  # callable(questions) -> dict

    def resolve(self, raw: str | None) -> Path:
        if not raw:
            return self.workdir
        p = Path(raw)
        return p if p.is_absolute() else (self.workdir / p)


def _clip(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    half = MAX_OUTPUT_CHARS // 2
    return f"{text[:half]}\n\n...[中间省略 {len(text) - MAX_OUTPUT_CHARS} 字符]...\n\n{text[-half:]}"


def _iter_files(root: Path, pattern: str | None = None):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            if pattern and not fnmatch.fnmatch(name, pattern):
                continue
            yield Path(dirpath) / name


# --------------------------------------------------------------------------- 只读


def read_file(ctx: ToolContext, path: str, offset: int = 1, limit: int = 2000) -> str:
    p = ctx.resolve(path)
    if p.is_dir():
        return f"错误：{p} 是目录，请用 list_dir。"
    if not p.exists():
        return f"错误：文件不存在：{p}"
    with open(p, "r", encoding="utf-8", errors="replace") as fh:
        lines = fh.readlines()
    ctx.read_paths.add(str(p))
    start = max(1, offset) - 1
    chunk = lines[start:start + limit]
    if not chunk:
        return f"{p} 共 {len(lines)} 行，区间 [{offset}, {offset + limit}) 为空。"
    body = "".join(f"{start + i + 1}\t{ln}" for i, ln in enumerate(chunk))
    tail = len(lines) - (start + len(chunk))
    if tail > 0:
        body += f"\n...其后还有 {tail} 行，可加大 offset 继续读。"
    return body


def list_dir(ctx: ToolContext, path: str | None = None, show_hidden: bool = False) -> str:
    p = ctx.resolve(path)
    if not p.is_dir():
        return f"错误：不是目录：{p}"
    dirs, files = [], []
    for child in sorted(p.iterdir(), key=lambda c: c.name.lower()):
        if not show_hidden and child.name.startswith("."):
            continue
        if child.is_dir():
            dirs.append(f"{child.name}/")
        else:
            try:
                files.append(f"{child.name}  ({child.stat().st_size} B)")
            except OSError:
                files.append(child.name)
    lines = [f"{p}："] + [f"  {d}" for d in dirs] + [f"  {f}" for f in files]
    if len(lines) == 1:
        lines.append("  (空目录)")
    return "\n".join(lines)


def glob_files(ctx: ToolContext, pattern: str, root: str | None = None, limit: int = 200) -> str:
    base = ctx.resolve(root)
    hits = []
    for p in base.rglob("*"):
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        if p.is_file() and fnmatch.fnmatch(p.name, pattern.split("/")[-1]):
            rel = p.relative_to(base).as_posix()
            if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(p.name, pattern):
                hits.append(p)
    hits.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    if not hits:
        return f"没有匹配 {pattern} 的文件（根目录 {base}）。"
    shown = hits[:limit]
    lines = [f"{p.relative_to(base).as_posix()}" for p in shown]
    if len(hits) > limit:
        lines.append(f"...共 {len(hits)} 条命中，只显示前 {limit} 条。")
    return "\n".join(lines)


def grep_text(
    ctx: ToolContext,
    pattern: str,
    root: str | None = None,
    glob: str | None = None,
    case_insensitive: bool = False,
    context_lines: int = 0,
    limit: int = 100,
) -> str:
    base = ctx.resolve(root)
    flags = re.IGNORECASE if case_insensitive else 0
    try:
        rx = re.compile(pattern, flags)
    except re.error as exc:
        return f"正则编译失败：{exc}"
    out: list[str] = []
    total = 0
    for path in _iter_files(base, glob):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lines = text.splitlines()
        for idx, line in enumerate(lines):
            if not rx.search(line):
                continue
            total += 1
            if len(out) >= limit:
                continue
            lo = max(0, idx - context_lines)
            hi = min(len(lines), idx + context_lines + 1)
            rel = path.relative_to(base).as_posix()
            for k in range(lo, hi):
                mark = ":" if k == idx else "-"
                out.append(f"{rel}{mark}{k + 1}{mark} {lines[k]}")
            if context_lines:
                out.append("")
    if not out:
        return f"没有命中 {pattern!r}（根目录 {base}）。"
    head = f"命中 {total} 处" + (f"，只显示前 {limit} 处。" if total > limit else "。")
    return head + "\n" + _clip("\n".join(out))


# --------------------------------------------------------------------------- 写入


def write_file(ctx: ToolContext, path: str, content: str) -> str:
    p = ctx.resolve(path)
    existed = p.exists()
    if existed and str(p) not in ctx.read_paths:
        return f"拒绝覆盖：{p} 已存在且本会话未读过。先用 read_file 读它，或改用 edit_file 做局部修改。"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    action = "覆盖" if existed else "新建"
    return f"已{action} {p}（{len(content)} 字符，{len(content.splitlines())} 行）。"


def edit_file(ctx: ToolContext, path: str, old_string: str, new_string: str, replace_all: bool = False) -> str:
    p = ctx.resolve(path)
    if not p.exists():
        return f"错误：文件不存在：{p}"
    if str(p) not in ctx.read_paths:
        return f"拒绝编辑：本会话还没读过 {p}。先读再改，否则容易改错位置。"
    text = p.read_text(encoding="utf-8")
    count = text.count(old_string)
    if count == 0:
        return (
            "未找到匹配片段。原文必须逐字一致（含缩进、引号、换行）。"
            "建议重新读该文件，复制真实片段。"
        )
    if count > 1 and not replace_all:
        return f"匹配到 {count} 处，无法确定改哪一处。请给出更长上下文使其唯一，或设 replace_all=true。"
    updated = text.replace(old_string, new_string)
    p.write_text(updated, encoding="utf-8")
    return f"已改 {p}，替换 {count if replace_all else 1} 处。"


def run_shell(
    ctx: ToolContext,
    command: str,
    cwd: str | None = None,
    timeout_ms: int = 120_000,
    description: str | None = None,
) -> str:
    work = ctx.resolve(cwd)
    if not work.exists():
        return f"错误：工作目录不存在：{work}"
    try:
        proc = subprocess.run(
            command,
            shell=True,
            cwd=str(work),
            capture_output=True,
            timeout=max(1, timeout_ms) / 1000,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.TimeoutExpired:
        return f"命令超时（{timeout_ms} ms）：{command}"
    except OSError as exc:
        return f"命令启动失败：{exc}"
    parts = [f"退出码 {proc.returncode}"]
    if proc.stdout.strip():
        parts.append("stdout:\n" + proc.stdout.rstrip())
    if proc.stderr.strip():
        parts.append("stderr:\n" + proc.stderr.rstrip())
    if len(parts) == 1:
        parts.append("(无输出)")
    return _clip("\n".join(parts))


def update_todo(ctx: ToolContext, items: list[dict], note: str | None = None) -> str:
    ctx.todo = items
    icon = {"done": "[x]", "in_progress": "[>]", "pending": "[ ]"}
    lines = [f"{icon.get(it.get('status', 'pending'), '[ ]')} {it.get('id')}. {it.get('content')}" for it in items]
    done = sum(1 for it in items if it.get("status") == "done")
    head = f"清单已更新（{done}/{len(items)} 完成）"
    if note:
        head += f" — {note}"
    return head + "\n" + "\n".join(lines)


def delegate(ctx: ToolContext, role: str, task: str, max_steps: int = 15) -> str:
    if ctx.delegate is None:
        return "当前宿主未接入子智能体能力，请在主循环里完成该任务。"
    return ctx.delegate(role, task, max_steps)


def ask_user_question(ctx: ToolContext, questions: list[dict]) -> str:
    if not questions:
        return "错误：至少需要一个问题。"
    if len(questions) > 4:
        return "错误：一次最多提出 4 个问题，请合并或分批。"
    normalized = []
    for item in questions:
        if not isinstance(item, dict) or not item.get("id") or not item.get("question"):
            return "错误：每个问题必须有非空 id 和 question。"
        options = item.get("options") or []
        if len(options) > 4:
            return "错误：每个问题最多 4 个选项。"
        normalized.append({
            "id": str(item["id"]),
            "question": str(item["question"]),
            **({"header": str(item["header"])} if item.get("header") else {}),
            **({"options": options} if options else {}),
            "multi_select": bool(item.get("multi_select", False)),
        })
    if ctx.ask_user is None:
        return json.dumps({"questions": normalized, "note": "当前运行环境没有问答 UI，请把这些问题交给用户。"}, ensure_ascii=False)
    return json.dumps(ctx.ask_user(normalized), ensure_ascii=False)


def web_fetch(ctx: ToolContext, url: str, max_chars: int = 20_000) -> str:
    """抓取公网 http/https 页面；逐跳校验地址，并限制响应体积。"""
    if not isinstance(url, str):
        return "错误：URL 必须是字符串。"
    try:
        max_chars = max(1, min(int(max_chars), 200_000))
    except (TypeError, ValueError):
        return "错误：max_chars 必须是整数。"
    try:
        import httpx
    except ImportError:
        return "缺少 httpx，无法抓取网页：pip install httpx"

    max_bytes = min(MAX_FETCH_BYTES, max(4096, max_chars * 4))
    current = url
    text = ""
    truncated = False
    try:
        with httpx.Client(
            timeout=20,
            follow_redirects=False,
            headers={"User-Agent": "dsh-agent-kit/0.2"},
        ) as client:
            for hop in range(MAX_REDIRECTS + 1):
                blocked = _public_url_error(current)
                if blocked:
                    return blocked
                with client.stream("GET", current) as resp:
                    if resp.status_code in REDIRECT_STATUS:
                        location = resp.headers.get("location")
                        if not location:
                            return f"抓取失败：HTTP {resp.status_code} 重定向缺少 Location。"
                        if hop >= MAX_REDIRECTS:
                            return f"抓取失败：重定向次数超过 {MAX_REDIRECTS} 次。"
                        current = urljoin(current, location)
                        continue
                    if not 200 <= resp.status_code < 300:
                        return f"抓取失败：HTTP {resp.status_code}。"
                    chunks: list[bytes] = []
                    total = 0
                    for chunk in resp.iter_bytes():
                        if not chunk:
                            continue
                        remaining = max_bytes - total
                        if len(chunk) > remaining:
                            chunks.append(chunk[:remaining])
                            truncated = True
                            break
                        chunks.append(chunk)
                        total += len(chunk)
                        if total >= max_bytes:
                            truncated = True
                            break
                    encoding = resp.encoding or "utf-8"
                    text = b"".join(chunks).decode(encoding, errors="replace")
                    break
            else:
                return f"抓取失败：重定向次数超过 {MAX_REDIRECTS} 次。"
    except Exception as exc:  # 网络异常种类繁多，统一报给模型
        return f"抓取失败：{exc}"

    text = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    text = text[:max_chars]
    if truncated:
        text += "\n...[网页内容过大，已截断]..."
    return _clip(text)


def _public_url_error(url: str) -> str | None:
    """拒绝非 http(s)、带凭据的地址，以及解析到非公网 IP 的主机。"""
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        return f"错误：URL 不合法：{exc}"
    if parts.scheme.lower() not in {"http", "https"}:
        return "错误：只支持 http/https 地址。"
    if parts.username or parts.password:
        return "错误：不允许在 URL 中携带用户名或密码。"
    host = parts.hostname
    if not host:
        return "错误：URL 缺少主机名。"
    try:
        port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    except ValueError:
        return "错误：URL 端口不合法。"
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        return f"错误：无法解析主机 {host}：{exc}"
    if not infos:
        return f"错误：无法解析主机 {host}。"
    for info in infos:
        address = info[4][0]
        try:
            ip = ipaddress.ip_address(address.split("%", 1)[0])
        except ValueError:
            return f"错误：主机 {host} 返回了无法识别的地址。"
        if not ip.is_global:
            return f"错误：拒绝访问非公网地址（{host} -> {address}）。"
    return None


HANDLERS = {
    "read_file": read_file,
    "list_dir": list_dir,
    "glob_files": glob_files,
    "grep_text": grep_text,
    "write_file": write_file,
    "edit_file": edit_file,
    "run_shell": run_shell,
    "update_todo": update_todo,
    "delegate": delegate,
    "ask_user_question": ask_user_question,
    "web_fetch": web_fetch,
}

READONLY_TOOLS = {"read_file", "list_dir", "glob_files", "grep_text", "web_fetch", "ask_user_question"}
