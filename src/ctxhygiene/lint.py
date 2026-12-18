"""Lint the documents agents load: memories, rules, skills and always-on instruction files.

What gets loaded matters twice: always-on files (CLAUDE.md, AGENTS.md, alwaysApply rules, the
memory index, every skill description) are paid on every session, and on-demand documents
are paid every time the agent opens them, then re-sent on every later call until compaction.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import frontmatter

CHARS_PER_TOKEN = 3.5      # rough; the audit calibrates this on your own usage
DATE = re.compile(r"\b20\d\d-\d\d-\d\d\b|\b\d{1,2}/\d{1,2}/20\d\d\b")
INDEX_LINK = re.compile(r"\]\(([^)]+\.md)\)")


@dataclass
class Doc:
    path: Path
    kind: str              # memory | memory-index | rule | skill | instructions
    meta: dict
    body: str
    has_frontmatter: bool
    text: str

    @property
    def tokens(self) -> int:
        return int(len(self.text) / CHARS_PER_TOKEN)

    @property
    def always_loaded(self) -> bool:
        return (self.kind in ("instructions", "memory-index")
                or (self.kind == "rule" and self.meta.get("alwaysApply", "").lower() == "true"))


@dataclass
class Finding:
    code: str
    severity: str          # error | warning | info
    path: Path
    message: str


@dataclass
class Config:
    warn_tokens: int = 2000
    error_tokens: int = 6000
    always_warn_tokens: int = 1000
    min_description: int = 20
    max_description: int = 400
    log_dates: int = 8


@dataclass
class Result:
    docs: list = field(default_factory=list)
    findings: list = field(default_factory=list)

    @property
    def always_loaded_tokens(self) -> int:
        n = sum(d.tokens for d in self.docs if d.always_loaded)
        n += sum(int(len(d.meta.get("description", "")) / CHARS_PER_TOKEN)
                 for d in self.docs if d.kind == "skill")
        return n


def load_doc(path: Path, kind: str) -> Doc:
    text = path.read_text(encoding="utf-8", errors="replace")
    meta, body, has = frontmatter.parse(text)
    return Doc(path, kind, meta, body, has, text)


def discover(roots: list[Path], home: Path | None = Path.home(), include_home: bool = True) -> list[Doc]:
    found: dict[Path, str] = {}

    def add(p: Path, kind: str):
        if p.is_file():
            found.setdefault(p.resolve(), kind)

    if include_home and home:
        for p in (home / ".claude" / "projects").glob("*/memory/*.md"):
            add(p, "memory-index" if p.name == "MEMORY.md" else "memory")
        for p in (home / ".claude" / "skills").glob("*/SKILL.md"):
            add(p, "skill")
        add(home / ".claude" / "CLAUDE.md", "instructions")
    for root in roots:
        for p in root.glob(".cursor/rules/**/*.md*"):
            add(p, "rule")
        for pattern in (".cursor/skills/*/SKILL.md", ".claude/skills/*/SKILL.md"):
            for p in root.glob(pattern):
                add(p, "skill")
        for name in ("CLAUDE.md", "AGENTS.md", ".cursorrules", ".claude/CLAUDE.md"):
            add(root / name, "instructions")
    return [load_doc(p, k) for p, k in sorted(found.items())]


def check(docs: list[Doc], cfg: Config = Config()) -> Result:
    res = Result(docs=docs)
    f = res.findings.append
    by_hash: dict[str, list[Doc]] = {}
    for d in docs:
        by_hash.setdefault(hashlib.sha256(d.text.encode()).hexdigest(), []).append(d)
        desc = d.meta.get("description", "").strip()
        if d.kind in ("memory", "rule", "skill") and not d.has_frontmatter:
            f(Finding("CH001", "error" if d.kind == "skill" else "warning", d.path,
                      "no frontmatter: the agent only sees the file name when deciding whether to open it"))
        elif d.kind in ("memory", "skill") or (d.kind == "rule" and d.meta.get("alwaysApply", "").lower() != "true"
                                                and not d.meta.get("globs")):
            if not desc:
                f(Finding("CH002", "error" if d.kind == "skill" else "warning", d.path,
                          "empty description: this is what the agent reads to decide whether the document is relevant"))
            elif len(desc) < cfg.min_description:
                f(Finding("CH003", "info", d.path, f"very short description ({len(desc)} chars): say when to use it"))
            elif len(desc) > cfg.max_description and d.kind == "skill":
                f(Finding("CH004", "warning", d.path,
                          f"long skill description ({len(desc)} chars): descriptions are loaded in every session"))
        if d.kind == "skill" and d.has_frontmatter and not d.meta.get("name"):
            f(Finding("CH005", "warning", d.path, "skill without a name in frontmatter"))
        limit_w = cfg.always_warn_tokens if d.always_loaded else cfg.warn_tokens
        if d.tokens > cfg.error_tokens:
            f(Finding("CH010", "error", d.path, f"~{d.tokens:,} tokens: split it; it is re-sent on every call once loaded"))
        elif d.tokens > limit_w:
            what = "loaded in every session" if d.always_loaded else "re-sent on every call once opened"
            f(Finding("CH011", "warning", d.path, f"~{d.tokens:,} tokens, {what}"))
        if d.kind == "memory" and len(DATE.findall(d.body)) >= cfg.log_dates:
            f(Finding("CH020", "warning", d.path,
                      f"{len(DATE.findall(d.body))} dated entries: looks like a log; keep the current state, archive the history"))
    for group in by_hash.values():
        if len(group) > 1:
            f(Finding("CH030", "info", group[0].path,
                      f"identical content in {len(group)} files (e.g. {group[1].path}); edits will drift"))
    for idx in (d for d in docs if d.kind == "memory-index"):
        folder = idx.path.parent
        linked = {folder / m for m in INDEX_LINK.findall(idx.text)}
        for p in sorted(linked):
            if not p.exists():
                f(Finding("CH040", "error", idx.path, f"index points to a missing file: {p.name}"))
        for p in sorted(folder.glob("*.md")):
            if p.name != "MEMORY.md" and p not in linked:
                f(Finding("CH041", "warning", p, "memory not listed in MEMORY.md: the agent will not know it exists"))
    order = {"error": 0, "warning": 1, "info": 2}
    res.findings.sort(key=lambda x: (order[x.severity], x.code, str(x.path)))
    return res
