"""The tools that change the network (provision, teardown, set mode) and the
validate, commit and reconcile tools. reroute_service is in test_server_ip_layer.py."""
import json
from dataclasses import replace

import pytest

from multilayer_optical_mcp import server
from multilayer_optical_mcp.server import build_app
from multilayer_optical_network.data import reference_state
from multilayer_optical_network.model.assets import Lightpath
from multilayer_optical_network.model.ip_assets import Service
from multilayer_optical_network.model.qot import QoTState
from multilayer_optical_network.model.spectrum import SpectrumGrid
from tests.conftest import FREQ, HIGHEST_MODE, LOWEST_MODE, call_tool, current, light, provision

INTERNAL_ERROR = "unexpected internal error"


def _lightpath_ids(app):
    return {lp.id for lp in current(app).list_lightpaths()}


# ---------------------------------------------------------- provision_lightpath

def test_provision_lights_the_lightpath_and_reports_its_qot(span_app):
    out = provision(span_app, "lp1")
    assert out["lightpath_id"] == "lp1"
    assert out["ip_link_id"] == "ip-lp1"
    assert out["mode_feasible"] is True
    assert out["warnings"] == []
    n = current(span_app)
    assert n.get_qot_state("lp1").margin_db == out["margin_db"]
    assert n.get_ip_link("ip-lp1").lightpath_id == "lp1"


def test_provision_rejects_a_spectrum_clash(span_app):
    light(span_app, "lp1")
    out = provision(span_app, "lp2")
    assert out["error"] == "spectrum_clash"
    assert out["oms_clashes"] == [{"oms_id": "omsAB", "lightpaths": ["lp1"]}]
    assert _lightpath_ids(span_app) == {"lp1"}


def test_provision_rejects_a_clash_with_the_other_direction(span_app):
    """lp1 is two signals, one each way, so it also lights the line back."""
    light(span_app, "lp1")
    out = provision(span_app, "lp2", oms=("omsAB_rev",), ends=("rB", "rA"))
    assert out["error"] == "spectrum_clash"
    assert out["oms_clashes"] == [{"oms_id": "omsAB_rev", "lightpaths": ["lp1"]}]
    assert _lightpath_ids(span_app) == {"lp1"}


@pytest.mark.parametrize("freq", [210e12, FREQ + 30e9], ids=["out of band", "between channels"])
def test_an_off_grid_frequency_is_a_typed_error(span_app, freq):
    out = provision(span_app, "lp1", freq=freq)
    assert out["error"] == "off_grid_frequency"
    assert out["center_freq_hz"] == freq
    assert "detail" in out
    assert _lightpath_ids(span_app) == set()
    assert call_tool(span_app, "check_spectrum_feasibility", path=["omsAB"],
                     center_freq_hz=freq) == out


def test_every_grid_frequency_is_accepted_despite_rounding(span_app):
    grid = SpectrumGrid.default()
    state = json.loads(reference_state("german_17").read_text(encoding="utf-8"))
    freqs = {lp["center_freq_hz"] for lp in state["lightpaths"]}
    for slot in range(grid.num_slots):
        freqs |= {grid.freq(slot), (191.4 + slot * 0.1) * 1e12}  # THz, off by a fraction of a Hz
    for freq in freqs:
        assert call_tool(span_app, "check_spectrum_feasibility", path=["omsAB"],
                         center_freq_hz=freq) == {"feasible": True, "clashes": []}


def test_provision_warns_when_the_margin_is_negative(span_app):
    """An infeasible lightpath is allowed, with a warning that says what it costs."""
    current(span_app).apply_loss_delta("f_omsAB", 25.0)
    out = provision(span_app, "lp1", mode=LOWEST_MODE)
    assert out["mode_feasible"] is False
    assert out["margin_db"] < 0
    [warning] = out["warnings"]
    for part in ("lp1", "ip-lp1", "capacity 0 Gbps"):
        assert part in warning


# ----------------------------------------------------------- teardown_lightpath

def test_teardown_removes_the_lightpath(span_app):
    light(span_app, "lp1")
    out = call_tool(span_app, "teardown_lightpath", lightpath_id="lp1")
    assert out == {"torn_down": "lp1", "affected_services": []}
    assert _lightpath_ids(span_app) == set()


def test_teardown_leaves_the_neighbours_with_qot(span_app):
    light(span_app, "lp1")
    light(span_app, "lp2", freq=FREQ + 100e9)
    light(span_app, "lp3", freq=FREQ + 200e9)
    n = current(span_app)
    before = n.get_qot_state("lp1").gsnr_db
    call_tool(span_app, "teardown_lightpath", lightpath_id="lp2")
    assert n.get_qot_state("lp1").gsnr_db > before  # one interferer fewer
    links = call_tool(span_app, "get_ip_topology")["ip_links"]
    assert [link["capacity_gbps"] for link in links] == [300.0, 300.0]


def test_teardown_reports_the_traffic_it_drops_and_does_not_refuse(span_app):
    light(span_app, "lp1")
    current(span_app).add_service(
        Service("svc1", "rA", "rB", 123.0, working_path=("ip-lp1",)))
    out = call_tool(span_app, "teardown_lightpath", lightpath_id="lp1")
    assert out == {"torn_down": "lp1", "affected_services": [
        {"service_id": "svc1", "demand_gbps": 123.0, "legs": ["working"]}]}
    assert _lightpath_ids(span_app) == set()


def test_teardown_refuses_to_remove_a_protection_path(span_app):
    light(span_app, "lp1")
    light(span_app, "lp2", freq=193.5e12)
    current(span_app).add_service(
        Service("svc1", "rA", "rB", 10.0,
                working_path=("ip-lp1",), protection_path=("ip-lp2",)))
    out = call_tool(span_app, "teardown_lightpath", lightpath_id="lp2")
    assert out["ok"] is False
    assert "protection_not_viable" in {v["type"] for v in out["violations"]}
    assert out["affected_services"] == [
        {"service_id": "svc1", "demand_gbps": 10.0, "legs": ["protection"]}]
    assert _lightpath_ids(span_app) == {"lp1", "lp2"}


# -------------------------------------------------------- set_modulation_format

def test_set_modulation_format_changes_the_mode_and_recomputes_qot(span_app):
    light(span_app, "lp1", mode=LOWEST_MODE)
    out = call_tool(span_app, "set_modulation_format", lightpath_id="lp1", mode_id=HIGHEST_MODE)
    assert out["mode_id"] == HIGHEST_MODE
    assert out["mode_feasible"] is True
    assert out["warnings"] == []
    n = current(span_app)
    assert n.get_lightpath("lp1").mode_id == HIGHEST_MODE
    assert n.get_qot_state("lp1").margin_db == out["margin_db"]


def test_set_modulation_format_may_overload_its_own_link(span_app):
    """Less capacity on its own link is what a downshift means, so it does not refuse."""
    light(span_app, "lp1", mode=HIGHEST_MODE)
    current(span_app).add_service(
        Service("svc1", "rA", "rB", 350.0, working_path=("ip-lp1",)))
    out = call_tool(span_app, "set_modulation_format", lightpath_id="lp1", mode_id=LOWEST_MODE)
    assert out["mode_id"] == LOWEST_MODE
    assert current(span_app).get_lightpath("lp1").mode_id == LOWEST_MODE


# ------------------- what refuses a single change: new harm to something else

SINGLE_CHANGES = {
    "provision_lightpath": {"lightpath": {"id": "lpNew", "oms_sequence": ["omsAB"],
                                          "mode_id": LOWEST_MODE, "center_freq_hz": 193.6e12}},
    "set_modulation_format": {"lightpath_id": "lpAB", "mode_id": HIGHEST_MODE},
    "teardown_lightpath": {"lightpath_id": "lpAB"},
}


def _types(violations):
    return {(v["type"], v["asset_id"]) for v in violations}


def _leave_margin(app, lp_id, margin_db):
    """Leave lp_id this much margin, by raising the network's design margin."""
    n = current(app)
    st = n.get_qot_state(lp_id)
    n.design_margin_db += st.margin_db - margin_db
    n.set_qot_state(lp_id, replace(st, margin_db=margin_db))


@pytest.mark.parametrize("tool", SINGLE_CHANGES)
def test_older_damage_elsewhere_does_not_refuse_a_change(lit_triangle_app, tool):
    app = lit_triangle_app
    light(app, "lpAB2", freq=193.8e12)
    n = current(app)
    n.add_service(Service("down", "rA", "rC", 10.0, working_path=("ip-lpAC",)))
    n.add_service(Service("unprotected", "rA", "rB", 10.0, working_path=("ip-lpAB2",),
                          protection_path=("ip-lpAC", "ip-lpCB")))
    call_tool(app, "inject_failure", asset_ids=["f_omsAC"])
    assert "ok" not in call_tool(app, tool, **SINGLE_CHANGES[tool])


def test_a_change_that_takes_down_a_neighbour_is_refused(lit_triangle_app):
    """The new channel's interference costs lpAB its last margin. The report keeps
    the older damage apart."""
    app = lit_triangle_app
    light(app, "lpAB2", freq=193.8e12)  # GNPy needs two carriers: without it lpAB has a stand-in
    current(app).add_service(Service("svcAB", "rA", "rB", 10.0, working_path=("ip-lpAB",)))
    current(app).add_service(Service("svcAC", "rA", "rC", 10.0, working_path=("ip-lpAC",)))
    call_tool(app, "inject_failure", asset_ids=["f_omsAC"])
    _leave_margin(app, "lpAB", 1e-5)
    out = provision(app, "lpNew", freq=FREQ + 300e9)
    assert out["ok"] is False
    assert {("mode_infeasible", "lpAB"), ("dropped_traffic", "svcAB")} <= _types(out["violations"])
    assert _types(out["pre_existing"]) == {("mode_infeasible", "lpAC"), ("dropped_traffic", "svcAC")}
    assert "lpNew" not in _lightpath_ids(app)


def test_an_already_dead_neighbour_does_not_refuse_a_change(span_app):
    """Its margin falls further, but it carries nothing either way."""
    light(span_app, "lp1")
    _leave_margin(span_app, "lp1", -1.0)
    assert provision(span_app, "lp2", freq=FREQ + 300e9)["lightpath_id"] == "lp2"


def test_set_modulation_format_may_drop_its_own_traffic(span_app):
    light(span_app, "lp1", mode=LOWEST_MODE)
    current(span_app).add_service(
        Service("svc1", "rA", "rB", 10.0, working_path=("ip-lp1",)))
    _leave_margin(span_app, "lp1", 1.0)
    out = call_tool(span_app, "set_modulation_format", lightpath_id="lp1", mode_id=HIGHEST_MODE)
    assert out["mode_feasible"] is False
    routing = call_tool(span_app, "simulate_ip_routing")
    assert [s["service_id"] for s in routing["dropped"]["services"]] == ["svc1"]


def _share_lp1(app):
    """150G works on lp1 and 200G is protected on it: more than the lowest mode carries."""
    light(app, "lp1", mode=HIGHEST_MODE)
    light(app, "lp2", freq=193.8e12)
    n = current(app)
    n.add_service(Service("works", "rA", "rB", 150.0, working_path=("ip-lp1",)))
    n.add_service(Service("protected", "rA", "rB", 200.0, working_path=("ip-lp2",),
                          protection_path=("ip-lp1",)))
    return {"lightpath_id": "lp1", "mode_id": LOWEST_MODE}


def test_a_downshift_may_not_take_reserved_protection_capacity(span_app):
    """Unlike plain overload, this counts on its own link too: it harms the service
    that reserved the capacity."""
    out = call_tool(span_app, "set_modulation_format", **_share_lp1(span_app))
    assert _types(out["violations"]) == {("protection_oversubscribed", "ip-lp1")}


def test_a_downshift_may_revive_a_link_that_stays_too_small(span_app):
    """Some capacity is better than the none it had, so a repair is not refused."""
    downshift = _share_lp1(span_app)
    _leave_margin(span_app, "lp1", -1.0)
    out = call_tool(span_app, "set_modulation_format", **downshift)
    assert out["mode_feasible"] is True


def test_making_an_older_overload_worse_is_refused(lit_triangle_app):
    n = current(lit_triangle_app)
    n.add_service(Service("big", "rA", "rC", 350.0, working_path=("ip-lpAC",)))
    n.add_service(Service("svc", "rA", "rB", 100.0, working_path=("ip-lpAB",),
                          protection_path=("ip-lpAC", "ip-lpCB")))
    out = call_tool(lit_triangle_app, "teardown_lightpath", lightpath_id="lpAB")
    [worse] = out["violations"]
    assert (worse["type"], worse["asset_id"]) == ("ip_link_overload", "ip-lpAC")
    assert worse["offload_gbps"] == 150.0  # 50 before


def test_a_new_overload_does_not_hide_behind_an_older_one_the_other_way(lit_triangle_app):
    """ip-lpAC is 100G over from A to C. Without lpAB, svc moves there from C to A: 50G
    over, less than the old overload, but new."""
    app = lit_triangle_app
    for lp in ("lpAB", "lpCB"):
        call_tool(app, "set_modulation_format", lightpath_id=lp, mode_id=HIGHEST_MODE)
    n = current(app)
    n.add_service(Service("big", "rA", "rC", 400.0, working_path=("ip-lpAC",)))
    n.add_service(Service("svc", "rB", "rA", 350.0, working_path=("ip-lpAB",),
                          protection_path=("ip-lpCB", "ip-lpAC")))
    out = call_tool(app, "teardown_lightpath", lightpath_id="lpAB")
    [new] = [v for v in out["violations"] if v["type"] == "ip_link_overload"]
    assert (new["asset_id"], new["from_router"], new["offload_gbps"]) == ("ip-lpAC", "rC", 50.0)


def test_a_standing_spectrum_clash_can_be_torn_down(lit_triangle_app):
    """The damage elsewhere is older than the change, although a clash stood beside it."""
    app = lit_triangle_app
    current(app).add_service(Service("unprotected", "rA", "rB", 10.0, working_path=("ip-lpAB",),
                                     protection_path=("ip-lpAC", "ip-lpCB")))
    current(app).add_lightpath(Lightpath("clash", ("omsAB",), LOWEST_MODE, FREQ))
    call_tool(app, "inject_failure", asset_ids=["f_omsAC"])
    assert call_tool(app, "teardown_lightpath", lightpath_id="clash")["torn_down"] == "clash"


# ------------------------------------------- validate_plan, commit_plan, reconcile

PROVISION_PLAN = {"ops": [
    {"op": "provision_lightpath",
     "lightpath": {"id": "lpX", "oms_sequence": ["omsAB"], "mode_id": LOWEST_MODE,
                   "center_freq_hz": FREQ},
     "ip_link": {"id": "ipX", "a_router": "rA", "z_router": "rB"}}]}


def test_validate_plan_standing_baseline_sets_aside_existing_damage(span_app):
    light(span_app, "lp1")
    light(span_app, "lp2", freq=193.5e12)
    n = current(span_app)
    n.set_qot_state("lp2", QoTState(gsnr_db=0.0, osnr_db=0.0, margin_db=float("-inf")))
    n.add_service(Service("svc1", "rA", "rB", 10.0,
                          working_path=("ip-lp1",), protection_path=("ip-lp2",)))

    assert call_tool(span_app, "validate_plan", plan={"ops": []})["ok"] is False

    out = call_tool(span_app, "validate_plan", plan={"ops": []}, baseline="standing")
    assert out["ok"] is True
    assert "protection_not_viable" in {v["type"] for v in out["pre_existing"]}


def test_commit_dry_run_reports_the_diff_without_mutating(span_app):
    out = call_tool(span_app, "commit_plan", plan=PROVISION_PLAN, dry_run=True)
    assert out["status"] == "dry_run"
    assert out["diff"]["lightpaths"]["added"] == ["lpX"]
    assert _lightpath_ids(span_app) == set()


def test_commit_live_requires_confirm_then_reconciles(span_app):
    pending = call_tool(span_app, "commit_plan", plan=PROVISION_PLAN, dry_run=False)
    assert pending["status"] == "requires_approval"
    assert _lightpath_ids(span_app) == set()

    done = call_tool(span_app, "commit_plan", plan=PROVISION_PLAN, dry_run=False, confirm=True)
    assert done["status"] == "committed"
    assert _lightpath_ids(span_app) == {"lpX"}

    drift = call_tool(span_app, "reconcile", intended_snapshot_id=done["intended_snapshot_id"])
    assert drift["in_sync"] is True
    assert drift["drift"] == []


def test_a_malformed_plan_is_a_typed_result_not_an_exception(span_app):
    plan = {"ops": [{"op": "provision_lightpath", "lightpath": {"id": "lpX"}}]}
    report = call_tool(span_app, "validate_plan", plan=plan)
    assert report["ok"] is False
    [violation] = report["violations"]
    assert violation["type"] == "invalid_plan"
    assert "missing key" in violation["message"]
    assert INTERNAL_ERROR not in violation["message"]

    commit = call_tool(span_app, "commit_plan", plan=plan)
    assert commit["status"] == "rejected"
    assert commit["diff"]["error"] == violation["message"]


@pytest.mark.parametrize("plan", [
    {"operations": [{"op": "teardown_lightpath", "lightpath_id": "lp1"}]},
    {"ops": [{"op": "reroute_service", "service_id": "s", "ip_path": [], "wich": "protection"}]},
])
def test_a_misspelt_key_in_a_plan_is_not_ignored(span_app, plan):
    [violation] = call_tool(span_app, "validate_plan", plan=plan)["violations"]
    assert violation["type"] == "invalid_plan"
    assert INTERNAL_ERROR not in violation["message"]
    assert call_tool(span_app, "commit_plan", plan=plan, dry_run=False,
                     confirm=True)["status"] == "rejected"


def test_an_internal_error_is_not_blamed_on_the_plan(span_app, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(server, "_validate_plan", boom)
    for report in (call_tool(span_app, "validate_plan", plan=PROVISION_PLAN),
                   provision(span_app, "lp1")):
        assert report["ok"] is False
        [violation] = report["violations"]
        assert violation["type"] == "invalid_plan"
        assert violation["message"].startswith(INTERNAL_ERROR)

    monkeypatch.setattr(server, "_plan_from_dict", boom)
    commit = call_tool(span_app, "commit_plan", plan=PROVISION_PLAN)
    assert commit["status"] == "rejected"
    assert commit["diff"]["error"].startswith(INTERNAL_ERROR)


@pytest.mark.parametrize("tool", ["validate_plan", "commit_plan"])
def test_the_output_schema_describes_every_violation(tool):
    """Clients see the violation fields before any call, including that a
    non-finite margin arrives as a string."""
    schema = build_app()._tool_manager._tools[tool].output_schema
    assert {
        "ModeInfeasibleViolation", "SpectrumClashViolation", "IpLinkOverloadViolation",
        "DroppedTrafficViolation", "DisjointnessCollapseViolation",
        "ProtectionNotViableViolation", "ProtectionOversubscribedViolation",
        "InvalidPlanViolation",
    } <= set(schema["$defs"])
    margin = schema["$defs"]["ModeInfeasibleViolation"]["properties"]["margin_db"]
    assert margin["anyOf"] == [
        {"type": "number"},
        {"type": "string", "enum": ["Infinity", "-Infinity", "NaN"]},
    ]
