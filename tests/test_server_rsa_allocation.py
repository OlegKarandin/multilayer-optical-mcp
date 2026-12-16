"""Spectrum check, solve_rsa and solve_allocation, with real GNPy."""
from multilayer_optical_network.model.qot_results import HarvestCache
from tests.conftest import FREQ, call_tool, light

DEMAND = {"id": "d1", "src": "A", "dst": "B"}


def test_check_spectrum_feasibility_reports_an_occupied_channel(span_app):
    query = {"path": ["omsAB"], "center_freq_hz": FREQ}
    free = call_tool(span_app, "check_spectrum_feasibility", **query)
    assert free["feasible"] is True and free["clashes"] == []
    light(span_app, "lp1")
    clash = call_tool(span_app, "check_spectrum_feasibility", **query)
    assert clash["feasible"] is False
    assert clash["clashes"][0]["oms_id"] == "omsAB"


def test_solve_rsa_places_demand_with_real_gnpy_mode(span_app):
    out = call_tool(span_app, "solve_rsa", demands=[DEMAND])
    assert out["status"] == "solution"
    working = out["placements"][0]["working"]
    assert working["oms_path"]["oms_sequence"] == ["omsAB"]
    assert working["gsnr_db"] >= 4.8  # clears at least the lowest mode


def test_solve_rsa_shares_harvest_cache_across_tool_calls(span_app, monkeypatch):
    """The cache belongs to the server, not to one call: a second identical call
    must find every probe already computed."""
    hits: list[bool] = []
    original_get = HarvestCache.get

    def spy_get(self, key):
        result = original_get(self, key)
        hits.append(result is not None)
        return result

    monkeypatch.setattr(HarvestCache, "get", spy_get)

    call_tool(span_app, "solve_rsa", demands=[DEMAND])
    # Some hits are expected here too: both directions of a span share one entry.
    assert hits and not all(hits)

    hits.clear()
    call_tool(span_app, "solve_rsa", demands=[DEMAND])
    assert hits and all(hits)


def test_solve_allocation_greenfield_with_inventory(span_app):
    out = call_tool(span_app, "solve_allocation", demands=[{**DEMAND, "demand_gbps": 100.0}],
                    spare_inventory={"A": 1, "B": 1})
    assert out["status"] == "solution"
    assert out["placements"][0]["demand_id"] == "d1"
    assert out["unplaced"] == []


def test_solve_allocation_no_inventory_is_no_solution(span_app):
    out = call_tool(span_app, "solve_allocation", demands=[{**DEMAND, "demand_gbps": 100.0}],
                    spare_inventory={"A": 0, "B": 0})
    assert out["status"] == "no_solution"
    assert out["unplaced"][0]["demand_id"] == "d1"
