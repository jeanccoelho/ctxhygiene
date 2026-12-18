"""Cursor agent transcripts (~/.cursor/projects/<project>/agent-transcripts/<id>/<id>.jsonl).

Written by both the IDE agent and the CLI. They contain user messages and tool calls, but
not tool results or token usage, so for Cursor we can only count work, not cost it.
Subagent transcripts (agent-transcripts/<id>/subagents/*.jsonl) are skipped.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_DIR = Path.home() / ".cursor" / "projects"
USER_QUERY = re.compile(r"<user_query>(.*?)</user_query>", re.S)
AUTOMATIC = ("Briefly inform the user about the task result",)

READ = {"Read", "ReadFile", "read_file", "read_file_v2"}
EDIT = {"Write", "StrReplace", "ApplyPatch", "Delete", "EditNotebook", "edit_file", "edit_file_v2"}
SEARCH = {"Grep", "Glob", "rg", "ripgrep_raw_search", "glob_file_search", "SemanticSearch", "codebase_search",
          "list_dir"}
SHELL = {"Shell", "run_terminal_command_v2", "Bash"}


def category(name: str) -> str:
    if name in READ:
        return "read"
    if name in EDIT:
        return "edit"
    if name in SEARCH:
        return "search"
    if name in SHELL:
        return "shell"
    if name.startswith("mcp") or name in ("CallDynamicTool", "GetDynamicTools"):
        return "MCP/dynamic tool"
    return "other"


@dataclass
class Session:
    path: str
    project: str
    turns: int = 0
    tool_calls: dict = field(default_factory=dict)


def parse_session(path: str | Path, project: str = "") -> Session | None:
    s = Session(str(path), project)
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                o = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(o, dict):
                continue
            content = (o.get("message") or {}).get("content") or []
            if isinstance(content, str):
                content = [{"type": "text", "text": content}]
            if o.get("role") == "user":
                raw = "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
                q = " ".join(USER_QUERY.findall(raw)).strip() or raw.strip()
                if q and not q.startswith(AUTOMATIC):
                    s.turns += 1
            elif o.get("role") == "assistant":
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_use":
                        c = category(b.get("name", ""))
                        s.tool_calls[c] = s.tool_calls.get(c, 0) + 1
    return s if s.turns else None


def discover(root: str | Path = DEFAULT_DIR) -> list[tuple[str, Path]]:
    root = Path(root)
    if not root.is_dir():
        return []
    out = []
    for f in sorted(root.glob("*/agent-transcripts/*/*.jsonl")):
        if f.stem == f.parent.name:  # main transcript, not a subagent
            out.append((f.parent.parent.parent.name, f))
    return out


def load(root: str | Path = DEFAULT_DIR) -> list[Session]:
    return [s for s in (parse_session(f, p) for p, f in discover(root)) if s]
