# multilayer-optical-mcp

[![CI](https://github.com/OlegKarandin/multilayer-optical-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/OlegKarandin/multilayer-optical-mcp/actions/workflows/ci.yml)

An MCP server that exposes multi-layer (IP-over-optical) network analysis as 43
typed tools (46 or 49 with a real network, see below): physical-layer quality of transmission via GNPy, routing and
spectrum assignment, shared-risk groups, what-if analysis, and gated plan
validate/commit. An agent, or a human through any MCP client, can ask what-if
questions, route lightpaths, audit disjointness against risks that did not exist
at design time, and test a change plan before committing it.

The hard combinatorial and physical work is deterministic and already solved by
mature tools. This server does not reinvent it, and no solving happens inside
the language model: the agent *calls* these tools. The deterministic engine lives
in [`multilayer-optical-network`](https://github.com/OlegKarandin/multilayer-optical-network),
which this package depends on; this repo holds only the tool surface
(`server.py`) and its integration tests. It is used by
[`agentic-optical-reoptimization`](https://github.com/OlegKarandin/agentic-optical-reoptimization),
an LLM agent that reoptimizes the network ahead of storms and heatwaves.

## Design rules an agent can rely on

- **Read and mutate are separated.** Read tools never change state; the tools that
  do are marked in the table below.
- **Every mutation is simulatable before commit.** `validate_plan` replays a plan
  on a clone and checks *every intermediate state*, not just the endpoints. A
  live `commit_plan` validates the plan itself and requires explicit confirmation, and
  `reconcile` reads back what the control plane actually did.
- **Results are typed, never prose.** Violations come back as typed lists;
  solvers answer an infeasible request with `no_solution`, never an exception.
- **Capacity is derived, never stored.** An IP link's capacity follows from its
  lightpath's transceiver mode, and drops to zero when the margin goes negative,
  so a physical-layer change propagates to IP routing automatically.
- **Exploration can be undone.** What-if tools act on the current state, so create
  a snapshot first and restore it afterwards. Snapshots are bounded in number.

## Tools

Tools marked * change the current state.

| Group | Tools |
|---|---|
| **State** (read) | `get_topology`, `get_lightpaths`, `get_services`, `get_traffic_matrix`, `get_transceiver_modes`, `list_srlgs`, `get_srlg_members` |
| **IP over optical** | `get_ip_topology`, `get_grooming_map`, `get_affected_services`, `simulate_ip_routing`, `reroute_service`* |
| **Snapshots** | `snapshot_create`, `snapshot_branch`*, `snapshot_restore`*, `snapshot_diff` |
| **Physical layer** (GNPy) | `compute_qot`, `recompute_qot_under_loading`, `get_qot_breakdown`, `check_spectrum_feasibility` |
| **Risk groups** | `define_risk_group`*, `list_risk_groups`, `get_risk_group`, `get_exposure` |
| **Routing and planning** | `compute_paths`, `compute_disjoint_paths`, `check_disjointness`, `solve_rsa`, `solve_allocation`, `route_service`, `compute_restoration`, `evaluate_objective` |
| **What-if** | `whatif_margin_threshold_sweep`, `whatif_max_feasible_mode`, `inject_degradation`*, `inject_failure`*, `whatif_sensitivity` |
| **Validate and commit** | `validate_plan`, `provision_lightpath`*, `teardown_lightpath`*, `set_modulation_format`*, `commit_plan`*, `reconcile` |

With `--real` the server also holds a *real network*: a sealed second network that starts as a copy of the
model and can differ from it by hidden loss, failures and its design margin. It can be measured and changed, but no
answer says where a hidden loss is.

| Group | Tools |
|---|---|
| **Real network** (`--real`) | `measure_lightpaths`, `get_real_status`, `sync_failures`* |
| **Test controls** (`--real-controls`) | `real_set_extra_loss`, `real_fail`, `real_repair` (these change the real network) |

A confirmed `commit_plan` goes to both networks. `provision_lightpath`, `teardown_lightpath`,
`set_modulation_format` and `reroute_service` change only the model unless called with `live=true`. All other tools
work on the model. `snapshot_restore` never undoes anything in the real network.

Two primitives are the reason this exists, since they are usually hand-rolled:

- **Dynamic risk groups.** `define_risk_group` takes a runtime asset list (say,
  every aerial span inside a storm cone) beyond the static design-time SRLGs, and
  `check_disjointness` re-audits an already-deployed working/protection pair
  against it. A pair certified disjoint at design time can turn out correlated.
- **What-if on the physics, not on the margin.** Margin is an output, never a
  dial: `inject_degradation` perturbs an amplifier's noise figure or a fiber's
  loss and lets the margin move as a consequence, per direction.

Every tool's arguments and return shape are documented in its docstring in
[`server.py`](src/multilayer_optical_mcp/server.py).

## Install and run

```bash
pip install .            # pulls multilayer-optical-network (pinned tag) and GNPy
multilayer-optical-mcp --topology <topology.json> [--state <state.json>] [--real <real.json> [--real-controls]]
```

`--real` names a JSON file with what is different in the real network; every key may be left out, and `{}` is valid:

```json
{"extra_loss_db": {"<fiber id>": 3.0}, "failed_assets": ["<asset id>"], "design_margin_db": 0.5}
```

A value in `extra_loss_db` (0 to 40 dB) replaces any extra loss the records already hold for that fiber; to add to it, give the sum. `real_set_extra_loss` works the same way.

A client that has to find a fault itself must not get `--real-controls`, and must not be able to read this file.

The simulator ships a reference network to start with: `german_17.json` and a
prebuilt operating state `german_17_state.json`. Print where they were installed:

```bash
python -c "from multilayer_optical_network.data import reference_topology, reference_state; print(reference_topology('german_17'), reference_state('german_17'))"
```

To add the server to Claude Code, use those full paths:

```bash
claude mcp add optical -- multilayer-optical-mcp --topology <path>/german_17.json --state <path>/german_17_state.json
```

## Test

```bash
pip install .[dev]
pytest tests/ -v
OPTICAL_NET_RUN_GNPY_E2E=1 pytest tests/e2e/ -v    # slow: real-GNPy build
```

## Demo

`multilayer-optical-network`'s
[`examples/risk_group_exposure.py`](https://github.com/OlegKarandin/multilayer-optical-network/blob/master/examples/risk_group_exposure.py)
walks the flagship scenario as direct library calls: a protected service whose
working/protection legs were routed physically disjoint, until a
runtime-injected risk group (standing in for whatever a downstream geo-mapper
decided intersects a hazard polygon; this repo never sees the polygon itself)
reveals they were correlated all along. Exposure audit, disjointness re-check
under two bases, a real failure injection proving the correlation, replan,
validate, and a live commit + reconcile.

The equivalent sequence through this server's MCP tool surface, against a
model seeded with the same `german_17` reference network:

```
define_risk_group(rg_id="hazard-zone-1", asset_ids=[<the two spans>])
get_exposure(service_id=<svc>, risk_group_id="hazard-zone-1")
    -> both_intersect: true
check_disjointness(path_a=<working oms>, path_b=<protection oms>,
                    basis="physical",   level="link")  -> disjoint: true
check_disjointness(path_a=<working oms>, path_b=<protection oms>,
                    basis="risk_group", level="link")  -> disjoint: false,
                                                           shared_groups: ["hazard-zone-1"]
snapshot_create()                                      -> id
inject_failure(asset_ids=[<the two spans>])            -> protection leg down too
snapshot_restore(snapshot_id=<id>)                     # undo the trial failure
compute_disjoint_paths(src=<a>, dst=<z>, basis="risk_group", level="link")
commit_plan(plan={...}, dry_run=true,  basis="risk_group", level="link")
commit_plan(plan={...}, dry_run=false, confirm=true, basis="risk_group", level="link")
reroute_service(service_id=<svc>, ip_path=[...], which="protection")
```

The plan must also repair any other service that the new risk group exposes:
`commit_plan` judges the whole network and rejects the plan otherwise. To set aside
problems that were there before, pass `baseline="standing"`.

`tests/e2e/test_flood_scenario.py` runs this scenario through the tools on a real
GNPy-built network: exposure, failure injection, replanning, dry run, live commit
and reconcile. There the path moves with a `reroute_service` step inside the plan.
It is slow, so it runs only with `OPTICAL_NET_RUN_GNPY_E2E=1`.

## License

Apache-2.0. See [LICENSE](LICENSE).
