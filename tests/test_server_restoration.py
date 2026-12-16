"""Restoration, service routing and objective tools, with real GNPy."""
from multilayer_optical_network.model.ip_assets import Service
from tests.conftest import call_tool, current


def test_compute_restoration_offers_the_surviving_detour(lit_triangle_app):
    current(lit_triangle_app).add_service(
        Service("svc", "rA", "rB", 100.0, working_path=("ip-lpAB",)))
    out = call_tool(lit_triangle_app, "compute_restoration", service_id="svc",
                    avoid={"assets": ["f_omsAB"]})
    assert out["status"] == "solution"
    assert out["service_id"] == "svc"
    assert out["protection_pending"] is False
    detour = next(c for c in out["candidates"] if c["lever"] == "ip_reroute")
    assert detour["reused_lightpaths"] == ["lpAC", "lpCB"]
    assert detour["new_lightpaths"] == []
    assert detour["restored_gbps"] == 100.0
    assert detour["shortfall_gbps"] == 0.0


def test_route_service_lists_candidates(span_app):
    current(span_app).add_service(Service("svc", "rA", "rB", 100.0))
    out = call_tool(span_app, "route_service", service_id="svc")
    assert out["status"] == "solution"
    assert out["service_id"] == "svc"
    best = out["candidates"][0]
    assert [run["oms_sequence"] for run in best["new_lightpaths"]] == [["omsAB"]]
    assert {"transponders", "total_margin", "scalar"} <= set(best["cost_vector"])


def test_route_service_protected_lists_disjoint_pairs(triangle_app):
    current(triangle_app).add_service(Service("svc", "rA", "rB", 100.0))
    out = call_tool(triangle_app, "route_service", service_id="svc", protected=True)
    assert out["status"] == "solution"
    pair = out["pairs"][0]
    assert pair["disjoint"] is True
    assert pair["shared_assets"] == []
    legs = {leg: {oms for run in pair[leg]["new_lightpaths"] for oms in run["oms_sequence"]}
            for leg in ("working", "protection")}
    assert legs == {"working": {"omsAB"}, "protection": {"omsAC", "omsCB"}}


def test_evaluate_objective_scores_the_named_snapshot_or_the_current_state(span_app):
    """An unrouted service counts as dropped traffic, which tells the two states apart."""
    current(span_app).add_service(Service("svc1", "rA", "rB", 100.0))
    snapshot = call_tool(span_app, "snapshot_create")["id"]
    current(span_app).add_service(Service("svc2", "rA", "rB", 40.0))

    now = call_tool(span_app, "evaluate_objective")
    assert set(now) == {"spectrum_used", "transponders", "max_util", "dropped_traffic",
                        "added_latency", "total_margin", "services_at_risk", "scalar"}
    assert now["dropped_traffic"] == 140.0
    assert call_tool(span_app, "evaluate_objective", state=snapshot)["dropped_traffic"] == 100.0
