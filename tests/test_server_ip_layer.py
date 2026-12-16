"""IP topology, grooming and load tools, and reroute_service."""
import pytest

from multilayer_optical_network.model.ip_assets import Service
from tests.conftest import call_tool, current


@pytest.fixture
def app(lit_triangle_app):
    """The lit triangle with svc, 150G from A to B, working through C."""
    current(lit_triangle_app).add_service(
        Service("svc", "rA", "rB", 150.0, working_path=("ip-lpAC", "ip-lpCB")))
    return lit_triangle_app


def _ip_links(app):
    return {link["id"]: link for link in call_tool(app, "get_ip_topology")["ip_links"]}


def test_get_ip_topology_annotates_links(app):
    links = _ip_links(app)
    assert links["ip-lpAC"]["capacity_gbps"] == 300.0
    assert links["ip-lpAC"]["load_gbps"] == 150.0


def test_get_grooming_map(app):
    assert call_tool(app, "get_grooming_map")["by_service"]["svc"] == ["lpAC", "lpCB"]


def test_get_affected_services(app):
    assert call_tool(app, "get_affected_services", asset_id="lpCB")["services"] == ["svc"]


def test_simulate_ip_routing(app):
    out = call_tool(app, "simulate_ip_routing")
    assert set(out) == {"utilizations", "congestion", "restored", "dropped"}
    assert out["congestion"] == []


def test_reroute_service_moves_the_working_load(app):
    out = call_tool(app, "reroute_service", service_id="svc", ip_path=["ip-lpAB"])
    assert out == {"service_id": "svc", "working_path": ["ip-lpAB"], "warnings": []}
    links = _ip_links(app)
    assert links["ip-lpAC"]["load_gbps"] == 0.0
    assert links["ip-lpAB"]["load_gbps"] == 150.0


def test_reroute_service_can_move_the_protection_path(app):
    """The two paths stay disjoint, so there is nothing to warn about."""
    out = call_tool(app, "reroute_service", service_id="svc", ip_path=["ip-lpAB"],
                    which="protection")
    assert out == {"service_id": "svc", "protection_path": ["ip-lpAB"], "warnings": []}
    assert current(app).get_service("svc").working_path == ("ip-lpAC", "ip-lpCB")


def test_reroute_service_rejects_a_path_that_does_not_connect(app):
    with pytest.raises(ValueError, match="does not connect"):
        call_tool(app, "reroute_service", service_id="svc", ip_path=["ip-lpAC"])


def test_reroute_service_warns_on_ip_overload(app):
    current(app).add_service(Service("big", "rA", "rB", 500.0))
    out = call_tool(app, "reroute_service", service_id="big", ip_path=["ip-lpAB"])
    assert out["working_path"] == ["ip-lpAB"]
    [warning] = out["warnings"]
    for part in ("ip-lpAB", "500", "300"):  # link, offered load, capacity
        assert part in warning


def test_reroute_service_warns_when_the_paths_stop_being_disjoint(app):
    call_tool(app, "reroute_service", service_id="svc", ip_path=["ip-lpAB"],
              which="protection")
    out = call_tool(app, "reroute_service", service_id="svc", ip_path=["ip-lpAB"])
    [warning] = out["warnings"]
    assert "no longer disjoint" in warning
    assert "omsAB" in warning


def test_reroute_service_counts_the_protection_reservation(app):
    """200G working + 150G reserved exceeds 300G. The working load alone does not,
    so a check of working load only would miss it."""
    current(app).add_service(Service("other", "rA", "rB", 200.0, working_path=("ip-lpAB",)))
    out = call_tool(app, "reroute_service", service_id="svc", ip_path=["ip-lpAB"],
                    which="protection")
    assert out["protection_path"] == ["ip-lpAB"]
    [warning] = out["warnings"]
    for part in ("ip-lpAB", "protection", "200", "150", "350", "300"):
        assert part in warning


def test_traffic_the_other_way_does_not_fill_a_link(app):
    """Each direction has the lightpath's full rate."""
    n = current(app)
    n.add_service(Service("there", "rA", "rB", 200.0, working_path=("ip-lpAB",)))
    n.add_service(Service("back", "rB", "rA", 200.0))
    out = call_tool(app, "reroute_service", service_id="back", ip_path=["ip-lpAB"])
    assert out["warnings"] == []
    assert _ip_links(app)["ip-lpAB"]["load_from"] == {"rA": 200.0, "rB": 200.0}


def test_reroute_service_names_the_overloaded_direction(app):
    current(app).add_service(Service("big", "rB", "rA", 500.0))
    [warning] = call_tool(app, "reroute_service", service_id="big",
                          ip_path=["ip-lpAB"])["warnings"]
    assert "from 'rB'" in warning
