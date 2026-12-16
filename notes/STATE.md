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
  2026-12-16: shorter code and tests, and these notes.
- The client runs the copy installed in the conda env, so nothing here reaches it before a reinstall.

## Next
1. Fix the server bugs found on 2026-12-16, each with a test (branch `fix/server-bugs`); then remove the trap
   "Old damage blocks single changes" from `CLAUDE.md`.
2. Hand the four simulator bugs of the same hunt to the simulator repo.
3. Later, with a newer simulator (question 1). The server then needs, from the simulator's notes:
   - load per direction: `offered_load_per_link` and `reserved_capacity_per_link` are gone, replaced by
     `offered_load_per_direction` and `reserved_per_direction` (the server cannot start until this is done);
   - its own wavelength check, `_occupied_slot_error`, to count the return lines too (`two_way_lines`);
   - `test_inject_failure_tool_unknown_asset_does_not_down_lightpath` to expect an error. With the two old
     functions stood in for, the other 95 tests pass (measured there);
   - tool descriptions checked again: "link" disjointness, reverse fibres and unknown names change meaning.
4. Not scheduled: a telemetry tool; naming which channel caused a margin loss.

## Waiting for the user
1. Simulator versions: stay on v0.2.3 with its known wrong answers (`CLAUDE.md`), or start again on a fixed one?
   Moving means rebuilding the client's saved networks and rerunning its benchmark.
2. Go through five built-in choices that only plans mention: a temporary problem rejects a plan; `commit_plan`
   re-validates by itself; protection capacity is fully reserved; risk groups accept unknown names; no tool
   creates a service.
3. Return an error record for unknown names everywhere? Some tools raise. Recommended: yes; clients see a change.
4. `master` requires signed commits, but local commits are unsigned. Drop the rule, or set up signing?
   Recommended: drop it; the review rule already forces a bypass on every merge.

## How to run and check
- Tests: `conda run -n multilayer-optical-mcp python -m pytest tests/`: 72 passed, 1 skipped, 17 s (measured
  2026-12-16). They test this checkout, not the installed copy.
- The skipped one builds a network with real GNPy: set `OPTICAL_NET_RUN_GNPY_E2E=1`; passes in 45 s
  (measured 2026-12-16). GitHub never runs it, so run it after every change of simulator version.
- Lint: `conda run -n multilayer-optical-mcp python -m ruff check .` (clean, 2026-12-16).

## Where things are
| What | Where |
|---|---|
| All tools | `src/multilayer_optical_mcp/server.py` |
| Contract rules, traps, layout | `CLAUDE.md` |
| Network terms, simulator decisions | `notes/` of the simulator repo |
| Old plans and reviews, from before the split | simulator folder, `docs/` (local only, not in git) |
