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
from collections.abc import Container, Iterable
from dataclasses import asdict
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
    CommitResult, commit_plan as _commit_plan, full_actuator as _full_actuator,
    reconcile as _reconcile,
)
from multilayer_optical_network.model.exposure import (
    BASES, LEVELS, compute_exposure as _compute_exposure,
)
from multilayer_optical_network.model.ip_assets import IPLink, Service
from multilayer_optical_network.model.ip_routing import (
    affected_services as _affected_services,
    directions_crossed as _directions_crossed,
    offered_load_per_direction as _offered_load_per_direction,
    reserved_per_direction as _reserved_per_direction,
    simulate_ip_routing as _simulate_ip_routing,
)
from multilayer_optical_network.model.json_safety import safe_float as _safe_float
from multilayer_optical_network.model.modes import default_modes
from multilayer_optical_network.model.network import NetworkModel
from multilayer_optical_network.model.objective import evaluate_objective as _evaluate_objective
from multilayer_optical_network.model.optical_network import two_way_lines as _two_way_lines
from multilayer_optical_network.model.plan import (
    Plan, PlanError, PlanOp, ProvisionLightpath, RerouteService, SetModulationFormat,
    TeardownLightpath,
    apply_op as _apply_op,
    plan_from_dict as _plan_from_dict,
    service_oms_sequence as _service_oms_sequence,
)
from multilayer_optical_network.model.qot_results import HarvestCache, QoTResultStore
from multilayer_optical_network.model.real_network import (
    BadLoss, RealNetwork, UnknownName, both_networks as _both_networks, load_real_network,
    sync_failures as _sync_failures,
)
from multilayer_optical_network.model.restoration import compute_restoration as _compute_restoration
from multilayer_optical_network.model.route_service import route_service as _route_service
from multilayer_optical_network.model.snapshots import SnapshotStore
from multilayer_optical_network.model.solvers import (
    check_constraints as _check_constraints,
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
    """A PlanError or _BadInput describes the caller's request. Anything else is a bug on our
    side, and the message must not blame the plan for it."""
    if isinstance(exc, (PlanError, _BadInput)):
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


def _unknown_asset_ids(model: NetworkModel, asset_ids: list[str]) -> list[str]:
    """The names that neither exposure nor disjointness can match to an asset."""
    known = {link.id for link in model.list_ip_links()}
    known.update(lp.id for lp in model.list_lightpaths())
    for oms in model.list_oms():
        known.update((oms.id, *oms.elements))  # fibers, amplifiers and ROADMs
    return [a for a in asset_ids if a not in known and not model.has_roadm(a)]


_BASELINES = ("absolute", "standing")


class _BadInput(Exception):
    """The caller named something that does not exist. A tool answers with `record`
    instead of raising; any other exception is a bug and still raises."""

    def __init__(self, message: str, **record) -> None:
        super().__init__(message)
        self.record = record


def _check(kind: str, names: Iterable[str], known: Container[str]) -> None:
    """Raise _BadInput for the names of this kind that are not known."""
    unknown = [name for name in dict.fromkeys(names) if name not in known]
    if unknown:
        raise _BadInput(f"unknown {kind}: {unknown}",
                        error="unknown_name", kind=kind, names=unknown)


def _check_service(model: NetworkModel, service_id: str) -> None:
    _check("service", [service_id], {s.id for s in model.list_services()})


def _check_risk_group(model: NetworkModel, rg_id: str) -> None:
    _check("risk group", [rg_id], {g.id for g in model.list_risk_groups()})


def _check_sites(model: NetworkModel, *sites: str) -> None:
    _check("site", sites, {site for oms in model.list_oms()
                           for site in (oms.src_node_id, oms.dst_node_id)})


def _check_oms(model: NetworkModel, oms_ids: Iterable[str]) -> None:
    _check("OMS", oms_ids, {oms.id for oms in model.list_oms()})


def _check_modes(model: NetworkModel, mode_ids: Iterable[str]) -> None:
    _check("mode", mode_ids, {m.id for m in model.modes.list()})


def _check_assets(model: NetworkModel, asset_ids: Iterable[str]) -> None:
    asset_ids = list(asset_ids)
    unknown = set(_unknown_asset_ids(model, asset_ids))
    _check("asset", asset_ids, set(asset_ids) - unknown)


def _check_basis_and_level(basis: str, level: str) -> None:
    _check("basis", [basis], BASES)
    _check("level", [level], LEVELS)


def _check_channel(model: NetworkModel, oms_sequence: list[str], direction: str,
                   mode_id: str, loading_channels: list[dict]) -> None:
    _check_oms(model, oms_sequence)
    _check("direction", [direction], [d.value for d in Direction])
    _check_modes(model, [mode_id, *(c["mode_id"] for c in loading_channels)])


def _check_rules(model: NetworkModel, constraints: dict | None) -> None:
    """`constraints`, with the `avoid` in it, as the simulator will read them."""
    try:
        _check_constraints(model, constraints)
    except ValueError as exc:
        raise _BadInput(str(exc), error="invalid_constraints", detail=str(exc)) from exc


def _check_demands(model: NetworkModel, demands: list[dict]) -> None:
    _check_sites(model, *(d[end] for d in demands for end in ("src", "dst")))
    for d in demands:
        _check_rules(model, d.get("constraints"))


# ---------------------------- checks and reports for the single-change tools
# (provision_lightpath, teardown_lightpath, set_modulation_format, reroute_service)

def _off_grid_error(grid: SpectrumGrid, center_freq_hz: float) -> dict | None:
    """Typed error if center_freq_hz is not the centre of a grid channel."""
    try:
        grid.channel_of(center_freq_hz)
    except ValueError as exc:
        return {"error": "off_grid_frequency", "detail": str(exc),
                "center_freq_hz": center_freq_hz}
    return None


def _occupied_slot_error(
    model: NetworkModel, oms_sequence: tuple, center_freq_hz: float,
) -> dict | None:
    """Typed error if center_freq_hz is off the grid or already lit on an OMS of
    the path; None if it is free. A lightpath is two signals, one each way, so it
    also lights the lines back. Existing off-grid lightpaths are skipped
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
        for oms_id in _two_way_lines(model, lp.oms_sequence):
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


def _reject_if_harmful(
    model: NetworkModel, op: PlanOp, results: QoTResultStore, *,
    lightpath_id: str, own_ip_links: frozenset,
) -> dict | None:
    """Replay `op`, a change to one lightpath, on a clone. Returns the validation
    report if the change does new harm to anything else, else None.

    The simulator tells what is new or worse (`violations`) from what was there before
    (`pre_existing`). Not harm to others, so never a reason to refuse:
    - the changed lightpath not working in its mode, its own IP links
      (`own_ip_links`) overloaded, and the loss of traffic routed over them;
    - too little capacity on a link that was down before: some is better than none."""
    try:
        before = _validate_plan(model, Plan(ops=()), store=results, baseline="standing")
        report = _validate_plan(model, Plan(ops=(op,)), store=results, baseline="standing")
    except Exception as exc:
        return _invalid_plan_report(exc)

    infeasible_before = {v.asset_id for v in before.pre_existing
                         if v.type is ViolationType.MODE_INFEASIBLE}

    def harms_others(v: Violation) -> bool:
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

    if not any(harms_others(v) for v in report.violations):
        return None
    return validation_report_dict(report)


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


def _reroute_overload_warnings(
    model: NetworkModel, svc: Service, ip_path: list[str], which: str,
) -> list[str]:
    """Links of the new path that are now over capacity in the direction the service
    crosses them: each direction has the link's full capacity. The offered load counts
    working paths only, so a protection reroute also adds the capacity reserved for
    protection."""
    load = _offered_load_per_direction(model)
    reserved = _reserved_per_direction(model) if which == "protection" else {}
    warnings: list[str] = []
    for ip_id, router in _directions_crossed(model, svc, tuple(ip_path)):
        offered = load[ip_id, router]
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
        res = reserved.get((ip_id, router), 0.0)
        committed = offered + res
        if res > 0 and committed > cap:
            warnings.append(
                f"IP link {ip_id!r} from {router!r} is protection-reservation "
                f"oversubscribed on the new protection path: working "
                f"load {offered:.3f} Gbps + reserved protection "
                f"{res:.3f} Gbps = {committed:.3f} Gbps > derived "
                f"capacity {cap:.3f} Gbps."
            )
        elif offered > cap:
            warnings.append(
                f"IP link {ip_id!r} from {router!r} is oversubscribed on the new {which} "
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

_INSTRUCTIONS = (
    'A name the network does not have is answered with {"error": "unknown_name", '
    '"kind": what it should have been, "names": [...]}, and nothing is changed. '
    "validate_plan and the tools that change one lightpath report it as an invalid_plan "
    "violation instead.")


def build_app(*, model: NetworkModel | None = None,
              snapshots: SnapshotStore | None = None,
              results: QoTResultStore | None = None,
              real: RealNetwork | None = None,
              real_controls: bool = False) -> MCPServer:
    """Build the server. `app._snapshots` and `app._real` are there for the tests.

    `real` adds the tools that read the real network, `real_controls` those that break and
    mend it. Only these tools may use `real`: it is never put into `snapshots` or `results`,
    where other tools would find it."""
    if real_controls and real is None:
        raise ValueError("real_controls needs a real network")
    app = MCPServer("multilayer-optical-mcp", instructions=_INSTRUCTIONS)
    modes = default_modes()
    if snapshots is None:
        snapshots = SnapshotStore(initial=model or NetworkModel(modes=modes),
                                   max_snapshots=64, ttl_seconds=3600)
    if results is None:
        results = QoTResultStore(max_results=512, ttl_seconds=600)
    app._snapshots = snapshots  # type: ignore[attr-defined]
    app._real = real  # type: ignore[attr-defined]
    # One cache for the whole server: the solvers probe the same paths again and
    # again, within and across calls. It never needs invalidating, because its key
    # covers everything that determines the result.
    harvest_cache = HarvestCache()

    # The SDK runs every call in its own thread, and all of them work on the same
    # network: without the lock, a read could see a change half done.
    lock = threading.Lock()

    def tool(fn):
        """Register `fn` as a tool that runs alone and answers a name that does not
        exist with an error record."""
        @wraps(fn)
        def run_alone(*args, **kwargs):
            with lock:
                try:
                    return fn(*args, **kwargs)
                except _BadInput as exc:
                    return exc.record
                except UnknownName as exc:  # from the real network
                    return {"error": "unknown_name", "kind": exc.kind,
                            "names": list(exc.names)}
        return app.tool()(run_alone)

    # One step of a plan, on the model and, if there is one, on the real network before it.
    actuator = _full_actuator if real is None else _both_networks(real)

    def check_live(live: bool) -> None:
        if live and real is None:
            raise _BadInput("there is no real network", error="no_real_network")

    def change(model: NetworkModel, op: PlanOp, live: bool) -> None:
        """Carry out a change that the model accepts, with `live` in both networks."""
        if not live:
            _apply_op(model, op)
            return
        try:
            actuator(model, op)
        except PlanError as exc:
            raise _BadInput(str(exc), error="real_network_refused", reason=str(exc)) from exc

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
        """Go back to the snapshot `parent_id` and work on from there.

        This REPLACES the current network with a copy of that snapshot. Changes made
        since, committed ones too, are lost unless snapshot_create saved them. To
        explore from where you are now, call snapshot_create and branch from its id.

        Returns the same id. It keeps naming the snapshot, which later changes do not
        touch. To name the state after your changes, call snapshot_create again."""
        try:
            return {"id": snapshots.branch(parent_id)}
        except KeyError:
            return {"error": "unknown or expired parent_id", "parent_id": parent_id}

    @tool
    def snapshot_restore(snapshot_id: str) -> dict:
        """Replace the current network with a copy of a snapshot. Changes made since
        that were not saved with snapshot_create are lost."""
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
        slot_width_hz, mode_id, power_dbm (optional: default launch power)}. Each channel
        disturbs the others with the symbol rate of its mode.
        center_freq_hz: which of them to answer for, exactly as listed. Without it
        the answer is for the first listed channel whose mode is mode_id, so the
        order of the list matters.
        mode_id: the mode that channel is judged in.
        direction: "forward" or "backward".
        """
        _check_channel(snapshots.current(), oms_sequence, direction, mode_id, loading_channels)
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
        """What-if question: the signal quality (QoT) of every lightpath if the given
        channels were lit. Nothing is saved: the network keeps its stored QoT.

        loading_channels: every channel to assume lit, not only the added ones, as a
        list of {center_freq_hz, slot_width_hz, mode_id, power_dbm (optional)}. For a
        channel that is not lit yet, the symbol rate of its mode and its power count.

        Returns a dict keyed by lightpath id; each value is the worse of the two
        directions, with a `result_id` for get_qot_breakdown. A channel carries no
        path. One at the frequency of an existing lightpath is taken to be that
        lightpath, in its present mode, so this tool cannot show the effect of reusing the frequency on
        another path (use compute_qot on that path). Any other channel is assumed
        to disturb every lightpath; those frequencies are listed under
        "_broadcast_to_all_lightpaths_hz"."""
        _check_modes(snapshots.current(), (c["mode_id"] for c in loading_channels))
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
        """Signal quality after each element of the path, for a `result_id` from
        compute_qot or recompute_qot_under_loading. Values that are not finite, such as
        the GSNR before any noise, are the strings "Infinity", "-Infinity" and "NaN".
        Results are kept for 10 minutes, the last 512 of them."""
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
        """Routers and IP links. Each link has its lightpath, its capacity (from the
        lightpath's mode; 0 when the margin is negative, null when not computed yet)
        and `load_from`: the demand of the services whose working path uses it, by the
        router it leaves from. Each direction has the full capacity; `load_gbps` is the
        busier one. The load ignores failures; simulate_ip_routing gives the load after failover."""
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
        _check_assets(snapshots.current(), [asset_id])
        return affected_services_dict(snapshots.current(), asset_id)

    @tool
    def simulate_ip_routing() -> dict:
        """Read-only: put each service's demand on the path it uses now and report the
        load. A service whose working path is down rides its protection path; no new
        route is computed.

        Returns `utilizations` (per IP link; `offered_from` has the load by the router it
        leaves from, the other figures are those of the busier direction, and each
        direction has the full capacity), `congestion` (links over capacity either way),
        `restored` (services riding their protection path) and `dropped` (services
        with no usable path, links that are down, and `overflow_gbps`, the excess on
        congested links). get_ip_topology's `load_gbps` ignores failures instead."""
        return ip_routing_result_dict(_simulate_ip_routing(snapshots.current()))

    @tool
    def reroute_service(service_id: str, ip_path: list[str], which: str = "working",
                        live: bool = False) -> dict:
        """Move a service onto a different sequence of IP links. `which` is the path to
        move: "working" (default) or "protection". Raises if the links do not connect
        the service's two routers. Changes the current
        network, also when there are warnings.

        `warnings` (possibly empty) are about the state after the move, and about the
        direction in which the service crosses a link:
        - which="working": a link of the new path now carries more than its capacity,
          or its capacity is unknown. Only working traffic is counted.
        - which="protection": the same, counting working traffic plus all capacity
          reserved for protection on the link.
        - the working and protection paths are no longer physically disjoint, so one
          failure can take down both.

        live=True carries the change out in the real network too, where snapshot_restore does
        not undo it; the answer still describes the model. Refused, changing neither:
        {"error": "real_network_refused", "reason"} if the real network cannot do it, such as
        a channel that is in use there, and {"error": "no_real_network"} if the server has none."""
        check_live(live)
        model = snapshots.current()
        _check_service(model, service_id)
        _check("IP link", ip_path, {link.id for link in model.list_ip_links()})
        _check("which", [which], ("working", "protection"))
        key = f"{which}_path"
        if live:
            op = RerouteService(service_id=service_id, ip_path=tuple(ip_path), which=which)
            _apply_op(model.clone(), op)  # raises if the links do not connect, as without live
            change(model, op, live)
        elif which == "working":
            model.set_service_working_path(service_id, tuple(ip_path))
        else:
            model.set_service_protection_path(service_id, tuple(ip_path))
        svc = model.get_service(service_id)
        warnings = (_reroute_overload_warnings(model, svc, ip_path, which)
                    + _lost_disjointness_warnings(model, svc))
        return {"service_id": svc.id, key: list(getattr(svc, key)), "warnings": warnings}

    @tool
    def list_srlgs() -> list[dict]:
        """Return all static, design-time shared risk link groups."""
        return srlgs_dict(snapshots.current())

    @tool
    def get_srlg_members(srlg_id: str) -> list[str] | dict:
        """Return the asset ids belonging to an SRLG."""
        _check("SRLG", [srlg_id], {g.id for g in snapshots.current().list_srlgs()})
        return list(snapshots.current().get_srlg_members(srlg_id))

    @tool
    def define_risk_group(
        rg_id: str, asset_ids: list[str], metadata: dict | None = None,
    ) -> dict:
        """Define a named group of assets that may fail together, for get_exposure,
        check_disjointness and `avoid`. Raises if rg_id is already taken.

        asset_ids: ids of fibers, amplifiers, ROADMs, OMS, lightpaths or IP links.
        Names the network does not know now are accepted too, and listed in
        `unknown_asset_ids` (always present, empty if there are none): check it for
        typos. A bare site name is listed as well: `avoid` matches it, but
        get_exposure and check_disjointness do not. Use the site's ROADM id."""
        model = snapshots.current()
        rg = model.define_risk_group(
            rg_id=rg_id, asset_ids=tuple(asset_ids), metadata=metadata or {},
        )
        return {**_risk_group_dict(rg), "unknown_asset_ids": _unknown_asset_ids(model, asset_ids)}

    @tool
    def list_risk_groups() -> list[dict]:
        """Return all runtime risk groups with their asset lists and metadata."""
        return risk_groups_dict(snapshots.current())

    @tool
    def get_risk_group(rg_id: str) -> dict:
        """Return a single risk group by id."""
        _check_risk_group(snapshots.current(), rg_id)
        return _risk_group_dict(snapshots.current().get_risk_group(rg_id))

    @tool
    def get_exposure(service_id: str, risk_group_id: str) -> dict:
        """Intersect a service's working and protection asset footprints with a risk group.
        both_intersect=True signals the design-time-disjoint-but-now-correlated case."""
        _check_service(snapshots.current(), service_id)
        _check_risk_group(snapshots.current(), risk_group_id)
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
        """The k shortest OMS routes from site src to site dst over the optical layer.
        An OMS is the line between two neighbouring ROADMs. Returns a `status` and
        `paths`; no route gives status 'no_solution', and k < 1 gives {"error": ...}.

        constraints: {"avoid": {"assets": [...], "srlgs": [...], "risk_groups": [...]}},
        every key optional. A key that is not one of these, or a group that does not exist,
        gives {"error": "invalid_constraints"}; unknown asset names are ignored. Assets marked failed by
        inject_failure are always avoided."""
        if k < 1:
            # The solver would answer "no_solution", which means no route exists.
            return {"error": "k must be >= 1", "k": k}
        _check_sites(snapshots.current(), src, dst)
        _check_rules(snapshots.current(), constraints)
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
        srlg, risk_group}. Returns shared_assets/shared_groups
        when not disjoint. A lightpath needs the fibers of both directions, so the lines
        back count too.

        Caveat: `level` only has an effect for basis="physical" (and the
        physical component of basis="union") — `node` compares optical nodes
        and spans, anything else spans only, so two paths may pass the same ROADM. For basis="srlg"/"risk_group", `level`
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
        _check_oms(snapshots.current(), [*path_a, *path_b])
        _check_sites(snapshots.current(), *(endpoints_a or ()), *(endpoints_b or ()))
        _check_basis_and_level(basis, level)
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

        The returned dict includes `exhaustive`: False when one of these limits stopped
        the search, so that 'no_solution' does not prove that no disjoint pair exists."""
        _check_sites(snapshots.current(), src, dst)
        _check_basis_and_level(basis, level)
        _check_rules(snapshots.current(), constraints)
        res = _compute_disjoint_paths(
            snapshots.current(), src, dst, basis, level, best_effort,
            constraints=constraints)
        return disjointness_result_dict(res)

    @tool
    def check_spectrum_feasibility(path: list[str], center_freq_hz: float) -> dict:
        """Is the channel at center_freq_hz free on every OMS along the path? Returns
        `feasible` and the `clashes` per OMS. A frequency that is not a channel of the
        grid (100 GHz apart, 191.4 to 196.1 THz) gives {"error": "off_grid_frequency"}.
        A lightpath also occupies its channel on the lines back."""
        _check_oms(snapshots.current(), path)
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

        A demand's own `constraints` ({"avoid": {...}} as in compute_paths) are
        honored for both unprotected placement and the working+protection pair of
        a protected demand. Routing is always shortest-path; there is no separate
        objective mode."""
        model = snapshots.current()
        _check_demands(model, demands)
        qot = make_adapter_evaluator(model, results, harvest_cache=harvest_cache)
        return _json_safe(placement_result_dict(_solve_rsa(model, qot, demands)))

    @tool
    def solve_allocation(
        demands: list[dict], spare_inventory: dict, weights: dict | None = None,
    ) -> dict:
        """Greenfield heuristic: light new lightpaths from a per-site transponder
        count to serve as many weighted demands as possible. Each demand:
        {id, src, dst, demand_gbps, protected?, constraints?}. `constraints`:
        {avoid?} as in compute_paths, and for protected demands also
        {basis?, level?, best_effort?} -- basis in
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
        _check_demands(model, demands)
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
        infeasible). Modes with a higher symbol rate than the current one are not
        proposed: the recorded GSNR does not tell theirs. Never mutates and never gates — validate_plan stays the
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
        """What-if: make one asset worse, recompute signal quality, and return the
        margin of every lightpath before and after. `crossings` are the lightpaths that
        stopped working; `within_threshold` marks a margin of at most threshold_db.

        asset_id is ONE amplifier, with nf_delta (dB added to its noise figure), or ONE
        fiber, with loss_delta (dB added to its loss). Never give both. Raises, changing
        nothing, if a value would fall below zero.

        Changes the current network: call snapshot_create first, and snapshot_restore to undo."""
        model = snapshots.current()
        if nf_delta:
            _check("amplifier", [asset_id], model._amplifiers)
        if loss_delta:
            _check("fiber", [asset_id], model._fibers)
        report = _inject_degradation(
            model, store=results, asset_id=asset_id,
            nf_delta=nf_delta, loss_delta=loss_delta, threshold_db=threshold_db)
        return degradation_report_dict(report)

    @tool
    def inject_failure(asset_ids: list[str]) -> dict:
        """What-if: mark assets as failed. Every lightpath that needs one goes down
        (capacity 0), also when it is a fiber of the return direction.

        asset_ids: ids of fibers, amplifiers, ROADMs, OMS, lightpaths or IP links. A site
        name stands for its ROADM. One unknown name refuses the call and changes nothing.

        Changes the current network: call snapshot_create first, and snapshot_restore to undo."""
        model = snapshots.current()
        # A site name stands for its ROADM.
        _check_assets(model, (a for a in asset_ids if not model.has_roadm(f"roadm_{a}")))
        report = _inject_failure(model, tuple(asset_ids))
        return failure_report_dict(report)

    @tool
    def whatif_sensitivity(
        state_a: str, state_b: str, oms_sequence: list[str], direction: str,
        mode_id: str, loading_channels: list[dict],
    ) -> dict:
        """Diff per-element QoT contribution between two snapshots (e.g. a nominal
        baseline vs. one with inject_degradation applied) for the same
        path/direction/mode/loading. Isolates which asset's OWN contribution
        changed — not the cumulative GSNR-after figure, which shifts at every
        element downstream of the real cause too. Read-only. rows sorted by
        |gsnr_contribution_delta_db| descending.

        state_a, state_b: snapshot ids. The answer is for the first channel in
        loading_channels whose mode is mode_id (fields as in compute_qot)."""
        try:
            model_a = snapshots.get(state_a)
            model_b = snapshots.get(state_b)
        except KeyError as exc:
            return {"error": "unknown or expired state id", "id": str(exc)}
        _check_channel(model_a, oms_sequence, direction, mode_id, loading_channels)
        res = _whatif_sensitivity(
            model_a, model_b, store=results,
            oms_sequence=tuple(oms_sequence), direction=Direction(direction),
            mode_id=mode_id, loading=_single_path_loading(loading_channels),
        )
        return _json_safe(sensitivity_result_dict(res))

    @tool
    def compute_restoration(service_id: str, avoid: dict | None = None) -> dict:
        """Enumerate recovery candidates for a service over survivors. `avoid` is
        {assets?: [...], srlgs?: [...], risk_groups?: [...]}, as in
        compute_paths. Failed assets are always avoided. `srlgs` matches static SRLG ids, `risk_groups`
        matches dynamic RiskGroup ids only (distinct namespaces).
        Read-only: returns typed candidates (full + degraded) with status
        solution/partial/no_solution. Every candidate here restores only the
        working leg (phase 1 -- get connectivity back fast); `protection_pending`
        in the result is True iff the service had a protection_path before the
        failure, signaling that re-protecting it is a separate, deliberate phase 2
        (route_service(protected=True) + reroute_service(which="protection")), not
        something this call does automatically. Does not mutate or commit anything."""
        model = snapshots.current()
        _check_service(model, service_id)
        _check_rules(model, {"avoid": avoid})
        qot = make_adapter_evaluator(model, results, harvest_cache=harvest_cache)
        res = _compute_restoration(model, qot, service_id, avoid=avoid)
        return restoration_result_dict(res)

    @tool
    def validate_plan(
        plan: dict, basis: str = "physical", level: str = "link",
        dropped_tolerance_gbps: float = 0.0, baseline: str = "absolute",
    ) -> ValidationReportModel:
        """Try a plan on a copy of the network and list its violations, checked after
        EVERY step, not only at the end. The network itself is never changed.

        plan: {"ops": [...]}, the steps in order. Each step is one of:
          {"op": "provision_lightpath",
           "lightpath": {"id", "oms_sequence", "mode_id", "center_freq_hz"},
           "ip_link": {"id", "a_router", "z_router"}}            (ip_link is optional)
          {"op": "teardown_lightpath", "lightpath_id"}
          {"op": "set_modulation_format", "lightpath_id", "mode_id"}
          {"op": "reroute_service", "service_id", "ip_path": [IP link ids],
           "which": "working" or "protection"}                   (default "working")
        An empty list checks the network as it is. An unknown key gives invalid_plan.

        Violations: mode_infeasible, spectrum_clash, ip_link_overload, dropped_traffic
        (also a service without any path), disjointness_collapse,
        protection_not_viable, protection_oversubscribed (more protection reserved on a
        link than it has room for), and invalid_plan (malformed, unknown name or
        duplicate id). `state_index` is the step after which it was seen; `transient`
        means it is gone by the end of the plan, but it still fails the plan.
        baseline="standing" lists problems from before the plan under `pre_existing`
        and does not fail on them, also if the plan makes them smaller. Signal quality is computed for settled states, not
        for the moment of switching."""
        try:
            _check_basis_and_level(basis, level)
            _check("baseline", [baseline], _BASELINES)
            report = _validate_plan(
                snapshots.current(), _plan_from_dict(plan), store=results,
                basis=basis, level=level, dropped_tolerance_gbps=dropped_tolerance_gbps,
                baseline=baseline)
        except Exception as exc:
            return _invalid_plan_report(exc)
        return validation_report_dict(report)

    @tool
    def provision_lightpath(lightpath: dict, ip_link: dict | None = None,
                            live: bool = False) -> dict:
        """Light a new lightpath and optionally bring up an IP link on it.

        lightpath: {"id", "oms_sequence": [OMS ids in order], "mode_id",
        "center_freq_hz"}. ip_link: {"id", "a_router", "z_router"}.

        Refused, changing nothing:
        - {"error": "off_grid_frequency"}: not a channel of the grid (100 GHz apart,
          191.4 to 196.1 THz);
        - {"error": "spectrum_clash"}: the channel is already used on an OMS of the path,
          also by a lightpath that goes the other way;
        - a validation report with `ok` false: an unknown or duplicate name, or new harm
          to something else, such as another lightpath losing its last margin to the new
          channel. `violations` lists what the change would cause, `pre_existing` the
          problems from before it, which never refuse.

        The new lightpath itself may be infeasible: its link then has capacity 0. That
        is reported in `mode_feasible` and `warnings`, not refused.

        live=True carries the change out in the real network too, where snapshot_restore does
        not undo it; the answer still describes the model. Refused, changing neither:
        {"error": "real_network_refused", "reason"} if the real network cannot do it, such as
        a channel that is in use there, and {"error": "no_real_network"} if the server has none.

        Changes the current network: call snapshot_create first, and snapshot_restore to undo."""
        check_live(live)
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
        change(model, op, live)
        return {"lightpath_id": op.lightpath.id,
                "ip_link_id": op.ip_link.id if op.ip_link else None,
                **_recompute_and_report_qot(model, results, op.lightpath.id)}

    @tool
    def teardown_lightpath(lightpath_id: str, live: bool = False) -> dict:
        """Tear down a lightpath and every IP link on it.

        `affected_services` lists the services routed over it just before, as
        [{service_id, demand_gbps, legs}], legs being "working" and/or "protection".
        Losing the traffic it carried never refuses the call.

        Refused, changing nothing, with a validation report (`ok` false, and
        `affected_services`) if the id is unknown or the teardown would do new harm to
        something else: take away the protection path of a service, or overload another IP
        link with the traffic that moves there. `violations` lists what the change would
        cause, `pre_existing` the problems from before it, which never refuse.

        live=True carries the change out in the real network too, where snapshot_restore does
        not undo it; the answer still describes the model. Refused, changing neither:
        {"error": "real_network_refused", "reason"} if the real network cannot do it, such as
        a channel that is in use there, and {"error": "no_real_network"} if the server has none.

        Changes the current network: call snapshot_create first, and snapshot_restore to undo."""
        check_live(live)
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
        change(model, op, live)
        _recompute_if_possible(model, results)  # the neighbours lost an interferer
        return {"torn_down": lightpath_id, "affected_services": affected_services}

    @tool
    def set_modulation_format(lightpath_id: str, mode_id: str, live: bool = False) -> dict:
        """Change a lightpath's transceiver mode. The capacity of its IP link follows
        the mode, and is 0 if the signal is too weak for it.

        Never refused, only reported in `mode_feasible` and `warnings`: the new mode
        does not work on this lightpath, or its own traffic is dropped. An overload of
        its own IP link is not refused either; see simulate_ip_routing.

        Refused, changing nothing, with a validation report (`ok` false) if a name is
        unknown or the change would do new harm to something else: overload another IP
        link, leave a protection path unable to carry its service, or take capacity that
        services have reserved for protection, also on this lightpath's own link.
        `violations` lists what the change would cause, `pre_existing` the problems
        from before it, which never refuse.

        live=True carries the change out in the real network too, where snapshot_restore does
        not undo it; the answer still describes the model. Refused, changing neither:
        {"error": "real_network_refused", "reason"} if the real network cannot do it, such as
        a channel that is in use there, and {"error": "no_real_network"} if the server has none.

        Changes the current network: call snapshot_create first, and snapshot_restore to undo."""
        check_live(live)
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
        change(model, op, live)
        return {"lightpath_id": lightpath_id, "mode_id": mode_id,
                **_recompute_and_report_qot(model, results, lightpath_id)}

    @tool
    def commit_plan(
        plan: dict, dry_run: bool = True, confirm: bool = False,
        basis: str = "physical", level: str = "link",
        dropped_tolerance_gbps: float = 0.0, baseline: str = "absolute",
    ) -> CommitResultModel:
        """Carry out a plan (same format as in validate_plan). Every call validates the
        plan first. By default (dry_run=True) nothing is changed and `diff` shows what
        would be. To change the network pass dry_run=False and confirm=True.

        `status`:
        - 'dry_run': nothing changed; `validation.ok` says whether the plan is valid
        - 'rejected': nothing changed, because of violations (in `validation`) or a
          plan that cannot be carried out (in `diff.error` or `validation`)
        - 'requires_approval': valid, but confirm=True is missing; nothing changed
        - 'committed'
        - 'committed_with_failures': some steps failed (in `failures`); call reconcile

        If the server has a real network, a confirmed plan is carried out there too, each
        step there first; snapshot_restore does not undo that. A step that either network
        refuses is in neither and is listed in `failures`.

        `intended_snapshot_id`, after a live commit, is the argument for reconcile.
        baseline="standing" lists problems from before the plan under `pre_existing`
        and does not fail on them."""
        try:
            _check_basis_and_level(basis, level)
            _check("baseline", [baseline], _BASELINES)
            parsed = _plan_from_dict(plan)
        except Exception as exc:
            return commit_result_dict(CommitResult(
                status="rejected", dry_run=dry_run, applied_ops=0, failed_ops=0,
                intended_snapshot_id=None, validation=None,
                diff={"error": _plan_error_message(exc)}))
        result = _commit_plan(
            snapshots, parsed, store_results=results, actuator=actuator,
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
        only), as in compute_paths. Failed assets are always avoided. protected=True returns a disjoint-pair menu (best_effort ->
        min-overlap PARTIAL). status 'partial' also means that every option carries only
        part of the demand. Read-only. weights: per-cost-term weights for the
        7-term objective scalar (e.g. {"transponders": 2.0}); not a per-demand
        priority."""
        model = snapshots.current()
        _check_service(model, service_id)
        _check_basis_and_level(basis, level)
        _check_rules(model, {"avoid": avoid})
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

    if real is None:
        return app

    @tool
    def measure_lightpaths(lightpath_ids: list[str] | None = None) -> list[dict] | dict:
        """Measure signals in the real network. All other tools compute on the model, which
        holds what the records say; the real network may differ from it. commit_plan, and
        the tools with a `live` argument, can change both.

        lightpath_ids: which lightpaths, in this order; without it, all of them.

        Returns per lightpath `lightpath_id`, its `mode_id`, `gsnr_db` (signal quality at the
        receiver in dB; null without light) and `working` (false: cut, or too weak for the
        mode). Both are null if there is no result. Read-only."""
        return [asdict(m) for m in real.measure(lightpath_ids)]

    @tool
    def get_real_status() -> dict:
        """What is visibly down in the real network. Read-only.

        Returns `failed_assets`; `down_lightpaths` (cut, or the signal too weak for the
        mode); `unread_lightpaths` (no result, so they may be up or down, but `routing`
        counts them as up); and `routing`, which has the fields of simulate_ip_routing, for
        the traffic in the real network."""
        status = real.status()
        return {"failed_assets": list(status.failed_assets),
                "down_lightpaths": list(status.down_lightpaths),
                "unread_lightpaths": list(status.unread_lightpaths),
                "routing": ip_routing_result_dict(status.routing)}

    @tool
    def sync_failures() -> dict:
        """Make the failed assets of the model those of the real network, as listed by
        get_real_status, so that routing and what-ifs avoid them.

        Returns `added` and `cleared` (failures the model got and lost) and `skipped`
        (failed in the real network, but the model has no such asset). Nothing else is
        passed on: a weak signal does not change the model.

        Changes the current network: call snapshot_create first, and snapshot_restore to undo."""
        done = _sync_failures(snapshots.current(), real, store=results)
        return {"added": list(done.added), "cleared": list(done.cleared),
                "skipped": list(done.skipped)}

    if not real_controls:
        return app

    @tool
    def real_set_extra_loss(extra_loss_db: dict[str, float]) -> dict:
        """Test control: not for the client that works on the network. Set hidden extra loss
        on fibers of the real network. It lowers the measured signals; neither the model nor
        get_real_status shows where it is.

        extra_loss_db: {fiber id: dB}. Each value is the total extra loss of that fiber, not
        a change, so repeating a call does nothing more; 0 takes the loss away; other fibers
        keep theirs. It also replaces the extra loss that the model's records already hold
        for the fiber, so to add to that, give the sum. From 0 to 40 dB; for a break use real_fail.

        Returns {"set": {fiber id: dB}}. Refused, changing nothing, if one entry is wrong:
        {"error": "bad_value", "names": [fiber ids], "detail"} for a value out of range."""
        try:
            real.set_extra_loss(extra_loss_db)
        except BadLoss as exc:
            return {"error": "bad_value", "names": list(exc.names), "detail": str(exc)}
        return {"set": extra_loss_db}

    @tool
    def real_fail(asset_ids: list[str]) -> dict:
        """Test control: not for the client that works on the network. Break assets of the
        real network. Every lightpath that needs one goes down, and get_real_status shows it;
        the model learns of it only through sync_failures.

        asset_ids: as in inject_failure. One unknown name refuses the call and changes
        nothing. Returns {"failed": [ids]}, a site as its ROADM."""
        return {"failed": list(real.fail(asset_ids))}

    @tool
    def real_repair(asset_ids: list[str]) -> dict:
        """Test control: not for the client that works on the network. Mend broken assets of
        the real network. Extra loss from real_set_extra_loss stays.

        asset_ids: as in inject_failure. One unknown name refuses the call and changes
        nothing. Returns {"repaired": [ids]}: those that were broken."""
        return {"repaired": list(real.repair(asset_ids))}

    return app


def main() -> None:
    """Run the server over stdio. --topology loads a topology file, --state adds an
    operating state built offline on top of it; with neither, the network is empty.
    --real adds a real network, which starts as a copy of that one plus the differences in
    its file."""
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
    parser.add_argument(
        "--real", type=str, default=None,
        help="Path to a JSON file (requires --topology); adds a real network next to the "
             "model, and tools to measure it. The file holds what is different there: "
             '{"extra_loss_db": {"<fiber>": dB}, "failed_assets": ["<asset>"], '
             '"design_margin_db": dB}. Every key may be left out',
    )
    parser.add_argument(
        "--real-controls", action="store_true",
        help="Add the tools that break and mend the real network (requires --real); not "
             "for a client that has to find out what is wrong",
    )
    args = parser.parse_args()
    if args.state and not args.topology:
        parser.error("--state requires --topology: the state file is a delta on "
                     "top of a topology, and is meaningless without one")
    if args.real and not args.topology:
        parser.error("--real requires --topology: the file is a delta on top of a network")
    if args.real_controls and not args.real:
        parser.error("--real-controls requires --real: without it there is nothing to control")

    model = real = None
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
    if args.real:
        try:
            real = load_real_network(model, args.real)
        except (OSError, StateFileError) as exc:  # StateFileError: names the file
            parser.error(f"cannot use {args.real}: {exc}")
    build_app(model=model, real=real, real_controls=args.real_controls).run()
