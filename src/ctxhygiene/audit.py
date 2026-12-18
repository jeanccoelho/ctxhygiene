"""Where do the tokens go? Read-only analysis of local agent transcripts.

Costs are in "input-token equivalents" (one uncached input token = 1). Default weights follow
Anthropic's published price ratios: cache read 0.1x, 5-minute cache write 1.25x, 1-hour cache
write 2x, output 5x. Override with --weights if your pricing differs.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass

from .sources import claude as cc
from .sources import cursor as cu

WEIGHTS = {"cache_read": 0.1, "cache_write_5m": 1.25, "cache_write_1h": 2.0, "cache_write_other": 1.25,
           "input": 1.0, "output": 5.0}
WINDOWS = (100_000, 150_000, 200_000, 300_000)
GRACE = 5


def call_cost(c: cc.Call, w=WEIGHTS) -> dict[str, float]:
    return {
        "re-sent context (cache reads)": w["cache_read"] * c.cache_read,
        "new context (cache writes)": w["cache_write_5m"] * c.cache_write_5m + w["cache_write_1h"] * c.cache_write_1h
        + w["cache_write_other"] * c.cache_write_other,
        "uncached input": w["input"] * c.input,
        "output (answers + thinking)": w["output"] * c.output,
    }


def pct(values, q):
    if not values:
        return 0.0
    s = sorted(values)
    return s[min(len(s) - 1, int(q * len(s)))]


@dataclass
class Calibration:
    tokens_per_char: float
    tokens_per_image: float
    fit_r2: float


def calibrate(sessions: list[cc.Session]) -> Calibration:
    """Fit context growth: d(context) = a * d(chars present) + b * d(images present), per segment."""
    sxx = sxy = syy = sx_y = sy_y = 0.0
    rows = []
    for s in sessions:
        n = len(s.calls)
        chars = [0.0] * (n + 1)
        imgs = [0.0] * (n + 1)
        for it in s.items:
            if it.born < n:
                chars[it.born] += it.chars
                chars[it.seg_end] -= it.chars
                imgs[it.born] += it.images
                imgs[it.seg_end] -= it.images
        run_c = run_i = 0.0
        pres_c, pres_i = [], []
        for k in range(n):
            run_c += chars[k]
            run_i += imgs[k]
            pres_c.append(run_c)
            pres_i.append(run_i)
        bounds = s.segments + [n]
        for lo, hi in zip(bounds[:-1], bounds[1:]):
            for k in range(lo + 1, hi):
                rows.append((pres_c[k] - pres_c[lo], pres_i[k] - pres_i[lo],
                             s.calls[k].context - s.calls[lo].context))
    for x, y, t in rows:
        sxx += x * x
        sxy += x * y
        syy += y * y
        sx_y += x * t
        sy_y += y * t
    det = sxx * syy - sxy * sxy
    if not rows or det == 0:
        return Calibration(0.3, 1500.0, 0.0)
    a = (sx_y * syy - sy_y * sxy) / det
    b = (sy_y * sxx - sx_y * sxy) / det
    if a <= 0:
        a = 0.3
    if b <= 0:
        b = 1500.0
    mean_t = sum(t for *_, t in rows) / len(rows)
    ss_res = sum((t - (a * x + b * y)) ** 2 for x, y, t in rows)
    ss_tot = sum((t - mean_t) ** 2 for *_, t in rows) or 1.0
    return Calibration(a, b, 1 - ss_res / ss_tot)


def dead_weight(sessions: list[cc.Session], cal: Calibration, grace: int = GRACE) -> dict[str, dict]:
    """Per item kind: share of re-sent context, and how much of it was re-sent after its last use."""
    total: dict[str, float] = {}
    dead: dict[str, float] = {}
    for s in sessions:
        for it in s.items:
            if it.seg_end <= it.born:
                continue
            tok = cal.tokens_per_char * it.chars + cal.tokens_per_image * it.images
            last = it.uses[-1] if it.uses else it.born
            total[it.kind] = total.get(it.kind, 0.0) + tok * (it.seg_end - it.born)
            dead[it.kind] = dead.get(it.kind, 0.0) + tok * max(0, it.seg_end - (last + 1 + grace))
    t = sum(total.values()) or 1.0
    out = {k: {"share_of_context": v / t, "dead_after_last_use": dead[k] / v if v else 0.0}
           for k, v in sorted(total.items(), key=lambda kv: -kv[1])}
    out["_total"] = {"share_of_context": 1.0, "dead_after_last_use": sum(dead.values()) / t}
    return out


def window_simulation(sessions: list[cc.Session], cal: Calibration, w=WEIGHTS) -> dict:
    """What if auto-compaction triggered at a smaller window?

    Replays each session's real context curve. Whenever the simulated context passes the window,
    a compaction is simulated: the summariser reads the context, writes a summary, and the
    conversation restarts from the post-compaction size observed in your own data. This is an
    optimistic ceiling: it ignores re-reads caused by details lost in summaries.
    """
    post, summ = [], []
    for s in sessions:
        for b in s.segments[1:]:
            if b < len(s.calls):
                post.append(s.calls[b].context)
        summ += [cal.tokens_per_char * it.chars for it in s.items if it.kind == "compaction summary"]
    post_size = statistics.median(post) if post else 40_000
    summary_tokens = statistics.median(summ) if summ else 10_000
    base = sum(sum(call_cost(c, w).values()) for s in sessions for c in s.calls)
    real_compactions = sum(len(s.segments) - 1 for s in sessions)
    out = {"post_compaction_context": post_size, "summary_tokens": summary_tokens, "windows": {}}
    for win in WINDOWS:
        cost, extra = 0.0, 0
        start = min(post_size, win / 2)
        for s in sessions:
            seg_starts = set(s.segments)
            removed = 0.0
            for k, c in enumerate(s.calls):
                if k in seg_starts:
                    removed = 0.0
                ctx = c.context - removed
                if ctx > win:
                    extra += 1
                    cost += w["cache_read"] * ctx + w["output"] * summary_tokens + w["cache_write_1h"] * start
                    removed = c.context - start
                read = max(0.0, c.cache_read - removed)
                cc_ = call_cost(c, w)
                cost += (sum(cc_.values()) - cc_["re-sent context (cache reads)"]) + w["cache_read"] * read
        out["windows"][win] = {"savings": 1 - cost / base if base else 0.0,
                               "extra_compactions": extra, "real_compactions": real_compactions}
    return out


def claude_audit(sessions: list[cc.Session], w=WEIGHTS) -> dict:
    if not sessions:
        return {}
    parts: dict[str, float] = {}
    for s in sessions:
        for c in s.calls:
            for k, v in call_cost(c, w).items():
                parts[k] = parts.get(k, 0.0) + v
    total = sum(parts.values()) or 1.0
    ctx = [c.context for s in sessions for c in s.calls]
    per_session = sorted(((sum(sum(call_cost(c, w).values()) for c in s.calls), s.project, s.path)
                          for s in sessions), reverse=True)
    per_turn = []
    for s in sessions:
        costs = [sum(call_cost(c, w).values()) for c in s.calls]
        marks = sorted(set(s.human_turns)) + [len(s.calls)]
        for a, b in zip(marks[:-1], marks[1:]):
            if b > a:
                per_turn.append(sum(costs[a:b]))
    cal = calibrate(sessions)
    top5 = sum(x for x, *_ in per_session[:5])
    return {
        "sessions": len(sessions),
        "calls": len(ctx),
        "human_messages": sum(len(s.human_turns) for s in sessions),
        "total_cost": total,
        "cost_breakdown": {k: v / total for k, v in sorted(parts.items(), key=lambda kv: -kv[1])},
        "context": {"median": pct(ctx, 0.5), "p90": pct(ctx, 0.9), "max": max(ctx),
                    "share_calls_over_200k": sum(x > 200_000 for x in ctx) / len(ctx),
                    "share_calls_over_400k": sum(x > 400_000 for x in ctx) / len(ctx)},
        "per_message": {"median": pct(per_turn, 0.5), "p90": pct(per_turn, 0.9), "n": len(per_turn)},
        "top_sessions": [{"project": p, "path": path, "share": x / total} for x, p, path in per_session[:5]],
        "top5_share": top5 / total,
        "compactions": sum(len(s.compactions) for s in sessions),
        "calibration": cal.__dict__,
        "dead_weight": dead_weight(sessions, cal),
        "window_simulation": window_simulation(sessions, cal, w),
    }


def cursor_audit(sessions: list[cu.Session]) -> dict:
    if not sessions:
        return {}
    calls: dict[str, int] = {}
    for s in sessions:
        for k, v in s.tool_calls.items():
            calls[k] = calls.get(k, 0) + v
    n = sum(calls.values()) or 1
    turns = sum(s.turns for s in sessions)
    return {"sessions": len(sessions), "human_messages": turns, "tool_calls": n,
            "tool_calls_per_message": n / max(turns, 1),
            "tool_call_mix": {k: v / n for k, v in sorted(calls.items(), key=lambda kv: -kv[1])}}


def share_payload(report: dict) -> dict:
    """Aggregate numbers only: no project names, paths, or text. Meant to be read before sharing."""
    c = dict(report.get("claude") or {})
    c.pop("top_sessions", None)
    if "calibration" in c:
        c["calibration"] = {k: round(v, 3) for k, v in c["calibration"].items()}
    return {"tool": "ctxhygiene", "version": report.get("version"), "claude": c,
            "cursor": report.get("cursor") or {}}
