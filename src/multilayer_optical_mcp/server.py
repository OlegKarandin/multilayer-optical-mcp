"""MCP server over the multilayer-optical-network simulator.

`build_app` registers every tool; each one converts its arguments, calls the
simulator and serializes the typed result. The helpers above it are shared by
several tools or too long to read inline. `main` is the command-line entry point.

Simulator functions are imported with a leading underscore because most tools
have the same name as the function they call.
"""

from __future__ import annotations

import argparse
import json
import threading
from dataclasses import asdict, replace
from functools import wraps
from pathlib import Path

from mcp.server import MCPServer

from multilayer_optical_network.gnpy_adapter.adapter import (
    compute_qot as _compute_qot,
    recompute_qot_under_loading as _recompute_qot_under_loading,
    unattributed_channel_freqs_hz as _unattributed_channel_freqs_hz,
)
from multilayer_optical_network.gnpy_adapter.loading import Channel, LoadingState
from multilayer_optical_network.model.allocation import (
    make_adapter_evaluator,
    solve_allocation as _solve_allocation,
    solve_rsa as _solve_rsa,
)
from multilayer_optical_network.model.assets import Direction, Lightpath
from multilayer_optical_network.model.commit import (
    CommitResult, commit_plan as _commit_plan, reconcile as _reconcile,
)
from multilayer_optical_network.model.exposure import compute_exposure as _compute_exposure
from multilayer_optical_network.model.ip_assets import IPLink, Service
from multilayer_optical_network.model.ip_routing import (
    affected_services as _affected_services,
    offered_load_per_link as _offered_load_per_link,
    reserved_capacity_per_link as _reserved_capacity_per_link,
    simulate_ip_routing as _simulate_ip_routing,
)
from multilayer_optical_network.model.json_safety import safe_float as _safe_float
from multilayer_optical_network.model.modes import default_modes
from multilayer_optical_network.model.network import NetworkModel
from multilayer_optical_network.model.objective import evaluate_objective as _evaluate_objective
from multilayer_optical_network.model.plan import (
    Plan, PlanError, PlanOp, ProvisionLightpath, SetModulationFormat, TeardownLightpath,
    apply_op as _apply_op,
    plan_from_dict as _plan_from_dict,
    service_oms_sequence as _service_oms_sequence,
)
from multilayer_optical_network.model.qot_results import HarvestCache, QoTResultStore
from multilayer_optical_network.model.restoration import compute_restoration as _compute_restoration
from multilayer_optical_network.model.route_service import route_service as _route_service
from multilayer_optical_network.model.snapshots import SnapshotStore
from multilayer_optical_network.model.solvers import (
    check_disjointness as _check_disjointness,
    compute_disjoint_paths as _compute_disjoint_paths,
    compute_paths as _compute_paths,
)
from multilayer_optical_network.model.spectrum import (
    SpectrumGrid, check_spectrum_feasibility as _check_spectrum_feasibility,
)
from multilayer_optical_network.model.validate import (
    Violation, ViolationType,
    recompute_if_possible as _recompute_if_possible, validate_plan as _validate_plan,
)
from multilayer_optical_network.model.views import (
    affected_services_dict, allocation_result_dict, commit_result_dict,
    degradation_report_dict, disjointness_result_dict, drift_report_dict,
    failure_report_dict, feasibility_result_dict, grooming_map_dict,
    ip_routing_result_dict, ip_topology_dict, lightpaths_dict, margin_sweep_dict,
    max_feasible_mode_dict, objective_result_dict, placement_result_dict,
    restoration_result_dict, risk_groups_dict, route_service_result_dict,
    routing_result_dict, sensitivity_result_dict, services_dict, srlgs_dict,
    topology_dict, traffic_matrix_dict, validation_report_dict,
)
from multilayer_optical_network.model.violations import CommitResultModel, ValidationReportModel
from multilayer_optical_network.model.whatif import (
    inject_degradation as _inject_degradation,
    inject_failure as _inject_failure,
    margin_threshold_sweep as _margin_threshold_sweep,
    max_feasible_mode_view as _max_feasible_mode_view,
    whatif_sensitivity as _whatif_sensitivity,
)
from multilayer_optical_network.state_file import StateFileError, load_model_from_state_file
from multilayer_optical_network.topology_loader import load_model_from_topology_file


# ---------------------------------------------------------------- loading states

def _channel_from_dict(c: dict) -> Channel:
    return Channel(
        center_freq_hz=c["center_freq_hz"],
        slot_width_hz=c["slot_width_hz"],
        # Missing or None means the transmitter's default power; 0.0 means 0 dBm.
        power_dbm=c.get("power_dbm"),
        mode_id=c["mode_id"],
    )


def _network_loading(channels: list[dict]) -> LoadingState:
    """Channels lit anywhere in the network. A repeated frequency is legal: the
    same wavelength can be reused on disjoint fibers."""
    return LoadingState(channels=tuple(_channel_from_dict(c) for c in channels))


def _single_path_loading(channels: list[dict]) -> LoadingState:
    """Channels that all travel ONE path. Two carriers at the same frequency on
    one fiber are an error GNPy would not report, so build the state with
    union(), which raises on a clash."""
    loading = LoadingState.empty()
    for c in channels:
        loading = loading.union(LoadingState(channels=(_channel_from_dict(c),)))
    return loading


# --------------------------------------------------- errors and small serializers

def _plan_error_message(exc: Exception) -> str:
    """A PlanError describes the caller's plan. Anything else is a bug on our
    side, and the message must not blame the plan for it."""
    if isinstance(exc, PlanError):
        return str(exc)
    return f"unexpected internal error (not a plan-structure problem): {exc}"


def _invalid_plan_report(exc: Exception) -> dict:
    """A failed validation report for a plan that could not be validated."""
    return {
        "ok": False, "num_states": 0,
        "violations": [{"type": "invalid_plan", "state_index": 0,
                        "asset_id": None, "transient": False,
                        "message": _plan_error_message(exc)}],
    }


def _json_safe(value):
    """Infinite and NaN floats, which JSON does not have, become strings."""
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    return _safe_float(value)


def _risk_group_dict(rg) -> dict:
    return {"id": rg.id, "asset_ids": list(rg.asset_ids), "metadata": dict(rg.metadata)}


# ---------------------------- checks and reports for the single-change tools
# (provision_lightpath, teardown_lightpath, set_modulation_format, reroute_service)

# Far above floating-point rounding (under 1 Hz), far below the 100 GHz grid.
_GRID_TOLERANCE_HZ = 1e6


def _off_grid_error(grid: SpectrumGrid, center_freq_hz: float) -> dict | None:
    """Typed error if center_freq_hz is not the centre of a grid channel. The
    simulator's slot_of rounds, so it only objects outside the band."""
    try:
        nearest = grid.freq(grid.slot_of(center_freq_hz))
    except ValueError as exc:
        detail = str(exc)
    else:
        if abs(center_freq_hz - nearest) <= _GRID_TOLERANCE_HZ:
            return None
        detail = (f"frequency {center_freq_hz:.0f} Hz is between grid channels; "
                  f"the nearest is {nearest:.0f} Hz")
    return {
        "error": "off_grid_frequency",
        "detail": detail,
        "center_freq_hz": center_freq_hz,
    }


def _occupied_slot_error(
    model: NetworkModel, oms_sequence: tuple, center_freq_hz: float,
) -> dict | None:
    """Typed error if center_freq_hz is off the grid or already lit on an OMS of
    the path; None if it is free. Existing off-grid lightpaths are skipped
    (build_spectrum_state would raise on them): they are not this request's fault."""
    grid = SpectrumGrid.default()
    error = _off_grid_error(grid, center_freq_hz)
    if error is not None:
        return error
    slot = grid.slot_of(center_freq_hz)
    requested = set(oms_sequence)
    clashes: dict[str, list[str]] = {}
    for lp in model.list_lightpaths():
        try:
            lp_slot = grid.slot_of(lp.center_freq_hz)
        except ValueError:
            continue
        if lp_slot != slot:
            continue
        for oms_id in lp.oms_sequence:
            if oms_id in requested:
                clashes.setdefault(oms_id, []).append(lp.id)
    if not clashes:
        return None
    return {
        "error": "spectrum_clash",
        "detail": (
            f"center_freq_hz {center_freq_hz:.6e} Hz (slot {slot}) is already "
            f"occupied on OMS {sorted(clashes)} by existing lightpath(s); "
            f"retune to a free slot on those OMS or choose a different path."
        ),
        "slot": slot,
        "center_freq_hz": center_freq_hz,
        "oms_clashes": [{"oms_id": oms_id, "lightpaths": sorted(lps)}
                        for oms_id, lps in sorted(clashes.items())],
    }


def _shortfall_gbps(v: Violation) -> float:
    """How much capacity is missing, for the violations that have a size."""
    if v.type is ViolationType.PROTECTION_NOT_VIABLE:
        return v.detail["demand_gbps"] - v.detail["protection_capacity_gbps"]
    return v.detail.get("offload_gbps", v.detail.get("overflow_gbps", 0.0))


def _reject_if_harmful(
    model: NetworkModel, op: PlanOp, results: QoTResultStore, *,
    lightpath_id: str, own_ip_links: frozenset,
) -> dict | None:
    """Replay `op`, a change to one lightpath, on a clone. Returns the validation
    report if the change does new harm to anything else, else None.

    New: the same kind of violation was not there for the same asset before the
    change, or it was and more capacity is missing now. In the returned report
    `violations` holds what is new and `pre_existing` the rest.

    Not harm to others, so never a reason to refuse:
    - the changed lightpath not working in its mode, its own IP links
      (`own_ip_links`) overloaded, and the loss of traffic routed over them;
    - too little capacity on a link that was down before: some is better than none."""
    try:
        before = _validate_plan(model, Plan(ops=()), store=results).violations
        report = _validate_plan(model, Plan(ops=(op,)), store=results)
    except Exception as exc:
        return _invalid_plan_report(exc)

    old_shortfall = {(v.type, v.asset_id): _shortfall_gbps(v) for v in before}
    infeasible_before = {v.asset_id for v in before if v.type is ViolationType.MODE_INFEASIBLE}
    # With two lightpaths on one wavelength the simulator does not judge signal
    # quality or capacity at all, so for those "new" would mean nothing.
    clash_before = any(v.type is ViolationType.SPECTRUM_CLASH for v in before)

    def is_new(v: Violation) -> bool:
        key = (v.type, v.asset_id)
        return key not in old_shortfall or _shortfall_gbps(v) > old_shortfall[key]

    def harms_others(v: Violation) -> bool:
        if v.type in (ViolationType.INVALID_PLAN, ViolationType.SPECTRUM_CLASH,
                      ViolationType.DISJOINTNESS_COLLAPSE):
            return True
        if clash_before:
            return False
        if v.type is ViolationType.MODE_INFEASIBLE:
            return v.asset_id != lightpath_id
        if v.type is ViolationType.DROPPED_TRAFFIC:
            svc = model.get_service(v.asset_id)
            return not own_ip_links & {*svc.working_path, *svc.protection_path}
        if v.type in (ViolationType.IP_LINK_OVERLOAD, ViolationType.PROTECTION_OVERSUBSCRIBED):
            if v.type is ViolationType.IP_LINK_OVERLOAD and v.asset_id in own_ip_links:
                return False
            carrier = model.get_ip_link_lightpath_id(v.asset_id)  # None: the link is new
            return carrier is not None and carrier not in infeasible_before
        return True

    new = tuple(v for v in report.violations if is_new(v))
    if not any(harms_others(v) for v in new):
        return None
    old = tuple(v for v in report.violations if not is_new(v))
    return validation_report_dict(replace(report, violations=new, pre_existing=old))


def _recompute_and_report_qot(
    model: NetworkModel, results: QoTResultStore, lightpath_id: str,
) -> dict:
    """Recompute QoT after a change to a lightpath (until then its IP capacity is
    unknown) and report it, with a warning if the lightpath is left unusable."""
    _recompute_if_possible(model, results)
    try:
        st = model.get_qot_state(lightpath_id)
    except LookupError:
        return {
            "gsnr_db": None, "osnr_db": None, "margin_db": None,
            "mode_feasible": None,
            "warnings": [
                f"lightpath {lightpath_id!r}: QoT could not be determined "
                f"(recompute failed or found nothing to seed); derived "
                f"capacity for any IP link bound to this lightpath reads "
                f"as unknown until the next successful recompute."
            ],
        }
    warnings: list[str] = []
    if not st.mode_feasible:
        links = sorted(model.ip_links_for_lightpath(lightpath_id))
        link_note = (f"bound IP link(s) {links} now derive capacity 0 Gbps"
                     if links else
                     "no IP link is currently bound to this lightpath")
        warnings.append(
            f"lightpath {lightpath_id!r}: margin_db={st.margin_db:.3f} < 0 "
            f"(delivered GSNR is below the mode's required threshold); "
            f"{link_note} as a direct consequence of the margin-"
            f"feasibility gate (capacity = f(mode) only when margin >= 0)."
        )
    return {
        "gsnr_db": _safe_float(st.gsnr_db),
        "osnr_db": _safe_float(st.osnr_db),
        "margin_db": _safe_float(st.margin_db),
        "mode_feasible": st.mode_feasible,
        "warnings": warnings,
    }


def _reroute_overload_warnings(model: NetworkModel, ip_path: list[str], which: str) -> list[str]:
    """Links of the new path that are now over capacity. offered_load_per_link
    counts working paths only, so a protection reroute also adds the capacity
    reserved for protection."""
    load = _offered_load_per_link(model)
    reserved = _reserved_capacity_per_link(model) if which == "protection" else {}
    warnings: list[str] = []
    for ip_id in ip_path:
        offered = load[ip_id]
        try:
            cap = model.ip_link_capacity_gbps(ip_id)
        except LookupError:
            warnings.append(
                f"IP link {ip_id!r}: derived capacity is unknown (no QoT "
                f"recorded yet for its bound lightpath) -- offered load "
                f"{offered:.3f} Gbps cannot be checked against capacity "
                f"until the next recompute."
            )
            continue
        res = reserved.get(ip_id, 0.0)
        committed = offered + res
        if res > 0 and committed > cap:
            warnings.append(
                f"IP link {ip_id!r} is protection-reservation "
                f"oversubscribed on the new protection path: working "
                f"load {offered:.3f} Gbps + reserved protection "
                f"{res:.3f} Gbps = {committed:.3f} Gbps > derived "
                f"capacity {cap:.3f} Gbps."
            )
        elif offered > cap:
            warnings.append(
                f"IP link {ip_id!r} is oversubscribed on the new {which} "
                f"path: offered load {offered:.3f} Gbps > derived "
                f"capacity {cap:.3f} Gbps."
            )
    return warnings


def _lost_disjointness_warnings(model: NetworkModel, svc: Service) -> list[str]:
    """Warn if the service's two legs share a span. Needs both legs."""
    if not (svc.working_path and svc.protection_path):
        return []
    endpoints = (model.get_router(svc.src_router).site,
                 model.get_router(svc.dst_router).site)
    result = _check_disjointness(
        model, _service_oms_sequence(model, svc.working_path),
        _service_oms_sequence(model, svc.protection_path),
        basis="physical", level="link",
        endpoints_a=endpoints, endpoints_b=endpoints)
    if result.disjoint:
        return []
    return [
        f"service {svc.id!r}: working and protection paths are no "
        f"longer disjoint under basis=physical/level=link after "
        f"this reroute -- shared_assets={list(result.shared_assets)}, "
        f"shared_groups={list(result.shared_groups)}."
    ]


# ------------------------------------------------------------------------- tools

def build_app(*, model: NetworkModel | None = None,
              snapshots: SnapshotStore | None = None,
              results: QoTResultStore | None = None) -> MCPServer:
    """Build the server. `app._snapshots` exposes the snapshot store to the tests."""
    app = MCPServer("multilayer-optical-mcp")
    modes = default_modes()
    if snapshots is None:
        snapshots = SnapshotStore(initial=model or NetworkModel(modes=modes),
                                   max_snapshots=64, ttl_seconds=3600)
    if results is None:
        results = QoTResultStore(max_results=512, ttl_seconds=600)
    app._snapshots = snapshots  # type: ignore[attr-defined]
    # One cache for the whole server: the solvers probe the same paths again and
    # again, within and across calls. It never needs invalidating, because its key
    # covers everything that determines the result.
    harvest_cache = HarvestCache()

    # The SDK runs every call in its own thread, and all of them work on the same
    # network: without the lock, a read could see a change half done.
    lock = threading.Lock()

    def tool(fn):
        """Register `fn` as a tool that runs alone."""
        @wraps(fn)
        def run_alone(*args, **kwargs):
            with lock:
                return fn(*args, **kwargs)
        return app.tool()(run_alone)

    @tool
    def get_transceiver_modes() -> list[dict]:
        """Return all known transceiver modes with their bitrate and GSNR thresholds."""
        return [
            {
                "id": m.id,
                "bitrate_gbps": m.bitrate_gbps,
                "required_gsnr_db": m.required_gsnr_db,
                "symbol_rate_baud": m.symbol_rate_baud,
                "channel_spacing_hz": m.channel_spacing_hz,
            }
            for m in modes.list()
        ]

    @tool
    def snapshot_create() -> dict:
        """Create a snapshot of the current network state and return its id."""
        return {"id": snapshots.create()}

    @tool
    def snapshot_branch(parent_id: str) -> dict:
        """Branch from an existing snapshot for isolated what-if exploration.

        The returned id names the branch POINT: a frozen, immutable snapshot of
        the parent state at this instant. It is not a live handle — `current()`
        switches onto a fresh working copy, but mutating that copy does not
        change what this id refers to. To capture the branch's state after
        mutating it, call snapshot_create() again to get a new id."""
        try:
            return {"id": snapshots.branch(parent_id)}
        except KeyError:
            return {"error": "unknown or expired parent_id", "parent_id": parent_id}

    @tool
    def snapshot_restore(snapshot_id: str) -> dict:
        """Restore the current model to a previously saved snapshot."""
        try:
            snapshots.restore(snapshot_id)
        except KeyError:
            return {"error": "unknown or expired snapshot_id", "snapshot_id": snapshot_id}
        return {"restored": snapshot_id}

    @tool
    def snapshot_diff(a_id: str, b_id: str) -> dict:
        """Return a structured delta between two snapshots."""
        try:
            return snapshots.diff(a_id, b_id)
        except KeyError as exc:
            return {"error": "unknown or expired snapshot id", "id": str(exc)}

    @tool
    def compute_qot(
        oms_sequence: list[str],
        direction: str,
        mode_id: str,
        loading_channels: list[dict],
        center_freq_hz: float | None = None,
    ) -> dict:
        """Signal quality (QoT) of ONE channel on a path, with other channels lit
        beside it.

        loading_channels: every channel on the path, as a list of {center_freq_hz,
        slot_width_hz, mode_id, power_dbm (optional: default launch power)}.
        center_freq_hz: which of them to answer for, exactly as listed. Without it
        the answer is for the first listed channel whose mode is mode_id, so the
        order of the list matters.
        mode_id: the mode that channel is judged in.
        direction: "forward" or "backward".
        """
        state, rid = _compute_qot(
            model=snapshots.current(),
            store=results,
            oms_sequence=tuple(oms_sequence),
            direction=Direction(direction),
            mode_id=mode_id,
            loading=_single_path_loading(loading_channels),
            center_freq_hz=center_freq_hz,
        )
        return _json_safe({
            "gsnr_db": state.gsnr_db,
            "osnr_db": state.osnr_db,
            "margin_db": state.margin_db,
            "mode_feasible": state.mode_feasible,
            "limiting_element_id": state.limiting_element_id,
            "result_id": rid,
        })

    @tool
    def recompute_qot_under_loading(loading_channels: list[dict]) -> dict:
        """Recompute gated QoT for every lightpath in the current model under the given loading.

        loading_channels: list of {center_freq_hz, slot_width_hz, power_dbm, mode_id}.
        Returns a dict keyed by lightpath id, plus a "_broadcast_to_all_lightpaths_hz"
        key listing any frequencies in loading_channels not explained by an already-
        committed lightpath: those are broadcast as an interferer to every lightpath
        in the model (no OMS to scope them to — see recompute_qot_under_loading's
        docstring in gnpy_adapter/adapter.py for why, and its documented limitation
        for same-frequency reroutes).
        """
        loading = _network_loading(loading_channels)
        model = snapshots.current().clone()  # the simulator writes its answer on the model
        out = _recompute_qot_under_loading(model=model, store=results, loading=loading)
        broadcast_hz = _unattributed_channel_freqs_hz(model, loading)
        result = {
            lp: {
                "gsnr_db": _safe_float(s.gsnr_db),
                "osnr_db": _safe_float(s.osnr_db),
                "margin_db": _safe_float(s.margin_db),
                "mode_feasible": s.mode_feasible,
                "limiting_element_id": s.limiting_element_id,
                "result_id": rid,
            }
            for lp, (s, rid) in out.items()
        }
        result["_broadcast_to_all_lightpaths_hz"] = list(broadcast_hz)
        return result

    @tool
    def get_qot_breakdown(result_id: str) -> dict:
        """Retrieve the per-element QoT breakdown for a previous compute_qot call."""
        try:
            bd = results.get(result_id)
        except KeyError:
            return {"error": "unknown or expired result_id", "result_id": result_id}
        return _json_safe({
            "limiting_element_id": bd.limiting_element_id,
            "snapshots": [asdict(s) for s in bd.snapshots],
        })

    @tool
    def get_topology(layer: str = "both") -> dict:
        """Return network topology. layer ∈ {'optical', 'ip', 'both'}."""
        return topology_dict(snapshots.current(), layer=layer)

    @tool
    def get_lightpaths() -> list[dict]:
        """Return all lightpaths with mode, OMS path, and QoT if available."""
        return lightpaths_dict(snapshots.current())

    @tool
    def get_services() -> dict:
        """Return all services with working/protection paths and grooming map."""
        return services_dict(snapshots.current())

    @tool
    def get_traffic_matrix() -> dict:
        """Return the IP demand matrix aggregated across services."""
        return traffic_matrix_dict(snapshots.current())

    @tool
    def get_ip_topology() -> dict:
        """Routers and IP links; each link annotated with its underlying
        lightpath, derived (margin-gated) capacity, and current offered load."""
        return ip_topology_dict(snapshots.current())

    @tool
    def get_grooming_map() -> dict:
        """Coupling #3: which demands ride which lightpaths, both directions
        (by_service and by_lightpath)."""
        return grooming_map_dict(snapshots.current())

    @tool
    def get_affected_services(asset_id: str) -> dict:
        """Reverse lookup: services whose working or protection path crosses
        asset_id (IP link, lightpath, OMS, or fiber/amp/roadm uid)."""
        return affected_services_dict(snapshots.current(), asset_id)

    @tool
    def simulate_ip_routing() -> dict:
        """Read-only: account pinned working_path demand onto IP links and
        report {utilizations, congestion, dropped}. Routes nothing."""
        return ip_routing_result_dict(_simulate_ip_routing(snapshots.current()))

    @tool
    def reroute_service(service_id: str, ip_path: list[str], which: str = "working") -> dict:
        """Move a service's working_path (default) or protection_path onto a
        different IP-link sequence. `which` selects the leg: "working" or
        "protection". Validates contiguity src->dst; raises on an invalid path
        or an unrecognized `which`.

        Non-blocking `warnings` (always present, possibly empty), checked
        AFTER the reroute is applied, leg-aware on the overload check:
        for which="working", a plain IP-overload note for any new-path link
        whose working-only offered load now exceeds its derived capacity (or
        whose capacity is unknown -- no QoT recorded yet); for
        which="protection", the check instead compares offered working load
        PLUS the summed protection reservation (offered_load_per_link +
        reserved_capacity_per_link, gated on a genuine reservation > 0) against
        capacity -- offered_load_per_link alone never counts protection-path
        demand, so a plain-overload check would be structurally blind to the
        reservation this reroute itself places. And, only once the service has
        BOTH a non-empty working_path and protection_path, a disjointness
        re-check (basis=physical, level=link) against the service's true
        optical endpoints -- CLAUDE.md's scenario-1 catch, surfaced
        automatically instead of only on a separate audit call."""
        model = snapshots.current()
        if which == "working":
            model.set_service_working_path(service_id, tuple(ip_path))
            key = "working_path"
        elif which == "protection":
            model.set_service_protection_path(service_id, tuple(ip_path))
            key = "protection_path"
        else:
            raise ValueError(f"unrecognized which {which!r}: expected 'working' or 'protection'")
        svc = model.get_service(service_id)
        warnings = (_reroute_overload_warnings(model, ip_path, which)
                    + _lost_disjointness_warnings(model, svc))
        return {"service_id": svc.id, key: list(getattr(svc, key)), "warnings": warnings}

    @tool
    def list_srlgs() -> list[dict]:
        """Return all static, design-time shared risk link groups."""
        return srlgs_dict(snapshots.current())

    @tool
    def get_srlg_members(srlg_id: str) -> list[str]:
        """Return the asset ids belonging to an SRLG."""
        return list(snapshots.current().get_srlg_members(srlg_id))

    @tool
    def define_risk_group(
        rg_id: str, asset_ids: list[str], metadata: dict | None = None,
    ) -> dict:
        """Define a runtime risk group as an abstract asset partition.
        asset_ids are not validated against the model."""
        rg = snapshots.current().define_risk_group(
            rg_id=rg_id, asset_ids=tuple(asset_ids), metadata=metadata or {},
        )
        return _risk_group_dict(rg)

    @tool
    def list_risk_groups() -> list[dict]:
        """Return all runtime risk groups with their asset lists and metadata."""
        return risk_groups_dict(snapshots.current())

    @tool
    def get_risk_group(rg_id: str) -> dict:
        """Return a single risk group by id."""
        return _risk_group_dict(snapshots.current().get_risk_group(rg_id))

    @tool
    def get_exposure(service_id: str, risk_group_id: str) -> dict:
        """Intersect a service's working and protection asset footprints with a risk group.
        both_intersect=True signals the design-time-disjoint-but-now-correlated case."""
        res = _compute_exposure(snapshots.current(), service_id, risk_group_id)
        return {
            "service_id": res.service_id,
            "risk_group_id": res.risk_group_id,
            "working_intersects": res.working_intersects,
            "protection_intersects": res.protection_intersects,
            "both_intersect": res.both_intersect,
            "working_intersection": list(res.working_intersection),
            "protection_intersection": list(res.protection_intersection),
        }

    @tool
    def compute_paths(
        src: str, dst: str, k: int = 3, constraints: dict | None = None,
    ) -> dict:
        """k-shortest OMS routes from src to dst over the optical layer.
        Returns a typed status; no route yields status 'no_solution'. Assets
        marked failed (inject_failure) are automatically excluded from the
        search graph, on top of any explicit `constraints["avoid"]` — a route
        this tool would have returned before the failure may no longer appear."""
        if k < 1:
            # The solver would answer "no_solution", which means no route exists.
            return {"error": "k must be >= 1", "k": k}
        res = _compute_paths(snapshots.current(), src, dst, k, constraints)
        return routing_result_dict(res)

    @tool
    def check_disjointness(
        path_a: list[str], path_b: list[str],
        basis: str = "physical", level: str = "link",
        endpoints_a: list[str] | None = None,
        endpoints_b: list[str] | None = None,
    ) -> dict:
        """Audit whether two existing OMS-sequence paths are disjoint under a
        basis ∈ {physical, srlg, risk_group, union} and level ∈ {node, link,
        srlg, risk_group}. Returns shared_assets/shared_groups when not disjoint.

        Caveat: `level` only has an effect for basis="physical" (and the
        physical component of basis="union") — `node` compares optical nodes,
        anything else compares spans. For basis="srlg"/"risk_group", `level`
        is currently a no-op: both always use whole-group-membership (any
        overlap between a group's assets and the path's physical footprint,
        node or span, counts), regardless of which level value is passed.
        This is the coarsest/strictest reading, so it never under-reports a
        correlation — it just doesn't offer node-only/span-only granularity
        for these two bases.

        `endpoints_a`/`endpoints_b`, when given as [src_node, dst_node], are
        passed through VERBATIM instead of letting each path infer its own
        endpoint exclusions positionally from its own oms_sequence[0]/[-1].
        Positional inference is only correct when a path's OMS-sequence happens
        to be laid out starting exactly at its true demand source and ending
        exactly at its true demand destination; a caller that has the true
        endpoints on hand (e.g. a service's src_router/dst_router resolved to
        optical nodes) should pass them explicitly. Omitted (None), the prior
        positional-inference behavior is preserved."""
        ea = tuple(endpoints_a) if endpoints_a is not None else None
        eb = tuple(endpoints_b) if endpoints_b is not None else None
        res = _check_disjointness(snapshots.current(), path_a, path_b, basis, level,
                                   endpoints_a=ea, endpoints_b=eb)
        return disjointness_result_dict(res)

    @tool
    def compute_disjoint_paths(
        src: str, dst: str,
        basis: str = "physical", level: str = "link",
        best_effort: bool = False, constraints: dict | None = None,
    ) -> dict:
        """Find a disjoint pair src->dst under a basis/level. status 'solution'
        for a fully-disjoint pair, 'partial' for the best-effort minimum-overlap
        pair, 'no_solution' when none disjoint and best_effort is false. Assets
        marked failed (inject_failure) are automatically excluded from the
        search graph, on top of any explicit `constraints["avoid"]`.

        `basis`/`level` control what counts as *shared between the two
        returned paths* — they are a disjointness-COMPARISON axis, not an
        avoidance/exclusion mechanism: `basis="risk_group"` only guarantees
        the two legs don't share risk-group membership with EACH OTHER, not
        that either leg avoids the risk group's assets altogether. To force
        both legs clear of a specific risk group (or any other asset/SRLG
        set), pass `constraints={"avoid": {"risk_groups": [...]}}` (or
        `"assets"`/`"srlgs"`) — same shape as `compute_paths`'s `constraints`.

        Caveat: `level` only has an effect for basis="physical" (and the
        physical component of basis="union"); for basis="srlg"/"risk_group"
        it is currently a no-op — both always use whole-group-membership
        regardless of level (see check_disjointness's docstring for detail).

        Caveat: 'no_solution' can also mean the search was truncated by the
        solver's internal candidate/emission caps before exhaustively proving
        infeasibility, not only that no disjoint pair exists — do not read it
        as full-confidence proof of infeasibility on a very large or
        highly-parallel topology.

        The returned dict includes `exhaustive` (bool, default True): False
        when the search hit the total-candidate-emission cap before it could
        finish, a partial signal that the candidate space was truncated. This
        is a conservative, not complete, mitigation for the caveat above — it
        catches the emission-cap case but does NOT detect truncation caused
        solely by the narrower distinct-node-path cap, which can still leave
        `exhaustive=True` on a search that was in fact cut short. Treat
        `exhaustive=True` as "not known to be truncated," not as proof of
        completeness."""
        res = _compute_disjoint_paths(
            snapshots.current(), src, dst, basis, level, best_effort,
            constraints=constraints)
        return disjointness_result_dict(res)

    @tool
    def check_spectrum_feasibility(path: list[str], center_freq_hz: float) -> dict:
        """Is the channel at center_freq_hz free on every OMS along the path?
        Returns typed per-OMS clashes when not. slot_width is the fixed grid
        spacing (100 GHz)."""
        grid = SpectrumGrid.default()
        error = _off_grid_error(grid, center_freq_hz)
        if error is not None:
            return error
        slot = grid.slot_of(center_freq_hz)
        res = _check_spectrum_feasibility(snapshots.current(), tuple(path), slot, grid=grid)
        return feasibility_result_dict(res)

    @tool
    def solve_rsa(demands: list[dict]) -> dict:
        """Route + spectrum-assign optical demands. Each demand:
        {id, src, dst, protected?, required_gbps?, constraints?}. Mode falls out
        of the GNPy GSNR on the chosen route (highest feasible bitrate).

        A demand's own `constraints` (e.g. `avoid`) are honored for both
        unprotected placement and the working+protection pair of a protected
        demand. Routing is always shortest-path; there is no separate
        objective mode."""
        model = snapshots.current()
        qot = make_adapter_evaluator(model, results, harvest_cache=harvest_cache)
        return _json_safe(placement_result_dict(_solve_rsa(model, qot, demands)))

    @tool
    def solve_allocation(
        demands: list[dict], spare_inventory: dict, weights: dict | None = None,
    ) -> dict:
        """Greenfield heuristic: light new lightpaths from a per-site transponder
        count to serve as many weighted demands as possible. Each demand:
        {id, src, dst, demand_gbps, protected?, constraints?}. `constraints`
        (protected demands only): {basis?, level?, best_effort?} -- basis in
        {physical, srlg, risk_group, union}, level in {node, link, srlg,
        risk_group} (level is a no-op for basis srlg/risk_group -- see
        check_disjointness's docstring); defaults to physical/link/false
        when omitted. Each demand's `id` becomes the resulting `Service`'s
        `id` verbatim -- there is no separate service-id namespace. A demand
        id that collides with an already-present service id in the model is
        reported unplaced ("demand id collides with an existing service"),
        never silently overwritten; reuse a demand id across calls only when
        you mean "this is the same service" (e.g. re-processing a demand
        after a prior partial failure during restoration). Returns a typed
        solution/partial/no_solution with placed and unplaced demands.
        weights: per-demand priority (demand id -> ordering weight, higher =
        placed first); does not feed evaluate_objective's cost vector."""
        model = snapshots.current()
        qot = make_adapter_evaluator(model, results, harvest_cache=harvest_cache)
        return allocation_result_dict(
            _solve_allocation(model, qot, demands, spare_inventory, weights=weights))

    @tool
    def whatif_margin_threshold_sweep(threshold_db: float) -> dict:
        """Physics-free screening: lightpaths whose current margin is within
        threshold_db of zero (margin_db <= threshold_db), sorted ascending.
        Models no degradation; makes no causal claim. Read-only."""
        rows = _margin_threshold_sweep(snapshots.current(), threshold_db)
        return margin_sweep_dict(rows)

    @tool
    def whatif_max_feasible_mode() -> list[dict]:
        """Advisory read: per-lightpath current mode vs. the highest mode its
        recorded GSNR could carry, with direction (headroom/downshift/match/
        infeasible). Never mutates and never gates — validate_plan stays the
        commit gate for mode feasibility. Read-only."""
        rows = _max_feasible_mode_view(snapshots.current())
        return max_feasible_mode_dict(rows)

    @tool
    def inject_degradation(
        asset_id: str,
        nf_delta: float = 0.0,
        loss_delta: float = 0.0,
        threshold_db: float = 0.0,
    ) -> dict:
        """Branch what-if: add nf_delta dB NF to an amplifier and/or loss_delta dB
        loss to a fiber, recompute QoT under current loading, and return typed
        threshold crossings. Operate on a branch (snapshot_branch) — mutates state."""
        report = _inject_degradation(
            snapshots.current(), store=results, asset_id=asset_id,
            nf_delta=nf_delta, loss_delta=loss_delta, threshold_db=threshold_db)
        return degradation_report_dict(report)

    @tool
    def inject_failure(asset_ids: list[str]) -> dict:
        """Branch what-if: mark assets failed; every lightpath crossing a failed
        asset goes down (capacity 0). Operate on a branch — mutates state."""
        report = _inject_failure(snapshots.current(), tuple(asset_ids))
        return failure_report_dict(report)

    @tool
    def whatif_sensitivity(
        state_a: str, state_b: str, oms_sequence: list[str], direction: str,
        mode_id: str, loading_channels: list[dict],
    ) -> dict:
        """Diff per-element QoT contribution between two branches (e.g. a nominal
        baseline vs. one with inject_degradation applied) for the same
        path/direction/mode/loading. Isolates which asset's OWN contribution
        changed — not the cumulative GSNR-after figure, which shifts at every
        element downstream of the real cause too. Read-only; mutates neither
        branch. rows sorted by |gsnr_contribution_delta_db| descending."""
        try:
            model_a = snapshots.get(state_a)
            model_b = snapshots.get(state_b)
        except KeyError as exc:
            return {"error": "unknown or expired state id", "id": str(exc)}
        res = _whatif_sensitivity(
            model_a, model_b, store=results,
            oms_sequence=tuple(oms_sequence), direction=Direction(direction),
            mode_id=mode_id, loading=_single_path_loading(loading_channels),
        )
        return _json_safe(sensitivity_result_dict(res))

    @tool
    def compute_restoration(service_id: str, avoid: dict | None = None) -> dict:
        """Enumerate recovery candidates for a service over survivors. `avoid` is
        {assets?: [...], srlgs?: [...], risk_groups?: [...]} (typically a
        failure's asset set). `srlgs` matches static SRLG ids, `risk_groups`
        matches dynamic RiskGroup ids only (distinct namespaces).
        Read-only: returns typed candidates (full + degraded) with status
        solution/partial/no_solution. Every candidate here restores only the
        working leg (phase 1 -- get connectivity back fast); `protection_pending`
        in the result is True iff the service had a protection_path before the
        failure, signaling that re-protecting it is a separate, deliberate phase 2
        (route_service(protected=True) + reroute_service(which="protection")), not
        something this call does automatically. Does not mutate or commit anything."""
        model = snapshots.current()
        qot = make_adapter_evaluator(model, results, harvest_cache=harvest_cache)
        res = _compute_restoration(model, qot, service_id, avoid=avoid)
        return restoration_result_dict(res)

    @tool
    def validate_plan(
        plan: dict, basis: str = "physical", level: str = "link",
        dropped_tolerance_gbps: float = 0.0, baseline: str = "absolute",
    ) -> ValidationReportModel:
        """Replay a plan op-by-op on a clone and return a typed violation list,
        checked at EVERY intermediate state (not just endpoints). Violations:
        mode_infeasible, spectrum_clash, ip_link_overload, dropped_traffic (incl.
        unrouted demand), disjointness_collapse, protection_not_viable,
        protection_oversubscribed (1:1 reserved-capacity double-booking), plus
        invalid_plan for a malformed / bad-reference / duplicate-id plan — each
        with state_index and a `transient` flag for the make-before-break window.
        Read-only: ground truth is never mutated. NB: QoT is quasi-static; this
        does not certify the switching instant (the EDFA transient is out of scope).
        baseline="standing" reports findings already present before the plan
        under pre_existing and does not fail on them."""
        try:
            report = _validate_plan(
                snapshots.current(), _plan_from_dict(plan), store=results,
                basis=basis, level=level, dropped_tolerance_gbps=dropped_tolerance_gbps,
                baseline=baseline)
        except Exception as exc:
            return _invalid_plan_report(exc)
        return validation_report_dict(report)

    @tool
    def provision_lightpath(lightpath: dict, ip_link: dict | None = None) -> dict:
        """Light a new lightpath; optionally bind+bring-up an IP link on it.
        Rejects a genuine spectrum clash (same frequency already occupied on
        a shared OMS) or an off-grid `center_freq_hz` with a typed error and
        no mutation. Also gated for COLLATERAL damage to assets other than the
        one being provisioned: replayed as a one-op plan first, refused (typed
        validation report, `ok=False`, no mutation) if it would collapse a
        DIFFERENT service's disjointness, overload/oversubscribe an unrelated
        IP link, or leave protection non-viable elsewhere. This lightpath's
        OWN mode feasibility is never blocking -- provisioning a currently
        mode-infeasible lightpath is a legitimate state (capacity 0 until
        conditions improve); see the returned `mode_feasible`/`warnings`
        instead. Mutates the current model on success — branch first
        (snapshot_branch) to explore."""
        model = snapshots.current()
        oms_sequence = tuple(lightpath["oms_sequence"])
        center_freq_hz = lightpath["center_freq_hz"]
        clash = _occupied_slot_error(model, oms_sequence, center_freq_hz)
        if clash is not None:
            return clash
        op = ProvisionLightpath(
            lightpath=Lightpath(
                id=lightpath["id"], oms_sequence=oms_sequence,
                mode_id=lightpath["mode_id"], center_freq_hz=center_freq_hz),
            ip_link=None if ip_link is None else IPLink(
                id=ip_link["id"], a_router=ip_link["a_router"],
                z_router=ip_link["z_router"], lightpath_id=lightpath["id"]))
        rejection = _reject_if_harmful(
            model, op, results, lightpath_id=op.lightpath.id,
            own_ip_links=frozenset({op.ip_link.id}) if op.ip_link else frozenset())
        if rejection is not None:
            return rejection
        _apply_op(model, op)
        return {"lightpath_id": op.lightpath.id,
                "ip_link_id": op.ip_link.id if op.ip_link else None,
                **_recompute_and_report_qot(model, results, op.lightpath.id)}

    @tool
    def teardown_lightpath(lightpath_id: str) -> dict:
        """Tear down a lightpath and bring down every IP link bound to it.
        Reports `affected_services` -- the blast radius, computed BEFORE the
        teardown so it reflects what is about to be lost -- as
        [{service_id, demand_gbps, legs}], legs being any of "working"/
        "protection" that route through this lightpath. Gated for COLLATERAL
        damage only: replayed as a one-op plan first, refused (typed
        validation report, `ok=False`, no mutation, `affected_services` still
        reported so the caller can see why) if it would collapse a service's
        disjointness or leave protection non-viable. Dropping the traffic THIS
        lightpath itself carried is never blocking -- that is what a teardown
        means, and `affected_services` already reports it; a caller must still
        be able to tear down an in-use, unprotected lightpath. Mutates the
        current model on success — branch first to explore."""
        model = snapshots.current()
        try:
            ip_link_ids = frozenset(model.ip_links_for_lightpath(lightpath_id))
        except KeyError:
            ip_link_ids, affected_ids = frozenset(), ()  # unknown: rejected below as invalid_plan
        else:
            affected_ids = _affected_services(model, lightpath_id)
        affected_services: list[dict] = []
        for svc_id in affected_ids:
            svc = model.get_service(svc_id)
            legs = [leg for leg, path in (("working", svc.working_path),
                                          ("protection", svc.protection_path))
                    if ip_link_ids & set(path)]
            affected_services.append(
                {"service_id": svc.id, "demand_gbps": svc.demand_gbps, "legs": legs})
        op = TeardownLightpath(lightpath_id=lightpath_id)
        rejection = _reject_if_harmful(
            model, op, results, lightpath_id=lightpath_id, own_ip_links=ip_link_ids)
        if rejection is not None:
            rejection["affected_services"] = affected_services
            return rejection
        _apply_op(model, op)
        _recompute_if_possible(model, results)  # the neighbours lost an interferer
        return {"torn_down": lightpath_id, "affected_services": affected_services}

    @tool
    def set_modulation_format(lightpath_id: str, mode_id: str) -> dict:
        """Change a lightpath's transceiver mode; the bound IP link's capacity
        propagates automatically (capacity = f(mode), margin-gated). Gated for
        COLLATERAL damage only: replayed as a one-op plan first, refused (typed
        validation report, `ok=False`, no mutation) if the new mode collapses
        a service's disjointness, leaves protection non-viable, or overloads/
        oversubscribes an IP link OTHER than this lightpath's own bound
        link(s). This lightpath's own resulting mode feasibility, and an
        overload on its OWN bound link from the resulting capacity drop, are
        never blocking -- both are the direct, expected consequence of the
        mode change itself; see the returned `mode_feasible`/`warnings`
        instead. Mutates the current model on success — branch first to
        explore."""
        model = snapshots.current()
        op = SetModulationFormat(lightpath_id=lightpath_id, mode_id=mode_id)
        try:
            own_ip_links = frozenset(model.ip_links_for_lightpath(lightpath_id))
        except KeyError:
            own_ip_links = frozenset()  # unknown lightpath: rejected below as invalid_plan
        rejection = _reject_if_harmful(
            model, op, results, lightpath_id=lightpath_id, own_ip_links=own_ip_links)
        if rejection is not None:
            return rejection
        _apply_op(model, op)
        return {"lightpath_id": lightpath_id, "mode_id": mode_id,
                **_recompute_and_report_qot(model, results, lightpath_id)}

    @tool
    def commit_plan(
        plan: dict, dry_run: bool = True, confirm: bool = False,
        basis: str = "physical", level: str = "link",
        dropped_tolerance_gbps: float = 0.0, baseline: str = "absolute",
    ) -> CommitResultModel:
        """dry_run=True simulates on a clone and returns the would-be diff without
        touching state. A live commit (dry_run=False) validates first, requires
        confirm=True, then actuates; status is 'rejected' (violations),
        'requires_approval' (unconfirmed), 'committed', or
        'committed_with_failures' (control-plane partial failure — call reconcile).
        baseline="standing" reports findings already present before the plan
        under pre_existing and does not fail on them."""
        try:
            parsed = _plan_from_dict(plan)
        except Exception as exc:
            return commit_result_dict(CommitResult(
                status="rejected", dry_run=dry_run, applied_ops=0, failed_ops=0,
                intended_snapshot_id=None, validation=None,
                diff={"error": _plan_error_message(exc)}))
        result = _commit_plan(
            snapshots, parsed, store_results=results,
            dry_run=dry_run, confirm=confirm, basis=basis, level=level,
            dropped_tolerance_gbps=dropped_tolerance_gbps, baseline=baseline)
        return commit_result_dict(result)

    @tool
    def route_service(service_id: str, protected: bool = False,
                      basis: str = "physical", level: str = "link",
                      best_effort: bool = False, avoid: dict | None = None,
                      weights: dict | None = None) -> dict:
        """Service-level routing/restoration menu on the layered graph. avoid=None ->
        first-time routing; avoid={assets?,srlgs?,risk_groups?} -> restoration
        (srlgs matches static SRLG ids, risk_groups matches dynamic RiskGroup ids
        only). protected=True returns a disjoint-pair menu (best_effort ->
        min-overlap PARTIAL). Read-only. weights: per-cost-term weights for the
        7-term objective scalar (e.g. {"transponders": 2.0}); not a per-demand
        priority."""
        model = snapshots.current()
        qot = make_adapter_evaluator(model, results, harvest_cache=harvest_cache)
        res = _route_service(model, qot, service_id, protected=protected, basis=basis,
                             level=level, best_effort=best_effort, avoid=avoid, weights=weights)
        return route_service_result_dict(res)

    @tool
    def evaluate_objective(state: str | None = None, weights: dict | None = None) -> dict:
        """7-term cost vector + weighted scalar for a state (snapshot id; defaults to
        current). Terms are costs except total_margin (a benefit, subtracted).
        weights: per-cost-term weights (e.g. {"transponders": 2.0}); not a
        per-demand priority."""
        try:
            model = snapshots.get(state) if state else snapshots.current()
        except KeyError:
            return {"error": "unknown or expired state id", "state": state}
        return objective_result_dict(_evaluate_objective(model, weights))

    @tool
    def reconcile(intended_snapshot_id: str) -> dict:
        """After a live commit, diff actual network state against the intended
        end-state recorded at commit time. Returns typed drift[] (the ops the
        control plane failed to actuate); in_sync=True when reality matches."""
        return drift_report_dict(_reconcile(snapshots, intended_snapshot_id))

    return app


def main() -> None:
    """Run the server over stdio. --topology loads a topology file, --state adds an
    operating state built offline on top of it; with neither, the network is empty."""
    parser = argparse.ArgumentParser(prog="multilayer-optical-mcp")
    parser.add_argument(
        "--topology", type=str, default=None,
        help="Path to a topology JSON file to seed the model with at startup",
    )
    parser.add_argument(
        "--state", type=str, default=None,
        help="Path to an operating-state file (requires --topology); adds the "
             "lightpaths, IP links and services a prior build produced",
    )
    args = parser.parse_args()
    if args.state and not args.topology:
        parser.error("--state requires --topology: the state file is a delta on "
                     "top of a topology, and is meaningless without one")

    model = None
    if args.topology:
        files = [args.topology] + ([args.state] if args.state else [])
        for path in files:
            try:
                json.loads(Path(path).read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as exc:  # ValueError: not JSON, or not text
                parser.error(f"cannot read {path}: {exc}")
        modes = default_modes()
        try:
            if args.state:
                model = load_model_from_state_file(args.topology, args.state, modes=modes)
            else:
                model = load_model_from_topology_file(args.topology, modes=modes)
        except StateFileError as exc:
            # The usual cause is a topology rebuilt after the state file. The
            # message names both files; a traceback would bury it.
            parser.error(str(exc))
        except (LookupError, ValueError, TypeError, AttributeError) as exc:
            parser.error(f"{' or '.join(files)} does not have the expected content: "
                         f"{type(exc).__name__}: {exc}")
    build_app(model=model).run()
