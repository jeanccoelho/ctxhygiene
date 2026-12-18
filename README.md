# ctxhygiene

**Context hygiene for coding agents.** See where your tokens go, and lint the memories, rules
and skills you feed your agent. Local and offline: nothing leaves your machine.

Same work, fewer tokens. Fewer tokens per unit of work means less compute per task, which
matters beyond any single bill.

```bash
uv tool install git+https://github.com/jeanccoelho/ctxhygiene   # or: pipx install git+https://...
# (not on PyPI yet)
ctxhygiene audit
ctxhygiene lint ~/code/my-project
```

Supports **Claude Code** (full cost analysis) and **Cursor** (work counts only; its transcripts
do not record token usage). No dependencies beyond the Python standard library.

## Why

We measured one heavy user's Claude Code sessions before writing this tool. Findings that
shaped it (n = 1, so treat them as hypotheses to check on your own data):

- **~80% of the cost was re-sending context.** Every API call re-sends the conversation so
  far; the median call carried ~340k tokens.
- **~29% of that re-sent context was no longer used** (old shell output, screenshots,
  tool results nobody referred to again).
- **Trimming mid-session does not pay**: it invalidates the prompt cache. The cheap moment to
  drop dead weight is **compaction**, when the cache is rebuilt anyway.
- **Injecting memories/docs on every message lost tokens** in every configuration we
  simulated. Letting the agent read on demand was cheaper.

So the tool starts with measurement (`audit`) and cheap, deterministic fixes (`lint`).

## `ctxhygiene audit`

Reads `~/.claude/projects/*/*.jsonl` and `~/.cursor/projects/*/agent-transcripts/`. Read-only.

- **Where it goes**: re-sent context (cache reads), new context (cache writes), output.
- **Context per call**: median, p90, share of calls above 200k/400k.
- **Cost per message you send**: the unit-of-work metric. Compare it week to week.
- **Dead weight by kind**: how much of each kind of item (shell output, file reads,
  screenshots, MCP output…) keeps being re-sent after its last use. "Use" is detected by the
  agent repeating distinctive terms (identifiers, paths, numbers) from the item later.
- **Compacting earlier**: replays your sessions with smaller auto-compaction windows. This is
  an **optimistic ceiling** (it ignores re-reads caused by details lost in summaries). Treat
  it as an experiment: change the window for a week (`CLAUDE_CODE_AUTO_COMPACT_WINDOW` or
  `/autocompact` in Claude Code), then run the audit again.

Costs are in input-token equivalents using Anthropic's price ratios (cache read 0.1×,
1-hour cache write 2×, 5-minute 1.25×, output 5×). Token sizes of context items are
calibrated against your own usage logs.

`--json` prints the full report. `--share` prints **aggregate numbers only** (no project
names, paths or text) so you can read it and decide whether to share it. ctxhygiene never
sends anything anywhere.

## `ctxhygiene lint [PATH ...]`

Scans project roots (default: current directory) and your home Claude Code folder:

| Where | What |
|---|---|
| `~/.claude/projects/*/memory/` | Claude Code memories and their `MEMORY.md` index |
| `~/.claude/skills/`, `.claude/skills/`, `.cursor/skills/` | skills (`SKILL.md`) |
| `.cursor/rules/` | Cursor rules |
| `CLAUDE.md`, `AGENTS.md`, `.cursorrules` | always-on instructions |

It reports the tokens you pay **in every session** (always-on instructions, `alwaysApply`
rules, the memory index, every skill description), and:

| Code | Severity | Check |
|---|---|---|
| CH001 | error (skill) / warning | no frontmatter |
| CH002 | error (skill) / warning | empty description: what the agent reads to decide relevance |
| CH003 | info | very short description |
| CH004 | warning | long skill description (loaded every session) |
| CH005 | warning | skill without `name` |
| CH010 | error | document above 6,000 tokens |
| CH011 | warning | above 2,000 tokens (1,000 if always loaded) |
| CH020 | warning | memory that reads like a dated log |
| CH030 | info | identical file in several places (e.g. worktree copies) |
| CH040 | error | `MEMORY.md` links to a missing file |
| CH041 | warning | memory not listed in `MEMORY.md` |

Exit code is 1 when there are errors, so it can run in CI. `--no-home` skips the home folder.

## What it does not do (yet)

- **No hooks, no changes to your agent.** A future `keeper` will choose what survives
  compaction (Claude Code's `PreCompact` hook output becomes instructions for the summary,
  and a `SessionStart` hook with source `compact` can re-inject context). It will only be
  enabled after a shadow test on **your** data shows a gain.
- **No automatic telemetry.** Ever. Sharing is `--share` plus copy and paste, by you.
- Other agents (Codex, Gemini CLI, OpenCode…) will be added when someone brings real
  transcripts to test against.

## Caveats

- Transcript formats are undocumented and can change; parsers skip what they do not know.
- "Use" detection is a heuristic. It can miss an item the model used silently.
- Numbers in this README come from a single user. Your mileage will differ; that is the point
  of running the audit.

## Development

```bash
uv venv && uv pip install -e '.[dev]'
.venv/bin/python -m pytest
```

Tests use synthetic transcripts generated in `tests/conftest.py`; no real conversation data
is stored in this repository.

## License

Apache-2.0
