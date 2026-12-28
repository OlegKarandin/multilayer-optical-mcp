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
  checks at the tool boundary: the frequency check (on the grid, and free), the
  refusal of harmful single changes, the unknown names listed by
  `define_risk_group`, and `reroute_service`'s warnings.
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
  `snapshot_branch` and `snapshot_restore` (they replace it).
- **No live plan without a check.** `commit_plan` validates the plan itself, on
  every call, and a live commit also needs `confirm=True`. No earlier
  `validate_plan` call is required or remembered.
- **Return structured data, never prose.** Violations, drift and solver status
  (`solution` / `partial` / `no_solution`) are typed fields. An infeasible
  request is a `no_solution` result, not an exception.
- **An unknown name gets an error record:** `{"error": "unknown_name", "kind", "names"}`. A tool
  that takes names calls the `_check_...` helpers first; they raise `_BadInput`, and the `tool`
  wrapper turns only that into the record. Any other exception is a bug and still raises. Plans
  and single changes report it as an `invalid_plan` violation. Add a row to
  `tests/test_server_unknown_names.py` for every new argument that is a name.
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

## The real network (`--real`)

- **Only these tools may use `real`:** `measure_lightpaths`, `get_real_status`, `sync_failures`, the `real_...`
  controls, a confirmed `commit_plan`, and the four single-change tools with `live=True`. Everything else sees the model.
- **Never put it, or anything computed on it, into `snapshots` or `results`:** other tools would hand it out.
- **No answer, error or log line may name where a hidden loss is,** nor the element that limits a real signal.
- **A new tool needs a row in `tests/test_server_no_leak.py`,** which compares its answer with and without a hidden loss.

## Layout

```
src/multilayer_optical_mcp/server.py   build_app(model=..., snapshots=..., results=..., real=...,
                                       real_controls=...) -> MCPServer,
                                       all @tool definitions (one call runs at a time), main()
tests/conftest.py                      call_tool(app, name, **kwargs): invoke a tool without a transport;
                                       shared test networks
tests/test_server_*.py                 one file per tool group
tests/test_server_no_leak.py           a hidden loss must not show in any answer of the model
tests/e2e/test_flood_scenario.py       the risk-group scenario through call_tool on a real GNPy network
```

`build_app` keeps one shared, content-addressed `HarvestCache` for the whole
server. Don't create caches per call: the solvers probe the same paths
repeatedly within and across calls, and the cache key already covers
everything that determines the result.

Running it: `multilayer-optical-mcp --topology <topology.json> [--state <state.json>] [--real <real.json> [--real-controls]]`.
`--topology` alone loads the topology; `--state` (which requires it) adds an
operating state built offline by the simulator's
`multilayer-optical-network-build`. The server never builds one itself.

## Known traps

- **Branch before any what-if.** `inject_*` changes the current state. Create a
  snapshot first and restore it before committing, or the commit is judged on
  the damaged network and rejected.
- **`commit_plan` judges the whole network,** not only what the plan touches.
  `baseline="standing"` sets older problems aside.
- **Design margin is invisible.** Margins are 0.5 dB lower than GSNR minus the
  `required_gsnr_db` that `get_transceiver_modes` shows. Only `mode_infeasible`
  violations name it (`design_margin_db`).
- **Simulator v0.3.0 is stricter than v0.2.3.** Unknown keys or groups in `avoid` and `constraints`,
  unknown levels and unknown plan keys are refused, where they were ignored. `inject_failure` takes
  a site name as its ROADM.
- **Each direction of an IP link has the full capacity,** and a lightpath occupies its channel both
  ways. Code here that adds up load or looks for a free channel must count per direction
  (`offered_load_per_direction`) and on the return lines (`two_way_lines`).
- **The storm benchmark does not use this version.** It is pinned to commit `4a53150`, the last one on
  simulator v0.2.3, whose wrong answers its notes accept.

## Working here

- **Environment:** conda env `multilayer-optical-mcp-server`, with the simulator
  installed from its git tag (not an editable checkout). Commands are in
  notes/STATE.md. The env `multilayer-optical-mcp` belongs to the storm benchmark: it
  holds the old server on simulator v0.2.3. Install nothing into it.
- **Installing on Windows:** if `pip install .` fails with "No such file ...
  dependency_links.txt", the folder path is too long (260 characters is the
  limit). Install from a shorter path.
- **`pytest` tests this checkout** (`pythonpath` in `pyproject.toml`).
- **Tests call tools through `call_tool`.** It goes through the registered tool
  function, so argument handling and serialization are tested too. Add a test
  for every new tool or argument.
- **The simulator pin** is `multilayer-optical-network @ git+...@vX.Y.Z` in
  `pyproject.toml`. The tag must exist on GitHub before the pin moves, or CI's
  install fails. Bump the pin in its own commit.
- **Lint:** `ruff==0.15.15`, pinned in `pyproject.toml` and CI.
- **`master` is protected:** pull request, one review, linear history, also for
  admins. The owner cannot review their own pull request, so each
  merge needs the owner's OK for a temporary bypass: ask every time.
