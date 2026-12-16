# multilayer-optical-mcp

@notes/STATE.md
@notes/DECISIONS.md

Before explaining a project term, check notes/CONCEPTS.md.

The MCP tool surface over the simulator
[`multilayer-optical-network`](https://github.com/OlegKarandin/multilayer-optical-network).
The whole server is one file, `src/multilayer_optical_mcp/server.py`. Every tool
is a thin wrapper that converts arguments, calls the simulator, and serializes a
typed result.

## Hard boundaries

- **No logic here that belongs in the simulator.** If a tool needs new
  behaviour (a solver option, a new violation type, a QoT field), add it to
  `multilayer-optical-network` with tests there, release a tag, then bump the
  pin here. A computation written inside `server.py` can't be tested without
  MCP, and the library's standalone users never get it. Today's exceptions are
  checks at the tool boundary: the occupied-wavelength check, the refusal of
  harmful single changes, and `reroute_service`'s warnings.
- **Disaster-agnostic.** The main client is an agent for storms and heatwaves;
  the server must not know that. No storm, flood, heat, geo or weather concept in any
  tool name, argument or docstring. Risk groups are plain asset lists
  (`define_risk_group`).
- **No solving in the LLM.** Tools are deterministic; the agent calls them.

## Contract rules for every tool

- **Tool names and argument schemas are a stable contract.** The app depends on
  them by name. Renaming or removing a tool or argument is a breaking change:
  add the new form, keep the old one, and say so in the PR.
- **Read tools never mutate. Mutating tools act on the current state,** never on
  a named snapshot. Besides the obvious ones, these also change it:
  `define_risk_group`, `inject_degradation`, `inject_failure`, `reroute_service`,
  `recompute_qot_under_loading` (it overwrites the stored signal quality),
  `snapshot_branch` and `snapshot_restore` (they replace it).
- **No live plan without a check.** `commit_plan` validates the plan itself, on
  every call, and a live commit also needs `confirm=True`. No earlier
  `validate_plan` call is required or remembered.
- **Return structured data, never prose.** Violations, drift and solver status
  (`solution` / `partial` / `no_solution`) are typed fields. An infeasible
  request is a `no_solution` result, not an exception. An unknown name is not yet
  uniform: some tools return `{"error": ...}`, others raise (`get_exposure`,
  `get_risk_group`, `route_service`, `inject_degradation`, `reroute_service`, ...).
- **No `set_capacity`.** IP capacity is derived from the transceiver mode, and
  zero when margin is negative. `set_modulation_format` is how capacity changes.
- **Margin is an output.** What-if injects impairments
  (`inject_degradation`) and recomputes. The threshold sweep is screening only.
- **Snapshot ids name frozen points.** `snapshot_branch` makes a copy of the
  given snapshot current and returns the same id. Call `snapshot_create` after
  mutating to name the new state. Both stores are bounded: snapshots
  (`max_snapshots=64`, 1 h) and signal-quality results (`max_results=512`,
  10 min).
- **Every tool's docstring is its documentation.** MCP clients show it to
  the model, so argument meanings, units and the return shape belong there.

## Layout

```
src/multilayer_optical_mcp/server.py   build_app(model=..., snapshots=..., results=...) -> MCPServer,
                                       all @app.tool() definitions, main() (CLI entry point)
tests/conftest.py                      call_tool(app, name, **kwargs): invoke a tool without a transport;
                                       shared test networks
tests/test_server_*.py                 one file per tool group
tests/e2e/test_flood_scenario.py       the risk-group scenario through call_tool on a real GNPy network
```

`build_app` keeps one shared, content-addressed `HarvestCache` for the whole
server. Don't create caches per call: the solvers probe the same paths
repeatedly within and across calls, and the cache key already covers
everything that determines the result.

Running it: `multilayer-optical-mcp --topology <topology.json> [--state <state.json>]`.
`--topology` alone loads the topology; `--state` (which requires it) adds an
operating state built offline by the simulator's
`multilayer-optical-network-build`. The server never builds one itself.

## Known traps

- **Branch before any what-if.** `inject_*` changes the current state. Create a
  snapshot first and restore it before committing, or the commit is judged on
  the damaged network and rejected.
- **Old damage blocks single changes.** `provision_lightpath`,
  `teardown_lightpath` and `set_modulation_format` also count damage that was
  there before. Once a failure has broken any service's protection, even an
  unrelated change is refused (reproduced 2026-12-16). Use a plan with
  `baseline="standing"` instead.
- **`commit_plan` judges the whole network,** not only what the plan touches.
  `baseline="standing"` sets older problems aside.
- **Design margin is invisible.** Margins are 0.5 dB lower than GSNR minus the
  `required_gsnr_db` that `get_transceiver_modes` shows. Only `mode_infeasible`
  violations name it (`design_margin_db`).
- **Known wrong answers of simulator v0.2.3,** fixed in the simulator but not
  released (its review of 2026-12-15; the first and fourth reproduced here):
  - `route_service`, `compute_restoration` and `solve_allocation` can light a new
    lightpath on a failed fibre. Pass the failed assets in `avoid` as well;
    `solve_allocation` has no such argument.
  - Protected routing can answer `no_solution` although a disjoint pair exists: 63
    of 272 site pairs of `german_17` (measured there). `compute_disjoint_paths`
    finds them.
  - `baseline="standing"` still rejects a repair that takes several steps.
  - `inject_failure` ignores unknown names silently, and a bare site name counts
    as one: use `roadm_1`, not `1`.
  - Failing the return-direction fibre of a lightpath does not take it down.
  - Spare capacity offered to new traffic may be reserved for protection.
  - `level="link"` gives the same verdict as `level="node"`.

## Working here

- **Environment:** conda env `multilayer-optical-mcp`, with the simulator
  installed from its git tag (not an editable checkout). Commands are in
  notes/STATE.md.
- **Installing on Windows:** if `pip install .` fails with "No such file ...
  dependency_links.txt", the folder path is too long (260 characters is the
  limit). Install from a shorter path.
- **`pytest` tests this checkout** (`pythonpath` in `pyproject.toml`). The client runs the copy
  installed in the conda env, so a change reaches it only after a reinstall.
- **Tests call tools through `call_tool`.** It goes through the registered tool
  function, so argument handling and serialization are tested too. Add a test
  for every new tool or argument.
- **The simulator pin** is `multilayer-optical-network @ git+...@vX.Y.Z` in
  `pyproject.toml`. The tag must exist on GitHub before the pin moves, or CI's
  install fails. Bump the pin in its own commit.
- **Lint:** `ruff==0.15.15`, pinned in `pyproject.toml` and CI.
- **`master` is protected:** pull request, one review, linear history, signed
  commits, also for admins. The owner cannot review their own pull request, so each
  merge needs the owner's OK for a temporary bypass: ask every time.
