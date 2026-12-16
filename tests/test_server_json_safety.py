"""A failed lightpath has margin -inf, and a signal without noise yet has GSNR +inf.
Neither is valid JSON, nor is NaN. Every tool that reports QoT must send them as the
strings "-Infinity", "Infinity" and "NaN"."""
import json
from dataclasses import replace

import pytest

from multilayer_optical_mcp import server
from multilayer_optical_network.model.ip_assets import Service
from tests.conftest import LOWEST_MODE, call_tool, channel, current, light

QOT_QUERY = {"oms_sequence": ["omsAB"], "direction": "forward", "mode_id": LOWEST_MODE,
             "loading_channels": [channel()]}


@pytest.mark.parametrize("tool, args", [
    ("get_lightpaths", {}),
    ("whatif_margin_threshold_sweep", {"threshold_db": 0.0}),
    ("recompute_qot_under_loading", {"loading_channels": [channel()]}),
    ("inject_degradation", {"asset_id": "boost_omsAB", "nf_delta": 1.0}),
    ("validate_plan", {"plan": {"ops": []}}),
])
def test_infinite_margin_is_sent_as_a_string(triangle_app, tool, args):
    light(triangle_app, "lp1")
    call_tool(triangle_app, "inject_failure", asset_ids=["f_omsAB"])

    out = call_tool(triangle_app, tool, **args)

    payload = json.dumps(out, allow_nan=False)  # raises on a bare inf or NaN
    assert '"-Infinity"' in payload


def test_costs_stay_numbers_after_a_failure(triangle_app):
    """Otherwise every repair option would cost the same."""
    light(triangle_app, "lp1")
    current(triangle_app).add_service(Service("svcAC", "rA", "rC", 100.0))
    call_tool(triangle_app, "inject_failure", asset_ids=["f_omsAB"])
    costs = [call_tool(triangle_app, "evaluate_objective")]
    costs += [c["cost_vector"] for c in call_tool(
        triangle_app, "route_service", service_id="svcAC")["candidates"]]
    assert len(costs) > 1
    assert all(isinstance(value, (int, float)) for cost in costs for value in cost.values())


def test_the_breakdown_by_element_is_valid_json(span_app):
    """The first element of every path adds no noise."""
    rid = call_tool(span_app, "compute_qot", **QOT_QUERY)["result_id"]
    out = call_tool(span_app, "get_qot_breakdown", result_id=rid)
    json.dumps(out, allow_nan=False)
    assert out["snapshots"][0]["gsnr_db_after"] == "Infinity"
    assert isinstance(out["snapshots"][-1]["gsnr_db_after"], float)


def test_computed_qot_is_valid_json(span_app, monkeypatch):
    """compute_qot, whatif_sensitivity and solve_rsa return what the simulator
    computes. No small network makes it non-finite, so it is put in here."""
    inf = float("inf")
    compute, sensitivity, rsa = (
        server._compute_qot, server._whatif_sensitivity, server._solve_rsa)

    def infinite_qot(**kwargs):
        state, rid = compute(**kwargs)
        return replace(state, gsnr_db=inf, margin_db=-inf), rid

    def infinite_rsa(*args):
        res = rsa(*args)
        placed = res.placements[0]
        return replace(res, placements=(
            replace(placed, working=replace(placed.working, gsnr_db=inf)),))

    monkeypatch.setattr(server, "_compute_qot", infinite_qot)
    monkeypatch.setattr(server, "_solve_rsa", infinite_rsa)
    monkeypatch.setattr(server, "_whatif_sensitivity",
                        lambda *a, **k: replace(sensitivity(*a, **k), delta_gsnr_db=float("nan")))

    snap = call_tool(span_app, "snapshot_create")["id"]
    for tool, args in (
            ("compute_qot", QOT_QUERY),
            ("whatif_sensitivity", {"state_a": snap, "state_b": snap, **QOT_QUERY}),
            ("solve_rsa", {"demands": [{"id": "d1", "src": "A", "dst": "B"}]})):
        json.dumps(call_tool(span_app, tool, **args), allow_nan=False)
