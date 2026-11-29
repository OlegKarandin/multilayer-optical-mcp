# multilayer-optical-mcp

[![CI](https://github.com/OlegKarandin/multilayer-optical-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/OlegKarandin/multilayer-optical-mcp/actions/workflows/ci.yml)

An MCP server that exposes multi-layer (IP-over-optical) network analysis as 43
typed tools: physical-layer quality of transmission via GNPy, routing and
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

- **Read and mutate are strictly separated.** Read tools never change state.
- **Every mutation is simulatable before commit.** `validate_plan` replays a plan
  on a clone and checks *every intermediate state*, not just the endpoints. A
  live `commit_plan` requires a prior validation and explicit confirmation, and
  `reconcile` reads back what the control plane actually did.
- **Results are typed, never prose.** Violations come back as typed lists;
  solvers return `solution`, `partial` or `no_solution`, never an exception.
- **Capacity is derived, never stored.** An IP link's capacity follows from its
  lightpath's transceiver mode, and drops to zero when the margin goes negative,
  so a physical-layer change propagates to IP routing automatically.
- **Exploration never touches ground truth.** Snapshots and copy-on-write
  branches, bounded in number, hold every what-if.

## Tools

| Group | Tools |
|---|---|
| **State** (read) | `get_topology`, `get_lightpaths`, `get_services`, `get_traffic_matrix`, `get_transceiver_modes`, `list_srlgs`, `get_srlg_members` |
| **IP over optical** | `get_ip_topology`, `get_grooming_map`, `get_affected_services`, `simulate_ip_routing`, `reroute_service` |
| **Snapshots** | `snapshot_create`, `snapshot_branch`, `snapshot_restore`, `snapshot_diff` |
| **Physical layer** (GNPy) | `compute_qot`, `recompute_qot_under_loading`, `get_qot_breakdown`, `check_spectrum_feasibility` |
| **Risk groups** | `define_risk_group`, `list_risk_groups`, `get_risk_group`, `get_exposure` |
| **Routing and planning** | `compute_paths`, `compute_disjoint_paths`, `check_disjointness`, `solve_rsa`, `solve_allocation`, `route_service`, `compute_restoration`, `evaluate_objective` |
| **What-if** | `whatif_margin_threshold_sweep`, `whatif_max_feasible_mode`, `inject_degradation`, `inject_failure`, `whatif_sensitivity` |
| **Validate and commit** (mutating, gated) | `validate_plan`, `provision_lightpath`, `teardown_lightpath`, `set_modulation_format`, `commit_plan`, `reconcile` |

Two primitives are the reason this exists, since they are usually hand-rolled:

- **Dynamic risk groups.** `define_risk_group` takes a runtime asset list (say,
  every aerial span inside a storm cone) beyond the static design-time SRLGs, and
  `check_disjointness` re-audits an already-deployed working/protection pair
  against it. A pair certified disjoint at design time can turn out correlated.
- **What-if on the physics, not on the margin.** Margin is an output, never a
  dial: `inject_degradation` perturbs an amplifier's noise figure or a fiber's
  loss on a branch and lets the margin move as a consequence, per direction.

Every tool's arguments and return shape are documented in its docstring in
[`server.py`](src/multilayer_optical_mcp/server.py).

## Install and run

```bash
pip install .            # pulls multilayer-optical-network (pinned tag) and GNPy
multilayer-optical-mcp --topology <topology.json> [--state <state.json>]
```

The simulator ships a reference network to start with: `german_17.json` and a
prebuilt operating state `german_17_state.json`, in
`multilayer_optical_network/data/`. To add the server to Claude Code:

```bash
claude mcp add optical -- multilayer-optical-mcp --topology german_17.json --state german_17_state.json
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
inject_failure(asset_ids=[<the two spans>])            -> protection leg down too
compute_disjoint_paths(src=<a>, dst=<z>, basis="risk_group", level="link")
commit_plan(plan={...}, dry_run=true,  basis="risk_group", level="link")
commit_plan(plan={...}, dry_run=false, confirm=true, basis="risk_group", level="link")
reroute_service(service_id=<svc>, ip_path=[...], which="protection")
```

`tests/e2e/test_flood_scenario.py` asserts the `define_risk_group` /
`get_exposure` / `commit_plan` (dry-run then live) / `reroute_service` steps
above through `call_tool` against a real GNPy-built network, after driving
the disjointness/failure-injection/replan steps at the model layer (the same
solvers back both surfaces, so the finding is identical either way). Gated
behind `OPTICAL_NET_RUN_GNPY_E2E=1`, since it drives the real GNPy adapter.

## License

Apache-2.0. See [LICENSE](LICENSE).
