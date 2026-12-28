# Concepts: multilayer-optical-mcp

_Each term once, alphabetical: what is specific to the server, or needed to read its tools. Network terms
(lightpath, OMS, GSNR, margin, SRLG, exposure, disjointness, grooming ...) are in the
[simulator's CONCEPTS.md](https://github.com/OlegKarandin/multilayer-optical-network/blob/master/notes/CONCEPTS.md).
Examples use the `german_17` network of the pinned simulator v0.4.0: 23 lightpaths, 88 services, 26 of them
protected (measured 2026-12-16)._

## Avoid
**What it is:** what a route must stay clear of: `{"assets": [...], "srlgs": [...], "risk_groups": [...]}`. It is a
different question from a disjointness basis, which only says what two paths may not share with each other.
**Example:** 3 of the 10 options `route_service` gives for service d0000 cross the line between sites 0 and 1; with
its fibre `fiber_0_1_0` in `avoid`, none of 8 do. Failed assets are avoided without being named (measured).
**Where:** argument `avoid` of `route_service` and `compute_restoration`; `constraints["avoid"]` of
`compute_paths`, `compute_disjoint_paths` and each `solve_rsa` demand.

## Collateral damage
**What it is:** harm that a single change does to something other than the lightpath it names. This is what makes a
single-change tool refuse.
**Example:** tearing down `lp-cand-d0000-0` is refused because the protection path of service d0069 uses it; the
traffic it drops for d0000 alone would not block it.
Damage from before the call does not count.
**Where:** `_reject_if_harmful` in `server.py`.

## Current state
**What it is:** the one network that every tool reads and changes. There is no "which network" argument; only
`evaluate_objective`, `snapshot_diff` and `whatif_sensitivity` take snapshot ids.
**Example:** `inject_failure` takes lightpaths down in the current state, so create a snapshot first and restore it
afterwards.
**Where:** `snapshots.current()` in `server.py`.

## Dry run and confirm
**What it is:** the steps of `commit_plan`. By default it only tries the plan on a copy and returns the differences.
A live commit needs `dry_run=false` and `confirm=true`.
**Example:** a dry run answers `dry_run` even when the plan has violations: read `validation.ok`. A live call answers
`rejected`, `requires_approval`, `committed` or `committed_with_failures`.
**Where:** `commit_plan` in `server.py`; logic in the simulator's `model/commit.py`.

## Lever
**What it is:** how a routing candidate carries the traffic: `ip_reroute` (existing lightpaths), `optical_reroute`
(new ones) or `hybrid` (both).
**Example:** with its fibre cut and avoided, d0000 gets 8 candidates, all `optical_reroute`, each carrying its full
100 Gbps (measured).
**Where:** results of `route_service`, `compute_restoration`, `solve_allocation`.

## Loading channels
**What it is:** the list of signals assumed to be lit on the fibre when computing quality. You write it yourself, so
you can ask about channels that do not exist.
**Example:** `{"center_freq_hz": 191.4e12, "slot_width_hz": 100e9, "power_dbm": null, "mode_id": "800G@15.1dB"}`.
`null` means the default launch power; `0` means 0 dBm.
**Where:** argument `loading_channels` of `compute_qot`, `recompute_qot_under_loading`, `whatif_sensitivity`.

## Plan operations
**What it is:** the four changes a plan can hold: `provision_lightpath`, `teardown_lightpath`, `reroute_service`,
`set_modulation_format`. They run in order.
**Example:** `{"ops": [{"op": "set_modulation_format", "lightpath_id": "lp-cand-d0009-0", "mode_id": "300G@4.8dB"}]}`.
**Where:** argument `plan` of `validate_plan` and `commit_plan`; `plan_from_dict` in the simulator's `model/plan.py`.

## Real network and live change
**What it is:** with `--real`, a sealed second network next to the model. Tools measure it, but no answer says where it
differs. A live change (`live=true`, or a confirmed `commit_plan`) is carried out in both networks, or in neither.
**Example:** after `real_set_extra_loss({"f_omsAB": 3.0})` in the tests, `measure_lightpaths` reads lpAB lower, while
`get_lightpaths` answers exactly as before.
**Where:** the end of `build_app` in `server.py`; the simulator's `model/real_network.py`.

## Result id
**What it is:** a ticket for the detailed result of a signal-quality call, kept for 10 minutes (512 at most).
**Example:** `compute_qot` returns a `result_id`; `get_qot_breakdown(result_id)` lists what each amplifier and fibre
contributed and names the limiting one, here `amp_0_1_0`.
**Where:** `QoTResultStore`, created in `build_app`.

## Simulator pin
**What it is:** the exact simulator version the server installs, written as a git tag.
**Example:** `multilayer-optical-network @ git+...@v0.4.0`.
**Where:** `pyproject.toml`.

## Snapshot id
**What it is:** the name of a saved, read-only state. At most 64 are kept, for 1 hour; the one you branched from is
never dropped.
**Example:** `snapshot_branch(id)` returns the same id and makes a copy of that state current. Anything changed since,
such as a new risk group, is lost unless you called `snapshot_create` first.
**Where:** `snapshot_*` tools; `SnapshotStore`, created in `build_app`.

## Solver status
**What it is:** the verdict of a routing tool: `solution`, `partial` (some demand not carried, or paths that still
share something) or `no_solution`.
**Example:** an unknown site name also gives `no_solution` in `compute_paths`, so check the spelling first.
`compute_disjoint_paths` adds `exhaustive`: false means that it stopped searching early.
**Where:** field `status` of every routing and planning result.

## Spare inventory
**What it is:** how many unused transponders each site has. `solve_allocation` is the only tool that counts them;
all others assume there are always enough.
**Example:** `{}` means no spares anywhere, so demands must fit on lightpaths already lit.
**Where:** argument `spare_inventory` of `solve_allocation`.

## Transient
**What it is:** a problem that exists at some step of a plan but is gone at the end, for example while the old and new
lightpaths are both lit. It still rejects the plan.
**Example:** lighting a new lightpath pushes the old one below its required quality until the last step removes it.
**Where:** field `transient` of each violation.

## Violation
**What it is:** one problem found by validation, as a record with a type, the step (`state_index`), the asset and
numbers that help to repair it.
**Example:** `mode_infeasible` lists the slower modes that would work (`feasible_downshift_modes`);
`spectrum_clash` lists free wavelengths (`retune_candidates`).
**Where:** results of `validate_plan`, `commit_plan` and the refused single changes; types in the simulator's
`model/violations.py`.

## Weights
**What it is:** two different things under one name.
**Example:** in `route_service` and `evaluate_objective`, weights say how much each cost counts
(`{"transponders": 2.0}`). In `solve_allocation`, they say which demand goes first (`{"d0004": 10}`).
**Where:** argument `weights` of these three tools.
