# State: multilayer-optical-mcp (the tool server)

_Updated 2026-12-28. Rewrite this file as things change; keep it under ~60 lines._

## What this project is
It lets an LLM agent ask questions about a network and change it safely. MCP (Model Context Protocol) is the
standard by which a language model calls outside programs, here 43 tools (46 or 49 with a real network). Each tool calls the simulator and
returns its answer as structured data. The server is the middle of a chain of three repositories:
```
agentic-optical-reoptimization   LLM agent + benchmark (local folder: storm-reoptimizer)
            | calls tools of (pinned to commit 50f5b56, on simulator v0.3.0)
multilayer-optical-mcp           THIS repo (local folder: multilayer-optical-mcp-server)
            | installs, by git tag (now v0.4.0)
multilayer-optical-network       simulator (local folder: multilayer-optical-mcp, the old name)
```

## Now
- The server runs on simulator v0.4.0 (since 2026-12-28). New: the real network (`--real`, `--real-controls`; see README).
  Without `--real` there are the same 43 tools; four of them have a new argument `live`, which needs a real network.
- Since v0.3.0: load and overload warnings are per direction, a
  channel counts as taken on the return lines too, and the check of single changes uses the simulator's own comparison
  with older damage. Every tool answers an unknown name with an error record. Tool descriptions follow.
- The storm benchmark is on commit `50f5b56`, on simulator v0.3.0; its GitHub tests and README install exactly that one.

## Next
Not scheduled: a telemetry tool; naming which channel caused a margin loss.

## Waiting for the user
Nothing.

## How to run and check
- Tests: `conda run -n multilayer-optical-mcp-server python -m pytest tests/`: 251 passed, 1 skipped, 2 minutes (measured
  2026-12-28 with simulator v0.4.0). They test this checkout.
- The skipped one builds a network with real GNPy: set `OPTICAL_NET_RUN_GNPY_E2E=1` (passed 2026-12-28). GitHub never
  runs it, so run it after every change of simulator version.
- Lint: `conda run -n multilayer-optical-mcp-server python -m ruff check .` (clean, 2026-12-28).

## Where things are
| What | Where |
|---|---|
| All tools | `src/multilayer_optical_mcp/server.py` |
| Contract rules, traps, layout | `CLAUDE.md` |
| Network terms, simulator decisions | `notes/` of the simulator repo |
