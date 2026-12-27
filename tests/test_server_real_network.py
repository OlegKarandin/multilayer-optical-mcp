"""The real network next to the model: reading it, telling the model what failed."""
import pytest

from multilayer_optical_mcp.server import build_app
from multilayer_optical_network.gnpy_adapter import adapter
from multilayer_optical_network.model.ip_assets import Service
from multilayer_optical_network.model.real_network import RealNetwork
from tests.conftest import LOWEST_MODE, call_tool, current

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


@pytest.mark.parametrize("loss", [-1.0, float("nan"), 40.1])
def test_a_bad_loss_changes_nothing(real_app, loss):
    before = readings(real_app)
    out = call_tool(real_app, "real_set_extra_loss",
                    extra_loss_db={"f_omsAC": 3.0, "f_omsAB": loss})
    assert (out["error"], out["names"]) == ("bad_value", ["f_omsAB"])
    assert "40 dB" in out["detail"]
    assert readings(real_app) == before
