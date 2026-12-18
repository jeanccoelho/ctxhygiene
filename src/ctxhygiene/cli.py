"""ctxhygiene command line.

  ctxhygiene audit            where your tokens go (Claude Code, Cursor)
  ctxhygiene audit --share    the same, aggregate numbers only, for you to review and share by hand
  ctxhygiene lint [PATH ...]  check memories, rules, skills and instruction files
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__, audit, lint
from .sources import claude, cursor


def _k(n: float) -> str:
    return f"{n / 1000:,.0f}k" if n >= 10_000 else f"{n:,.0f}"


def _pct(x: float) -> str:
    return f"{100 * x:.0f}%"


def render_audit(r: dict, out=None) -> None:
    p = lambda s="": print(s, file=out or sys.stdout)
    c, u = r.get("claude"), r.get("cursor")
    if not c and not u:
        p("No Claude Code or Cursor transcripts found. Use --claude-dir / --cursor-dir.")
        return
    if c:
        p(f"Claude Code: {c['sessions']} sessions, {c['human_messages']:,} messages from you, {c['calls']:,} API calls")
        p(f"Total cost: {_k(c['total_cost'])} input-token equivalents\n")
        p("Where it goes")
        for k, v in c["cost_breakdown"].items():
            p(f"  {_pct(v):>4}  {k}")
        cx = c["context"]
        p(f"\nContext sent per call: median {_k(cx['median'])}, p90 {_k(cx['p90'])}, max {_k(cx['max'])}; "
          f"{_pct(cx['share_calls_over_200k'])} of calls above 200k, {_pct(cx['share_calls_over_400k'])} above 400k")
        pm = c["per_message"]
        p(f"Cost per message you send (unit of work): median {_k(pm['median'])}, p90 {_k(pm['p90'])}")
        p(f"Top 5 sessions: {_pct(c['top5_share'])} of all cost")
        for s in c["top_sessions"]:
            p(f"  {_pct(s['share']):>4}  {s['project']}  {Path(s['path']).name}")
        dw = c["dead_weight"]
        cal = c["calibration"]
        p(f"\nDead weight: context re-sent after its last use (+{audit.GRACE} calls of grace)")
        p(f"  calibrated on your usage: {cal['tokens_per_char']:.2f} tokens/char, "
          f"{cal['tokens_per_image']:,.0f} tokens/image, R² {cal['fit_r2']:.2f}")
        for k, v in dw.items():
            if k != "_total":
                p(f"  {_pct(v['share_of_context']):>4} of context  {_pct(v['dead_after_last_use']):>4} dead  {k}")
        p(f"  total: {_pct(dw['_total']['dead_after_last_use'])} of re-sent context is no longer used")
        p("  Trimming mid-session usually costs more than it saves (it invalidates the prompt cache).")
        p("  The cheap moment to drop it is compaction.")
        ws = c["window_simulation"]
        p(f"\nCompacting earlier (simulated ceiling; you had {c['compactions']} compactions)")
        p(f"  post-compaction context in your data: {_k(ws['post_compaction_context'])}; "
          f"summary ≈ {_k(ws['summary_tokens'])} tokens")
        for win, v in ws["windows"].items():
            p(f"  window {_k(win):>5}: {_pct(v['savings']):>4} cheaper, {v['extra_compactions']:,} compactions "
              f"in the replay")
        p("  Optimistic: it ignores re-reads caused by details lost in summaries. Try one setting for a week")
        p("  and run the audit again to measure it (CLAUDE_CODE_AUTO_COMPACT_WINDOW, /autocompact).")
    if u:
        p(f"\nCursor: {u['sessions']} sessions, {u['human_messages']:,} messages, "
          f"{u['tool_calls_per_message']:.1f} tool calls per message")
        p("  (Cursor transcripts have no token usage; this is a count of work, not cost)")
        for k, v in u["tool_call_mix"].items():
            p(f"  {_pct(v):>4}  {k}")


def render_lint(res: lint.Result, out=None) -> None:
    p = lambda s="": print(s, file=out or sys.stdout)
    kinds: dict[str, int] = {}
    for d in res.docs:
        kinds[d.kind] = kinds.get(d.kind, 0) + 1
    p("Checked: " + ", ".join(f"{v} {k}" for k, v in sorted(kinds.items())) if kinds else "Nothing to check.")
    p(f"Loaded in every session (instructions, always-on rules, memory index, skill descriptions): "
      f"~{res.always_loaded_tokens:,} tokens\n")
    if not res.findings:
        p("No findings.")
        return
    for f in res.findings:
        p(f"{f.severity:<7} {f.code}  {f.path}\n        {f.message}")
    n = {s: sum(f.severity == s for f in res.findings) for s in ("error", "warning", "info")}
    p(f"\n{n['error']} errors, {n['warning']} warnings, {n['info']} info")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ctxhygiene", description="Context hygiene for coding agents. Local and offline.")
    ap.add_argument("--version", action="version", version=f"ctxhygiene {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("audit", help="where your tokens go")
    a.add_argument("--claude-dir", default=str(claude.DEFAULT_DIR))
    a.add_argument("--cursor-dir", default=str(cursor.DEFAULT_DIR))
    a.add_argument("--exclude", action="append", default=[], help="skip session paths containing this text")
    a.add_argument("--json", action="store_true", help="full report as JSON (includes project names and paths)")
    a.add_argument("--share", action="store_true",
                   help="aggregate numbers only (no names, paths or text), printed for you to review and share by hand")
    li = sub.add_parser("lint", help="check memories, rules, skills and instruction files")
    li.add_argument("paths", nargs="*", default=["."], help="project roots to scan (default: current directory)")
    li.add_argument("--no-home", action="store_true", help="skip ~/.claude memories, skills and CLAUDE.md")
    li.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    if args.cmd == "audit":
        report = {"version": __version__,
                  "claude": audit.claude_audit(claude.load(args.claude_dir, tuple(args.exclude))),
                  "cursor": audit.cursor_audit(cursor.load(args.cursor_dir))}
        if args.share:
            print("# Review everything below before sharing. Nothing is sent anywhere by ctxhygiene.")
            print(json.dumps(audit.share_payload(report), indent=2, default=str))
        elif args.json:
            print(json.dumps(report, indent=2, default=str))
        else:
            render_audit(report)
        return 0

    res = lint.check(lint.discover([Path(p) for p in args.paths], include_home=not args.no_home))
    if args.json:
        print(json.dumps({"always_loaded_tokens": res.always_loaded_tokens,
                          "findings": [{**f.__dict__, "path": str(f.path)} for f in res.findings]}, indent=2))
    else:
        render_lint(res)
    return 1 if any(f.severity == "error" for f in res.findings) else 0


if __name__ == "__main__":
    sys.exit(main())
