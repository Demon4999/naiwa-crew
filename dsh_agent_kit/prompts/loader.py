"""提示词装配：填充占位符、拼接技能索引、加载子角色。"""

from __future__ import annotations

import datetime as _dt
import platform
from pathlib import Path

PROMPT_DIR = Path(__file__).resolve().parent
PACKAGE_ROOT = PROMPT_DIR.parent
REPO_ROOT = PACKAGE_ROOT.parent


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def skills_index(skills_dir: Path | None = None) -> str:
    """扫描技能目录，生成「名称 — 一句话用途 — 路径」的索引。"""
    directory = skills_dir or REPO_ROOT / "skills"
    if not directory.is_dir():
        return "（当前未挂载技能目录）"
    lines = []
    for path in sorted(directory.glob("*.md")):
        if path.name.lower() in {"readme.md", "index.md"}:
            continue
        summary = ""
        for line in _read(path).splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                summary = stripped
                break
        lines.append(f"- `{path.name}` — {summary or '无摘要'}")
    return "\n".join(lines) if lines else "（技能目录为空）"


def build_system_prompt(
    workdir: Path,
    tool_names: list[str],
    skills_dir: Path | None = None,
    *,
    today: str | None = None,
) -> str:
    text = _read(PROMPT_DIR / "system.md")
    repl = {
        "{{TOOL_NAMES}}": "、".join(tool_names),
        "{{WORKDIR}}": str(workdir),
        "{{OS}}": f"{platform.system()} {platform.release()}",
        "{{DATE}}": today or _dt.date.today().isoformat(),
        "{{SKILLS_INDEX}}": skills_index(skills_dir),
    }
    for key, value in repl.items():
        text = text.replace(key, value)
    return text


SUBAGENT_ROLES = ("explore", "plan", "worker")


def load_subagent(role: str, tool_names: list[str]) -> str:
    if role not in SUBAGENT_ROLES:
        raise ValueError(f"未知子角色 {role}，可选 {SUBAGENT_ROLES}")
    text = _read(PROMPT_DIR / "subagents" / f"{role}.md")
    return text.replace("{{TOOL_NAMES}}", "、".join(tool_names))
