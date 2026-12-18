"""Claude Code transcripts (~/.claude/projects/<project>/<session>.jsonl).

The format is not documented and may change. We read only what we need and skip
anything we do not recognise. Subagent ("sidechain") lines are ignored.

For each session we rebuild, API call by API call:
  - usage: cache reads, cache writes, uncached input and output tokens
  - context items: user messages, agent output, tool results, screenshots, system
    attachments, compaction summaries, each with its size and distinctive terms
  - compaction boundaries and human turns
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_DIR = Path.home() / ".claude" / "projects"
TERM = re.compile(r"[A-Za-z_][\w./:-]{5,}|\d{4,}")
REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)


def terms(s: str) -> set[str]:
    return {t.lower().strip("./:-") for t in TERM.findall(s)}


@dataclass
class Call:
    t: str
    cache_read: int
    cache_write_5m: int
    cache_write_1h: int
    cache_write_other: int
    input: int
    output: int
    out_terms: set = field(default_factory=set)

    @property
    def context(self) -> int:
        return (self.cache_read + self.cache_write_5m + self.cache_write_1h + self.cache_write_other
                + self.input)


@dataclass
class Item:
    kind: str
    chars: int
    images: int
    terms: set
    born: int            # index of the first call that sees this item
    uses: list = field(default_factory=list)
    seg_end: int = 0     # first call index where the item is no longer in context


@dataclass
class Session:
    path: str
    project: str
    calls: list
    items: list
    segments: list       # call indices where a context segment starts (0 and each compaction)
    compactions: list    # dicts: call index, trigger, pre_tokens
    human_turns: list    # call index at which each human message was sent


def kind_for_tool(name: str, images: int) -> str:
    n = name.lower()
    if images or "browser" in n or "chrome" in n or "playwright" in n or "puppeteer" in n:
        return "browser/screenshot"
    if name == "Read":
        return "file read"
    if name == "Bash":
        return "shell output"
    if name in ("Grep", "Glob", "LS"):
        return "search output"
    if name in ("Agent", "Task", "Workflow"):
        return "subagent result"
    if name.startswith("mcp__"):
        return "MCP tool output"
    return "other tool output"


def _text(content) -> tuple[str, int]:
    if isinstance(content, str):
        return content, 0
    parts, images = [], 0
    for b in content or []:
        if not isinstance(b, dict):
            continue
        t = b.get("type")
        if t == "image":
            images += 1
        elif t == "text":
            parts.append(b.get("text", ""))
        elif t == "tool_result":
            s, i = _text(b.get("content"))
            parts.append(s)
            images += i
        else:
            parts.append(json.dumps(b.get("input") or b.get("content") or "", ensure_ascii=False)[:20000])
    return "\n".join(parts), images


def _is_human(o: dict) -> bool:
    if o.get("type") != "user" or o.get("isMeta") or o.get("isCompactSummary"):
        return False
    c = o.get("message", {}).get("content")
    if isinstance(c, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c):
            return False
        c = " ".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text")
    return bool(isinstance(c, str) and REMINDER.sub("", c).strip()
                and not c.lstrip().startswith(("<local-command", "<command-name")))


def parse_session(path: str | Path, project: str = "") -> Session | None:
    calls: list[Call] = []
    items: list[Item] = []
    segments = [0]
    compactions: list[dict] = []
    human_turns: list[int] = []
    seen: dict[str, int] = {}
    tool_names: dict[str, str] = {}
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                o = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(o, dict) or o.get("isSidechain"):
                continue
            t = o.get("type")
            if t == "system" and o.get("subtype") == "compact_boundary":
                meta = o.get("compactMetadata") or {}
                compactions.append({"call": len(calls), "trigger": meta.get("trigger", "?"),
                                    "pre_tokens": meta.get("preTokens")})
                if segments[-1] != len(calls):
                    segments.append(len(calls))
                continue
            if o.get("isCompactSummary"):
                s, _ = _text(o.get("message", {}).get("content"))
                if segments[-1] != len(calls):
                    segments.append(len(calls))
                items.append(Item("compaction summary", len(s), 0, terms(s), len(calls)))
                continue
            if t == "assistant":
                m = o.get("message") or {}
                mid = m.get("id")
                u = m.get("usage")
                if mid and mid not in seen and u:
                    cc = u.get("cache_creation") or {}
                    w5 = int(cc.get("ephemeral_5m_input_tokens", 0) or 0)
                    w1 = int(cc.get("ephemeral_1h_input_tokens", 0) or 0)
                    total_w = int(u.get("cache_creation_input_tokens", 0) or 0)
                    seen[mid] = len(calls)
                    calls.append(Call(o.get("timestamp", ""), int(u.get("cache_read_input_tokens", 0) or 0),
                                      w5, w1, max(0, total_w - w5 - w1), int(u.get("input_tokens", 0) or 0),
                                      int(u.get("output_tokens", 0) or 0)))
                k = seen.get(mid)
                if k is None:
                    continue
                for b in m.get("content") or []:
                    if not isinstance(b, dict):
                        continue
                    bt = b.get("type")
                    if bt == "tool_use":
                        tool_names[b.get("id", "")] = b.get("name", "?")
                        s = json.dumps(b.get("input"), ensure_ascii=False)
                    else:
                        s = b.get("text") or b.get("thinking") or ""
                    calls[k].out_terms |= terms(s)
                    if bt != "thinking":  # earlier thinking is not sent back to the model
                        items.append(Item("agent output", len(s), 0, terms(s), k + 1))
                continue
            if t == "user":
                c = o.get("message", {}).get("content")
                if isinstance(c, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c):
                    for b in c:
                        if isinstance(b, dict) and b.get("type") == "tool_result":
                            s, imgs = _text(b.get("content"))
                            kind = kind_for_tool(tool_names.get(b.get("tool_use_id", ""), "?"), imgs)
                            items.append(Item(kind, len(s), imgs, terms(s), len(calls)))
                else:
                    if _is_human(o):
                        human_turns.append(len(calls))
                    s, imgs = _text(c)
                    items.append(Item("user message", len(s), imgs, terms(s), len(calls)))
                continue
            if t == "attachment":
                a = o.get("attachment") or {}
                if a.get("type") in ("deferred_tools_record", "prompt_snapshot"):
                    continue
                s = json.dumps(a.get("content") or a.get("text") or "", ensure_ascii=False)
                if len(s) > 50:
                    items.append(Item("system attachment", len(s), 0, set(), len(calls)))
                continue
    if len(calls) < 2:
        return None
    bounds = segments + [len(calls)]
    for it in items:
        it.seg_end = next((b for b in bounds if b > it.born), len(calls))
    _mark_uses(items, calls)
    return Session(str(path), project, calls, items, segments, compactions, human_turns)


def _mark_uses(items: list[Item], calls: list[Call]) -> None:
    """An item is 'used' by a later call whose output repeats >= 2 of its distinctive terms.

    Distinctive = appears in at most max(3, 2%) of the session's items. The first call
    after an item appears always counts as a use (the model read it).
    """
    df: dict[str, int] = {}
    for it in items:
        for t in it.terms:
            df[t] = df.get(t, 0) + 1
    limit = max(3, int(0.02 * len(items)))
    index: dict[str, list[int]] = {}
    dist: list[set] = []
    for i, it in enumerate(items):
        d = {t for t in it.terms if df[t] <= limit}
        dist.append(d)
        it.uses = [it.born] if it.born < it.seg_end else []
        for t in d:
            index.setdefault(t, []).append(i)
    for k, c in enumerate(calls):
        hits: dict[int, int] = {}
        for t in c.out_terms:
            for i in index.get(t, ()):
                hits[i] = hits.get(i, 0) + 1
        for i, h in hits.items():
            it = items[i]
            if it.born < k < it.seg_end and (h >= 2 or len(dist[i]) <= 2):
                it.uses.append(k)
    for it in items:
        it.uses.sort()


def discover(root: str | Path = DEFAULT_DIR) -> list[tuple[str, Path]]:
    """(project label, session file) for every top-level session transcript."""
    root = Path(root)
    if not root.is_dir():
        return []
    out = []
    for proj in sorted(p for p in root.iterdir() if p.is_dir()):
        for f in sorted(proj.glob("*.jsonl")):
            out.append((project_label(proj.name), f))
    return out


def project_label(dirname: str) -> str:
    """'-home-me-code-my-app--claude-worktrees-x' -> 'my-app' (best effort, display only).

    The directory name is the project path with '/' replaced by '-', so dashes are ambiguous.
    We rebuild the path greedily against the filesystem; if it no longer exists, we return
    the name without the home-directory prefix.
    """
    base = dirname.split("--claude-worktrees-")[0].strip("-")
    parts = base.split("-")
    path, i = Path("/"), 0
    while i < len(parts):
        for j in range(len(parts), i, -1):  # longest component that exists
            cand = path / "-".join(parts[i:j])
            if cand.exists():
                path, i = cand, j
                break
        else:
            break
    if i == len(parts) and path != Path("/"):
        return path.name
    home = str(Path.home()).strip("/").replace("/", "-")
    return base[len(home):].strip("-") if base.startswith(home) else base or dirname


def load(root: str | Path = DEFAULT_DIR, exclude: tuple[str, ...] = ()) -> list[Session]:
    out = []
    for project, f in discover(root):
        if any(x in str(f) for x in exclude):
            continue
        s = parse_session(f, project)
        if s:
            out.append(s)
    return out
