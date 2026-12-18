"""Synthetic transcripts and documents. No real conversation data lives in this repository."""
from __future__ import annotations

import json
from pathlib import Path

import pytest


def _usage(read, write=0, out=100):
    return {"input_tokens": 3, "cache_read_input_tokens": read, "cache_creation_input_tokens": write,
            "cache_creation": {"ephemeral_1h_input_tokens": write, "ephemeral_5m_input_tokens": 0},
            "output_tokens": out}


def claude_session(n_calls=30, compact_at=None, big_result=True):
    """A session where the agent reads a config file once, then keeps working on other things."""
    lines = [{"type": "user", "message": {"role": "user", "content": "please fix the payment_webhook_handler"},
              "timestamp": "2026-01-01T00:00:00Z"}]
    ctx = 20_000
    for k in range(n_calls):
        if compact_at is not None and k == compact_at:
            lines.append({"type": "system", "subtype": "compact_boundary",
                          "compactMetadata": {"trigger": "auto", "preTokens": ctx}})
            lines.append({"type": "user", "isCompactSummary": True,
                          "message": {"content": "Summary: working on payment_webhook_handler " + "x" * 4000}})
            ctx = 25_000
        mid = f"msg_{k}"
        if k == 0:
            content = [{"type": "tool_use", "id": "t0", "name": "Read",
                        "input": {"file_path": "/app/config/settings_production.py"}}]
        else:
            content = [{"type": "text", "text": f"step {k}: editing payment_webhook_handler module_{k:04d}"},
                       {"type": "tool_use", "id": f"t{k}", "name": "Bash", "input": {"command": f"pytest -k case_{k:04d}"}}]
        lines.append({"type": "assistant", "timestamp": f"2026-01-01T00:{k % 60:02d}:00Z",
                      "message": {"id": mid, "role": "assistant", "content": content,
                                  "usage": _usage(ctx, write=2000)}})
        result = ("SECRET_SETTING_ALPHA = 1\nDATABASE_POOL_SIZE_VALUE = 20\n" * (300 if big_result else 5)
                  if k == 0 else f"case_{k:04d} passed")
        lines.append({"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": content[-1]["id"], "content": result}]}})
        ctx += 2000 + (len(result) // 2 if k == 0 else 50)
        if k == n_calls // 2:
            lines.append({"type": "user", "message": {"role": "user", "content": "looks good, now run the full suite"}})
    return lines


@pytest.fixture
def claude_dir(tmp_path: Path) -> Path:
    root = tmp_path / "claude" / "-tmp-myapp"
    root.mkdir(parents=True)
    for i, (n, comp) in enumerate([(40, None), (60, 30)]):
        with open(root / f"session{i}.jsonl", "w") as fh:
            for o in claude_session(n, comp):
                fh.write(json.dumps(o) + "\n")
    return tmp_path / "claude"


@pytest.fixture
def cursor_dir(tmp_path: Path) -> Path:
    d = tmp_path / "cursor" / "myapp" / "agent-transcripts" / "abc"
    (d / "subagents").mkdir(parents=True)
    lines = [
        {"role": "user", "message": {"content": [{"type": "text", "text": "<timestamp>x</timestamp>\n<user_query>add a test</user_query>"}]}},
        {"role": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Grep", "input": {"pattern": "def handler"}},
            {"type": "tool_use", "name": "Read", "input": {"path": "/app/a.py"}},
            {"type": "tool_use", "name": "StrReplace", "input": {"path": "/app/a.py"}}]}},
        {"role": "user", "message": {"content": [{"type": "text", "text": "<user_query>Briefly inform the user about the task result</user_query>"}]}},
    ]
    (d / "abc.jsonl").write_text("\n".join(json.dumps(o) for o in lines))
    (d / "subagents" / "sub.jsonl").write_text(json.dumps(lines[0]))
    return tmp_path / "cursor"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    rules = root / ".cursor" / "rules"
    skill = root / ".cursor" / "skills" / "deploy"
    rules.mkdir(parents=True)
    skill.mkdir(parents=True)
    (rules / "ok.mdc").write_text("---\ndescription: Use when touching the payments module and its webhooks\n---\nBody.\n")
    (rules / "nodesc.mdc").write_text("---\nglobs:\n---\nNo description here.\n")
    (rules / "always.mdc").write_text("---\nalwaysApply: true\n---\n" + "rule text " * 900)
    (rules / "copy.mdc").write_text((rules / "ok.mdc").read_text())
    (skill / "SKILL.md").write_text("---\nname: deploy\ndescription: >-\n  Deploy the app safely to staging\n  and production with checks.\n---\nSteps.\n")
    (root / "AGENTS.md").write_text("Keep answers short.\n")
    return root


@pytest.fixture
def home(tmp_path: Path) -> Path:
    h = tmp_path / "home"
    mem = h / ".claude" / "projects" / "-tmp-proj" / "memory"
    mem.mkdir(parents=True)
    (mem / "MEMORY.md").write_text("- [Deploy](deploy.md) — how deploys work\n- [Gone](gone.md) — deleted\n")
    (mem / "deploy.md").write_text("---\nname: deploy\ndescription: Deploy rules agreed with the owner\n---\nCurrent rule.\n")
    log = "\n".join(f"- 2026-01-{d:02d}: changed something" for d in range(1, 15))
    (mem / "history.md").write_text("---\nname: history\ndescription: Everything that happened in production\n---\n" + log)
    return h
