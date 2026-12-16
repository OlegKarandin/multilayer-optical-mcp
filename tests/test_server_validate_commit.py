"""The tools that change the network (provision, teardown, set mode) and the
validate, commit and reconcile tools. reroute_service is in test_server_ip_layer.py."""
import pytest

from multilayer_optical_mcp import server
from multilayer_optical_mcp.server import build_app
from multilayer_optical_network.model.ip_assets import Service
from multilayer_optical_network.model.qot import QoTState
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


def test_provision_rejects_an_off_grid_frequency(span_app):
    out = provision(span_app, "lp1", freq=210e12)
    assert out["error"] == "off_grid_frequency"
    assert out["center_freq_hz"] == 210e12
    assert "detail" in out
    assert _lightpath_ids(span_app) == set()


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
