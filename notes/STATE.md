# State: multilayer-optical-mcp (the tool server)

_Updated 2026-12-16. Rewrite this file as things change; keep it under ~60 lines._

## What this project is
It lets an LLM agent ask questions about a network and change it safely. MCP (Model Context Protocol) is the
standard by which a language model calls outside programs, here 43 tools. Each tool calls the simulator and
returns its answer as structured data. The server is the middle of a chain of three repositories:
```
agentic-optical-reoptimization   LLM agent + benchmark (local folder: storm-reoptimizer)
            | calls tools of
multilayer-optical-mcp           THIS repo (local folder: multilayer-optical-mcp-server)
            | installs, by git tag (now v0.2.3)
multilayer-optical-network       simulator (local folder: multilayer-optical-mcp, the old name)
```

## Now
- GitHub has `master` as of 2026-12-15, with simulator v0.2.3. Local `master`, not pushed, adds the cleanup of
  2026-12-16: shorter code and tests, these notes, and fixes for the server bugs found that day.
- The client runs the copy installed in the conda env, so nothing here reaches it before a reinstall.

## Next
1. Push `master` when the user agrees.
2. Reinstall the server in the conda env when the client should get the fixes. On the client's episodes the free
   baselines gave the same scores with the old and the new server (measured 2026-12-16).
3. Not now (decided 2026-12-16): move to a newer simulator. The server then needs, from the simulator's notes:
   - load per direction: `offered_load_per_link` and `reserved_capacity_per_link` are gone, replaced by
     `offered_load_per_direction` and `reserved_per_direction` (the server cannot start until this is done);
   - its own wavelength check, `_occupied_slot_error`, to count the return lines too (`two_way_lines`);
     `_off_grid_error` can use the simulator's `channel_of`;
   - `test_inject_failure_tool_unknown_asset_does_not_down_lightpath` to expect an error. With the two old
     functions stood in for, the other 95 tests pass (measured there);
   - tool descriptions checked again: "link" disjointness, reverse fibres and unknown names change meaning.
4. Not scheduled: a telemetry tool; naming which channel caused a margin loss.

## Waiting for the user
1. Return an error record for unknown names everywhere? Some tools raise. Recommended: yes; clients see a change.
2. `master` requires signed commits, but local commits are unsigned. Drop the rule, or set up signing?
   Recommended: drop it; the review rule already forces a bypass on every merge.

## How to run and check
- Tests: `conda run -n multilayer-optical-mcp python -m pytest tests/`: 101 passed, 1 skipped, 20 s (measured
  2026-12-16). They test this checkout, not the installed copy.
- The skipped one builds a network with real GNPy: set `OPTICAL_NET_RUN_GNPY_E2E=1`; passes in 36 s
  (measured 2026-12-16). GitHub never runs it, so run it after every change of simulator version.
- Lint: `conda run -n multilayer-optical-mcp python -m ruff check .` (clean, 2026-12-16).

## Where things are
| What | Where |
|---|---|
| All tools | `src/multilayer_optical_mcp/server.py` |
| Contract rules, traps, layout | `CLAUDE.md` |
| Network terms, simulator decisions | `notes/` of the simulator repo |
