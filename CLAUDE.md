# multilayer-optical-mcp

The MCP tool surface over
[`multilayer-optical-network`](https://github.com/OlegKarandin/multilayer-optical-network):
43 typed tools for multi-layer (IP-over-optical) network analysis, covering
GNPy QoT, routing and spectrum assignment, risk groups, what-if, and gated
validate/commit. The whole server is one file, `src/multilayer_optical_mcp/server.py`.
Every tool is a thin wrapper that converts arguments, calls the simulator, and
serializes a typed result.

The main client is
[`agentic-optical-reoptimization`](https://github.com/OlegKarandin/agentic-optical-reoptimization),
an LLM agent for storms and heatwaves. The server must not know that.

## Hard boundaries

- **No logic here that belongs in the simulator.** If a tool needs new
  behaviour (a solver option, a new violation type, a QoT field), add it to
  `multilayer-optical-network` with tests there, release a tag, then bump the
  pin here. A computation written inside `server.py` can't be tested without
  MCP, and the library's standalone users never get it.
- **Disaster-agnostic.** No storm, flood, heat, geo or weather concept in any
  tool name, argument or docstring. Risk groups are plain asset lists
  (`define_risk_group`).
- **No solving in the LLM.** Tools are deterministic; the agent calls them.

## Contract rules for every tool

- **Tool names and argument schemas are a stable contract.** The app depends on
  them by name. Renaming or removing a tool or argument is a breaking change:
  add the new form, keep the old one, and say so in the PR.
- **Read tools never mutate.** Mutating tools act on the current state or a
  named snapshot, and a live `commit_plan` requires a prior successful
  `validate_plan` plus `confirm=True`.
- **Return structured data, never prose.** Violations, drift and solver status
  (`solution` / `partial` / `no_solution`) are typed fields. An infeasible
  request is a `no_solution` result, not an exception.
- **No `set_capacity`.** IP capacity is derived from the transceiver mode, and
  zero when margin is negative. `set_modulation_format` is how capacity changes.
- **Margin is an output.** What-if injects impairments
  (`inject_degradation`) and recomputes. The threshold sweep is screening only.
- **Snapshot ids name frozen points.** `snapshot_branch` returns the branch
  point, not a live handle; call `snapshot_create` after mutating to name the
  new state. The snapshot store is bounded (`max_snapshots=64`, 1 h TTL) and the
  QoT result store too (`max_results=512`, 10 min TTL).
- **Every tool's docstring is its documentation.** MCP clients show it to
  the model, so argument meanings, units and the return shape belong there.

## Layout

```
src/multilayer_optical_mcp/server.py   build_app(model=..., snapshots=..., results=...) -> MCPServer,
                                       all @app.tool() definitions, main() (CLI entry point)
tests/conftest.py                      call_tool(app, name, **kwargs): invoke a tool without a transport
tests/test_server_*.py                 one file per tool group
tests/e2e/test_flood_scenario.py       the risk-group scenario through call_tool on a real GNPy network
```

`build_app` keeps one shared, content-addressed `HarvestCache` for the whole
server. Don't create caches per call: the solvers probe the same paths
repeatedly within and across calls, and the cache key already covers
everything that determines the result.

Running it: `multilayer-optical-mcp --topology <topology.json> [--state <state.json>]`.
`--topology` alone loads the topology; `--state` (which requires it) adds an operating state built offline by the simulator's
`multilayer-optical-network-build`. The server must never build one itself at
startup, because that takes minutes.

## Working here

- **Environment:** conda env `multilayer-optical-mcp`, with the simulator
  installed from its git tag (not an editable checkout). Run
  `conda run -n multilayer-optical-mcp python -m pytest tests/`.
- **Slow tests:** `OPTICAL_NET_RUN_GNPY_E2E=1 pytest tests/e2e/` drives the real
  GNPy adapter.
- **Tests call tools through `call_tool`.** It goes through the registered tool
  function, so argument handling and serialization are tested too. Add a test
  for every new tool or argument.
- **The simulator pin** is `multilayer-optical-network @ git+...@vX.Y.Z` in
  `pyproject.toml`. The tag must exist on GitHub before the pin moves, or CI's
  install fails. Bump the pin in its own commit.
- **Lint:** `ruff==0.15.15`, pinned in `pyproject.toml` and CI.
- **`master` is protected:** PR, one review, linear history, signed commits.
  Branch first. A GitHub rebase-merge rewrites commits and drops their
  signatures.
