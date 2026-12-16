# State: multilayer-optical-mcp (the tool server)

_Updated 2026-12-16. Rewrite this file as things change; keep it under ~60 lines._

## What this project is
It lets an LLM agent ask questions about a network and change it safely. MCP (Model Context Protocol) is the
standard by which a language model calls outside programs, here 43 tools. Each tool calls the simulator and
returns its answer as structured data. The server is the middle of a chain of three repositories:
```
agentic-optical-reoptimization   LLM agent + benchmark (local folder: storm-reoptimizer)
            | calls tools of (pinned to commit 4a53150, on simulator v0.2.3)
multilayer-optical-mcp           THIS repo (local folder: multilayer-optical-mcp-server)
            | installs, by git tag (now v0.3.0)
multilayer-optical-network       simulator (local folder: multilayer-optical-mcp, the old name)
```

## Now
- Branch `simulator-0.3.0`, not merged: the server on simulator v0.3.0. Load and overload warnings are per direction, a
  channel counts as taken on the return lines too, and the check of single changes uses the simulator's own comparison
  with older damage. Tool descriptions follow the new behaviour.
- `master` is still on v0.2.3.

## Next
1. When the tag v0.3.0 is on GitHub: create the conda env `multilayer-optical-mcp-server`, install, run all tests.
2. Push, but only after the storm benchmark's pin is on GitHub: its tests install this repository.
3. Error records for an unknown name instead of raising; planned for when work on the client resumes.
4. Not scheduled: a telemetry tool; naming which channel caused a margin loss.

## Waiting for the user
1. Error records for unknown names now? The reason to wait was that the client would see the change; it is pinned now.

## How to run and check
- Tests: `conda run -n multilayer-optical-mcp-server python -m pytest tests/`: 111 passed, 1 skipped, 20 s (measured
  2026-12-16 against the simulator's checkout, before its release). They test this checkout.
- The skipped one builds a network with real GNPy: set `OPTICAL_NET_RUN_GNPY_E2E=1` (passed 2026-12-16). GitHub never
  runs it, so run it after every change of simulator version.
- Lint: `conda run -n multilayer-optical-mcp-server python -m ruff check .` (clean, 2026-12-16).

## Where things are
| What | Where |
|---|---|
| All tools | `src/multilayer_optical_mcp/server.py` |
| Contract rules, traps, layout | `CLAUDE.md` |
| Network terms, simulator decisions | `notes/` of the simulator repo |
