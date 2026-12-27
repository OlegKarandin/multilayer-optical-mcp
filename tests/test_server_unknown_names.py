"""A name the network does not have is answered with an error record, never with an
exception, and never as if it meant something harmless."""
import pytest

from multilayer_optical_mcp.server import build_app
from multilayer_optical_network.model.ip_assets import Service
from tests.conftest import LOWEST_MODE, call_tool, channel, current

QOT = {"oms_sequence": ["omsAB"], "direction": "forward", "mode_id": LOWEST_MODE,
       "loading_channels": [channel()]}
DEMAND = {"id": "d", "src": "A", "dst": "B", "demand_gbps": 10.0}


@pytest.fixture
def app(lit_triangle_app):
    n = current(lit_triangle_app)
    n.add_service(Service("svc", "rA", "rB", 10.0, working_path=("ip-lpAB",)))
    n.define_risk_group("rg", ("f_omsAB",))
    return lit_triangle_app


@pytest.mark.parametrize("tool, args, kind", [
    ("get_risk_group", {"rg_id": "typo"}, "risk group"),
    ("get_srlg_members", {"srlg_id": "typo"}, "SRLG"),
    ("get_exposure", {"service_id": "typo", "risk_group_id": "rg"}, "service"),
    ("get_exposure", {"service_id": "svc", "risk_group_id": "typo"}, "risk group"),
    ("get_affected_services", {"asset_id": "typo"}, "asset"),
    ("route_service", {"service_id": "typo"}, "service"),
    ("route_service", {"service_id": "svc", "basis": "typo"}, "basis"),
    ("compute_restoration", {"service_id": "typo"}, "service"),
    ("reroute_service", {"service_id": "typo", "ip_path": ["ip-lpAB"]}, "service"),
    ("reroute_service", {"service_id": "svc", "ip_path": ["typo"]}, "IP link"),
    ("reroute_service", {"service_id": "svc", "ip_path": ["ip-lpAB"], "which": "typo"}, "which"),
    ("inject_degradation", {"asset_id": "typo", "nf_delta": 1.0}, "amplifier"),
    ("inject_degradation", {"asset_id": "pre_omsAB", "loss_delta": 1.0}, "fiber"),
    ("inject_failure", {"asset_ids": ["f_omsAB", "typo"]}, "asset"),
    ("compute_paths", {"src": "typo", "dst": "B"}, "site"),
    ("compute_disjoint_paths", {"src": "A", "dst": "typo"}, "site"),
    ("compute_disjoint_paths", {"src": "A", "dst": "B", "level": "typo"}, "level"),
    ("check_disjointness", {"path_a": ["typo"], "path_b": ["omsAB"]}, "OMS"),
    ("check_disjointness", {"path_a": ["omsAB"], "path_b": ["omsAB"], "level": "typo"}, "level"),
    ("check_spectrum_feasibility", {"path": ["typo"], "center_freq_hz": 193.4e12}, "OMS"),
    ("solve_rsa", {"demands": [{**DEMAND, "dst": "typo"}]}, "site"),
    ("solve_allocation", {"demands": [{**DEMAND, "src": "typo"}], "spare_inventory": {}}, "site"),
    ("compute_qot", {**QOT, "oms_sequence": ["typo"]}, "OMS"),
    ("compute_qot", {**QOT, "mode_id": "typo"}, "mode"),
    ("compute_qot", {**QOT, "direction": "typo"}, "direction"),
    ("compute_qot", {**QOT, "loading_channels": [channel(), channel(193.6e12, "typo")]}, "mode"),
    ("recompute_qot_under_loading", {"loading_channels": [channel(mode="typo")]}, "mode"),
])
def test_an_unknown_name_gets_an_error_record(app, tool, args, kind):
    before = call_tool(app, "snapshot_create")["id"]
    out = call_tool(app, tool, **args)
    assert out["error"] == "unknown_name"
    assert out["kind"] == kind
    assert out["names"] == ["pre_omsAB" if kind == "fiber" else "typo"]
    after = call_tool(app, "snapshot_create")["id"]
    diff = call_tool(app, "snapshot_diff", a_id=before, b_id=after)
    assert not any(names for change in diff.values() for names in change.values())


@pytest.mark.parametrize("tool, args, kind", [
    ("measure_lightpaths", {"lightpath_ids": ["lpAB", "typo"]}, "lightpath"),
    ("real_set_extra_loss", {"extra_loss_db": {"f_omsAB": 3.0, "typo": 3.0}}, "fiber"),
    ("real_fail", {"asset_ids": ["f_omsAB", "typo"]}, "asset"),
    ("real_repair", {"asset_ids": ["f_omsAC", "typo"]}, "asset"),
])
def test_an_unknown_name_changes_nothing_in_the_real_network(real_app, tool, args, kind):
    call_tool(real_app, "real_fail", asset_ids=["f_omsAC"])
    before = [call_tool(real_app, t) for t in ("measure_lightpaths", "get_real_status")]
    assert call_tool(real_app, tool, **args) == {
        "error": "unknown_name", "kind": kind, "names": ["typo"]}
    assert before == [call_tool(real_app, t) for t in ("measure_lightpaths", "get_real_status")]


def test_whatif_sensitivity_checks_its_names(app):
    snap = call_tool(app, "snapshot_create")["id"]
    out = call_tool(app, "whatif_sensitivity", state_a=snap, state_b=snap,
                    **{**QOT, "oms_sequence": ["typo"]})
    assert out == {"error": "unknown_name", "kind": "OMS", "names": ["typo"]}


@pytest.mark.parametrize("avoid", [{"asset": ["f_omsAB"]}, {"risk_groups": ["typo"]}])
def test_an_avoid_that_cannot_be_read_gets_an_error_record(app, avoid):
    rules = {"constraints": {"avoid": avoid}}
    for tool, args in (
        ("compute_paths", {"src": "A", "dst": "B", **rules}),
        ("compute_disjoint_paths", {"src": "A", "dst": "B", **rules}),
        ("route_service", {"service_id": "svc", "avoid": avoid}),
        ("compute_restoration", {"service_id": "svc", "avoid": avoid}),
        ("solve_rsa", {"demands": [{**DEMAND, **rules}]}),
        ("solve_allocation", {"demands": [{**DEMAND, **rules}], "spare_inventory": {}}),
    ):
        out = call_tool(app, tool, **args)
        assert out["error"] == "invalid_constraints", tool
        assert next(iter(avoid.values()))[0] in out["detail"] or "asset" in out["detail"]


@pytest.mark.parametrize("argument", ["basis", "level", "baseline"])
def test_a_plan_call_names_an_unknown_option(app, argument):
    """These two tools promise a report, so the record is inside it."""
    args = {"plan": {"ops": []}, argument: "typo"}
    report = call_tool(app, "validate_plan", **args)
    assert report["ok"] is False
    assert report["violations"][0]["message"] == f"unknown {argument}: ['typo']"
    commit = call_tool(app, "commit_plan", **args)
    assert commit["status"] == "rejected"
    assert commit["diff"]["error"] == f"unknown {argument}: ['typo']"


def test_names_that_exist_are_not_refused(app):
    """A site may be failed by its name, and an asset of any layer looked up."""
    for asset in ("f_omsAB", "pre_omsAB", "roadm_A", "omsAB", "lpAB", "ip-lpAB"):
        assert call_tool(app, "get_affected_services", asset_id=asset)["services"] == ["svc"]
    assert "error" not in call_tool(app, "inject_failure", asset_ids=["C"])


def test_a_bug_is_not_reported_as_an_unknown_name(app, monkeypatch):
    from multilayer_optical_mcp import server

    def boom(*args, **kwargs):
        raise KeyError("internal")
    monkeypatch.setattr(server, "_route_service", boom)
    with pytest.raises(KeyError, match="internal"):
        call_tool(app, "route_service", service_id="svc")


def test_the_output_schema_of_srlg_members_allows_the_error_record():
    schema = build_app()._tool_manager._tools["get_srlg_members"].output_schema
    assert "object" in str(schema["properties"]["result"])


def test_clients_are_told_about_the_error_record():
    assert "unknown_name" in build_app().instructions
