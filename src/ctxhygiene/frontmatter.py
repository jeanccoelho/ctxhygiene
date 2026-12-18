"""Small, dependency-free parser for the YAML frontmatter used by memories, rules and skills.

Supports what these files use in practice: `key: value`, quoted values, block scalars
(`>`, `>-`, `|`, `|-`) with indented continuation lines, and one level of nesting
(`metadata:` followed by indented `type: ...` becomes `metadata.type`).
"""
from __future__ import annotations

import re

KEY = re.compile(r"^([A-Za-z_][\w-]*):\s*(.*)$")
BLOCK = {">", ">-", ">+", "|", "|-", "|+"}


def _unquote(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return v


def parse(text: str) -> tuple[dict[str, str], str, bool]:
    """Return (metadata, body, has_frontmatter)."""
    if not text.startswith("---"):
        return {}, text.strip(), False
    end = re.search(r"^---\s*$", text[3:], re.M)
    if not end:
        return {}, text.strip(), False
    head = text[3:3 + end.start()]
    body = text[3 + end.end():].strip()
    meta: dict[str, str] = {}
    key: str | None = None
    parent: str | None = None
    block: str | None = None
    for raw in head.splitlines():
        if not raw.strip():
            if block is not None and key:
                meta[key] += "\n" if block.startswith("|") else ""
            continue
        indent = len(raw) - len(raw.lstrip())
        line = raw.strip()
        if block is not None and indent > 0 and key:
            sep = "\n" if block.startswith("|") else " "
            meta[key] = (meta[key] + sep + line).strip() if meta[key] else line
            continue
        block = None
        m = KEY.match(line)
        if not m:
            continue
        name, value = m.group(1), m.group(2).strip()
        if indent == 0:
            parent = name if value == "" else None
            key = name
        elif parent:
            key = f"{parent}.{name}"
        else:
            key = name
        if value in BLOCK:
            block = value
            meta[key] = ""
        else:
            meta[key] = _unquote(value)
    return meta, body, True
