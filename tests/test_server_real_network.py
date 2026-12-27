"""The real network next to the model: reading it, telling the model what failed."""
import pytest

from multilayer_optical_mcp.server import build_app
from multilayer_optical_network.gnpy_adapter import adapter
from multilayer_optical_network.model.ip_assets import Service
from multilayer_optical_network.model.real_network import RealNetwork
from tests.conftest import HIGHEST_MODE, LOWEST_MODE, call_tool, current

REAL_READS = {"measure_lightpaths", "get_real_status", "sync_failures"}


def tool_names(app):
    return set(app._tool_manager._tools)


def readings(app):
    return {m["lightpath_id"]: m["gsnr_db"] for m in call_tool(app, "measure_lightpaths")}


# ------------------------------------------------------------------ which tools exist

def test_without_a_real_network_no_new_tool_exists(lit_triangle_app):
    names = tool_names(lit_triangle_app)
    assert not names & REAL_READS and not [n for n in names if n.startswith("real_")]


def test_controls_need_their_own_switch(lit_triangle_app):
    model = current(lit_triangle_app)
    names = tool_names(build_app(model=model, real=RealNetwork(model)))
    assert names - tool_names(lit_triangle_app) == REAL_READS


def test_controls_without_a_real_network_are_refused():
    with pytest.raises(ValueError, match="real"):
        build_app(real_controls=True)


# ------------------------------------------------------------------ reading

def test_a_reading_has_exactly_these_fields(real_app):
    healthy = current(real_app).get_qot_state("lpAB").gsnr_db
    assert call_tool(real_app, "measure_lightpaths", lightpath_ids=["lpAB"]) == [
        {"lightpath_id": "lpAB", "mode_id": LOWEST_MODE, "gsnr_db": healthy, "working": True}]


def test_without_names_everything_is_measured(real_app):
    assert set(readings(real_app)) == {"lpAB", "lpAC", "lpCB"}


def test_measuring_an_unknown_lightpath(real_app):
    assert call_tool(real_app, "measure_lightpaths", lightpath_ids=["lpAB", "typo"]) == {
        "error": "unknown_name", "kind": "lightpath", "names": ["typo"]}


def test_the_output_schema_of_a_measurement_allows_the_error_record(real_app):
    schema = real_app._tool_manager._tools["measure_lightpaths"].output_schema
    assert "object" in str(schema["properties"]["result"])


def test_the_status_shows_a_cut_and_the_traffic_lost(lit_triangle_app):
    model = current(lit_triangle_app)
    model.add_service(Service("svc", "rA", "rB", 10.0, working_path=("ip-lpAB",)))
    app = build_app(model=model, real=RealNetwork(model))
    app._real.fail(["f_omsAB"])
    status = call_tool(app, "get_real_status")
    routing = status.pop("routing")
    assert status == {"failed_assets": ["f_omsAB"], "down_lightpaths": ["lpAB"],
                      "unread_lightpaths": []}
    assert routing["dropped"]["down_links"] == ["ip-lpAB"]
    assert [d["service_id"] for d in routing["dropped"]["services"]] == ["svc"]
    assert not call_tool(app, "simulate_ip_routing")["dropped"]["services"]


def test_the_status_lists_what_could_not_be_computed(real_app, monkeypatch):
    def fails(**_):
        raise ValueError("math domain error")
    call_tool(real_app, "measure_lightpaths")       # the other two have a result by now
    real_app._real.set_extra_loss({"f_omsAB": 3.0})
    monkeypatch.setattr(adapter, "gated_qot", fails)
    assert call_tool(real_app, "get_real_status")["unread_lightpaths"] == ["lpAB"]


# ------------------------------------------------------------------ two separate networks

def test_going_back_to_a_saved_state_leaves_the_real_network(real_app):
    saved = call_tool(real_app, "snapshot_create")["id"]
    real_app._real.fail(["f_omsAB"])
    call_tool(real_app, "snapshot_restore", snapshot_id=saved)
    assert call_tool(real_app, "get_real_status")["failed_assets"] == ["f_omsAB"]


def test_sync_makes_the_model_avoid_the_cut(real_app):
    real_app._real.fail(["f_omsAB"])
    assert call_tool(real_app, "simulate_ip_routing")["dropped"]["down_links"] == []
    assert call_tool(real_app, "sync_failures") == {
        "added": ["f_omsAB"], "cleared": [], "skipped": []}
    assert call_tool(real_app, "simulate_ip_routing")["dropped"]["down_links"] == ["ip-lpAB"]
    real_app._real.repair(["f_omsAB"])
    assert call_tool(real_app, "sync_failures")["cleared"] == ["f_omsAB"]
    assert call_tool(real_app, "simulate_ip_routing")["dropped"]["down_links"] == []


# ------------------------------------------------------------------ controls

def test_the_controls_exist_with_their_switch(real_app):
    assert {n for n in tool_names(real_app) if n.startswith("real_")} == {
        "real_set_extra_loss", "real_fail", "real_repair"}


def test_extra_loss_lowers_the_reading_and_not_the_model(real_app):
    model_before = call_tool(real_app, "get_lightpaths")
    before = readings(real_app)
    assert call_tool(real_app, "real_set_extra_loss", extra_loss_db={"f_omsAB": 3.0}) == {
        "set": {"f_omsAB": 3.0}}
    after = readings(real_app)
    assert after["lpAB"] < before["lpAB"] - 0.1
    assert (after["lpAC"], after["lpCB"]) == (before["lpAC"], before["lpCB"])
    assert call_tool(real_app, "get_lightpaths") == model_before


def test_a_cut_and_its_repair(real_app):
    before = readings(real_app)
    assert call_tool(real_app, "real_fail", asset_ids=["f_omsAB"]) == {"failed": ["f_omsAB"]}
    assert readings(real_app)["lpAB"] is None
    assert call_tool(real_app, "real_repair", asset_ids=["f_omsAB", "f_omsAC"]) == {
        "repaired": ["f_omsAB"]}
    assert readings(real_app) == pytest.approx(before, abs=1e-9)


@pytest.mark.parametrize("loss", [
    -1.0, float("nan"), 40.1, pytest.param(10**400, id="huge")])
def test_a_bad_loss_changes_nothing(real_app, loss):
    before = readings(real_app)
    out = call_tool(real_app, "real_set_extra_loss",
                    extra_loss_db={"f_omsAC": 3.0, "f_omsAB": loss})
    assert (out["error"], out["names"]) == ("bad_value", ["f_omsAB"])
    assert "40 dB" in out["detail"]
    assert readings(real_app) == before


# ------------------------------------------------------------------ changes that reach it

NEW = {"lightpath": {"id": "lpNew", "oms_sequence": ["omsAB"], "mode_id": LOWEST_MODE,
                     "center_freq_hz": 193.5e12},
       "ip_link": {"id": "ip-lpNew", "a_router": "rA", "z_router": "rB"}}
AS_PLAN = {"ops": [{"op": "provision_lightpath", **NEW}]}


@pytest.fixture
def served_app(lit_triangle_app):
    """real_app with a service on lpAB and a spare IP link beside it."""
    call_tool(lit_triangle_app, "provision_lightpath", **NEW)
    model = current(lit_triangle_app)
    model.add_service(Service("svc", "rA", "rB", 10.0, working_path=("ip-lpAB",)))
    return build_app(model=model, real=RealNetwork(model), real_controls=True)


def in_model(app):
    return {lp["id"]: lp["mode_id"] for lp in call_tool(app, "get_lightpaths")}


def in_real(app):
    return {m["lightpath_id"]: m["mode_id"] for m in call_tool(app, "measure_lightpaths")}


def test_a_change_stays_in_the_model_unless_live(served_app):
    before = in_real(served_app)
    routing = call_tool(served_app, "get_real_status")["routing"]
    other = {**NEW["lightpath"], "id": "lpOther", "center_freq_hz": 193.6e12}
    assert "error" not in call_tool(served_app, "provision_lightpath", lightpath=other)
    call_tool(served_app, "set_modulation_format", lightpath_id="lpNew", mode_id=HIGHEST_MODE)
    call_tool(served_app, "reroute_service", service_id="svc", ip_path=["ip-lpNew"])
    assert "torn_down" in call_tool(served_app, "teardown_lightpath", lightpath_id="lpCB")
    assert in_model(served_app) != before
    assert in_real(served_app) == before
    assert call_tool(served_app, "get_real_status")["routing"] == routing


@pytest.mark.parametrize("tool, args", [
    ("provision_lightpath", {"lightpath": {**NEW["lightpath"], "id": "lpOther",
                                           "center_freq_hz": 193.6e12}}),
    ("teardown_lightpath", {"lightpath_id": "lpCB"}),
    ("set_modulation_format", {"lightpath_id": "lpNew", "mode_id": HIGHEST_MODE}),
    ("reroute_service", {"service_id": "svc", "ip_path": ["ip-lpNew"]}),
    ("reroute_service", {"service_id": "svc", "ip_path": ["ip-lpNew"], "which": "protection"}),
])
def test_a_live_change_is_in_both(served_app, tool, args):
    def state():
        return (in_model(served_app), in_real(served_app),
                call_tool(served_app, "simulate_ip_routing"),
                call_tool(served_app, "get_real_status")["routing"])
    before = state()
    out = call_tool(served_app, tool, **args, live=True)
    assert "error" not in out and out.get("ok") is not False
    after = state()
    assert after[0] == after[1] and after[2] == after[3]
    if args.get("which") == "protection":       # shows only once the working path is cut
        call_tool(served_app, "real_fail", asset_ids=["lpAB"])
        assert call_tool(served_app, "get_real_status")["routing"]["restored"] == ["svc"]
    else:
        assert after[1] != before[1] or after[3] != before[3]


@pytest.mark.parametrize("tool, args", [
    ("provision_lightpath", NEW),
    ("teardown_lightpath", {"lightpath_id": "lpCB"}),
    ("set_modulation_format", {"lightpath_id": "lpAB", "mode_id": HIGHEST_MODE}),
    ("reroute_service", {"service_id": "svc", "ip_path": ["ip-lpAC", "ip-lpCB"]}),
])
def test_live_without_a_real_network(lit_triangle_app, tool, args):
    model = current(lit_triangle_app)
    model.add_service(Service("svc", "rA", "rB", 10.0, working_path=("ip-lpAB",)))
    before = in_model(lit_triangle_app), call_tool(lit_triangle_app, "get_services")
    assert call_tool(lit_triangle_app, tool, **args, live=True) == {"error": "no_real_network"}
    assert (in_model(lit_triangle_app), call_tool(lit_triangle_app, "get_services")) == before


def test_a_confirmed_plan_is_in_both_and_a_dry_run_in_none(real_app):
    assert call_tool(real_app, "commit_plan", plan=AS_PLAN)["status"] == "dry_run"
    assert call_tool(real_app, "commit_plan", plan=AS_PLAN,
                     dry_run=False)["status"] == "requires_approval"
    assert "lpNew" not in in_model(real_app) and "lpNew" not in in_real(real_app)
    out = call_tool(real_app, "commit_plan", plan=AS_PLAN, dry_run=False, confirm=True)
    assert out["status"] == "committed"
    assert "lpNew" in in_model(real_app) and "lpNew" in in_real(real_app)


@pytest.fixture
def channel_taken_app(real_app):
    """The real network uses 193.5 THz on omsAB, for lpX; the model, taken back to a saved
    state, shows it as free."""
    saved = call_tool(real_app, "snapshot_create")["id"]
    lp_x = {**NEW["lightpath"], "id": "lpX"}
    assert "error" not in call_tool(real_app, "provision_lightpath", lightpath=lp_x, live=True)
    call_tool(real_app, "snapshot_restore", snapshot_id=saved)
    assert "lpX" in in_real(real_app) and "lpX" not in in_model(real_app)
    return real_app


def test_a_channel_in_use_only_in_the_real_network(channel_taken_app):
    app = channel_taken_app
    before = in_model(app), in_real(app), call_tool(app, "get_lightpaths")
    out = call_tool(app, "provision_lightpath", **NEW, live=True)
    assert out["error"] == "real_network_refused" and "193.5 THz" in out["reason"]
    assert (in_model(app), in_real(app), call_tool(app, "get_lightpaths")) == before


def test_a_plan_step_that_only_the_real_network_refuses_is_listed(channel_taken_app):
    app = channel_taken_app
    out = call_tool(app, "commit_plan", plan=AS_PLAN, dry_run=False, confirm=True)
    assert (out["status"], out["failed_ops"]) == ("committed_with_failures", 1)
    assert "193.5 THz" in out["failures"][0]["error"]
    assert "lpNew" not in in_model(app) and "lpNew" not in in_real(app)


def test_a_live_reroute_that_does_not_connect_raises_as_before(served_app):
    before = call_tool(served_app, "get_real_status")
    with pytest.raises(ValueError, match="does not connect"):
        call_tool(served_app, "reroute_service", service_id="svc", ip_path=["ip-lpAC"], live=True)
    assert call_tool(served_app, "get_real_status") == before


def test_slowing_down_live_is_not_refused_when_the_link_is_full(lit_triangle_app):
    call_tool(lit_triangle_app, "set_modulation_format", lightpath_id="lpAB",
              mode_id=HIGHEST_MODE)
    model = current(lit_triangle_app)
    model.add_service(Service("full", "rA", "rB", 800.0, working_path=("ip-lpAB",)))
    app = build_app(model=model, real=RealNetwork(model))
    out = call_tool(app, "set_modulation_format", lightpath_id="lpAB", mode_id=LOWEST_MODE,
                    live=True)
    assert out["mode_id"] == LOWEST_MODE
    assert in_model(app)["lpAB"] == in_real(app)["lpAB"] == LOWEST_MODE
    assert call_tool(app, "get_real_status")["routing"]["congestion"] == ["ip-lpAB"]
