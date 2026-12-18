from __future__ import annotations

import json

from ctxhygiene import audit, cli, frontmatter, lint
from ctxhygiene.sources import claude, cursor


def test_frontmatter_block_scalar_and_nesting():
    meta, body, has = frontmatter.parse(
        "---\nname: x\ndescription: >-\n  first line\n  second line\nmetadata:\n  type: feedback\n---\nBody")
    assert has and body == "Body"
    assert meta["description"] == "first line second line"
    assert meta["metadata.type"] == "feedback"


def test_frontmatter_missing():
    assert frontmatter.parse("# Title\ntext")[2] is False


def test_claude_parse_and_compaction(claude_dir):
    sessions = claude.load(claude_dir)
    assert len(sessions) == 2
    compacted = [s for s in sessions if len(s.segments) > 1][0]
    assert compacted.compactions[0]["trigger"] == "auto"
    assert any(it.kind == "compaction summary" for it in compacted.items)
    assert len(sessions[0].human_turns) == 2
    read = next(it for it in sessions[0].items if it.kind == "file read")
    assert read.uses == [read.born]  # the config was read once and never referenced again


def test_audit_numbers(claude_dir):
    r = audit.claude_audit(claude.load(claude_dir))
    assert abs(sum(r["cost_breakdown"].values()) - 1) < 1e-9
    assert r["context"]["median"] > 20_000
    dw = r["dead_weight"]
    assert dw["file read"]["dead_after_last_use"] > 0.5
    sims = r["window_simulation"]["windows"]
    assert sims[300_000]["extra_compactions"] == 0 and abs(sims[300_000]["savings"]) < 1e-9  # never reached
    assert sims[100_000]["extra_compactions"] > 0   # small sessions: compacting early can cost more


def test_cursor_counts(cursor_dir):
    s = cursor.load(cursor_dir)
    assert len(s) == 1 and s[0].turns == 1  # automatic follow-up and subagent ignored
    r = audit.cursor_audit(s)
    assert r["tool_calls"] == 3 and set(r["tool_call_mix"]) == {"search", "read", "edit"}


def test_share_payload_has_no_names_or_paths(claude_dir):
    report = {"version": "x", "claude": audit.claude_audit(claude.load(claude_dir)), "cursor": {}}
    text = json.dumps(audit.share_payload(report), default=str)
    assert "myapp" not in text and "session0" not in text and "/" not in text.replace("\\/", "")


def test_lint_findings(project, home):
    res = lint.check(lint.discover([project], home=home))
    codes = {(f.code, f.path.name) for f in res.findings}
    assert ("CH002", "nodesc.mdc") in codes            # rule without description
    assert ("CH011", "always.mdc") in codes            # big always-on rule
    assert ("CH040", "MEMORY.md") in codes             # index points to deleted file
    assert ("CH041", "history.md") in codes            # memory missing from index
    assert ("CH020", "history.md") in codes            # log-like memory
    assert any(f.code == "CH030" for f in res.findings)  # duplicated rule
    assert not any(f.path.name == "SKILL.md" and f.code == "CH002" for f in res.findings)  # >- description is fine
    assert res.always_loaded_tokens > 1000


def test_cli_audit(claude_dir, cursor_dir, capsys):
    assert cli.main(["audit", "--claude-dir", str(claude_dir), "--cursor-dir", str(cursor_dir)]) == 0
    out = capsys.readouterr().out
    assert "Where it goes" in out and "Cursor:" in out and "Dead weight" in out


def test_cli_audit_share(claude_dir, cursor_dir, capsys):
    cli.main(["audit", "--share", "--claude-dir", str(claude_dir), "--cursor-dir", str(cursor_dir)])
    out = capsys.readouterr().out
    assert out.startswith("# Review everything below")
    json.loads(out.split("\n", 1)[1])


def test_cli_lint_exit_codes(project, capsys):
    assert cli.main(["lint", "--no-home", str(project)]) == 0       # warnings only
    (project / ".cursor" / "skills" / "broken").mkdir()
    (project / ".cursor" / "skills" / "broken" / "SKILL.md").write_text("no frontmatter")
    assert cli.main(["lint", "--no-home", str(project)]) == 1       # skill without frontmatter is an error
    assert "CH001" in capsys.readouterr().out


def test_cli_empty(tmp_path, capsys):
    cli.main(["audit", "--claude-dir", str(tmp_path / "x"), "--cursor-dir", str(tmp_path / "y")])
    assert "No Claude Code or Cursor transcripts" in capsys.readouterr().out
