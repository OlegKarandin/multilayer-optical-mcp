"""Topology, lightpath, service, shared-risk and exposure read tools."""
from tests.conftest import call_tool


def test_get_topology_layer_optical_excludes_ip(two_route_app):
    out = call_tool(two_route_app, "get_topology", layer="optical")
    assert "fibers" in out and "ip_links" not in out


def test_get_lightpaths_and_get_services(two_route_app):
    lps = call_tool(two_route_app, "get_lightpaths")
    assert {lp["id"] for lp in lps} == {"lp-north", "lp-south"}
    svcs = call_tool(two_route_app, "get_services")
    assert svcs["services"][0]["id"] == "svc1"
    assert svcs["grooming_map"]["lp-north"] == ["svc1"]


def test_get_traffic_matrix(two_route_app):
    assert call_tool(two_route_app, "get_traffic_matrix")["rA"]["rB"] == 10.0


def test_list_srlgs_and_get_srlg_members(two_route_app):
    assert call_tool(two_route_app, "list_srlgs")[0]["id"] == "srlg-pole"
    assert call_tool(two_route_app, "get_srlg_members",
                     srlg_id="srlg-pole") == ["fiber-north"]


def test_define_get_and_list_risk_groups(two_route_app):
    group = {"id": "rg", "asset_ids": ["fiber-north", "fiber-south"],
             "metadata": {"source": "operator"}}
    assert call_tool(two_route_app, "define_risk_group", rg_id="rg",
                     asset_ids=group["asset_ids"], metadata=group["metadata"]) == group
    assert call_tool(two_route_app, "get_risk_group", rg_id="rg") == group
    assert [g["id"] for g in call_tool(two_route_app, "list_risk_groups")] == ["rg"]


def test_get_exposure_flags_a_risk_group_that_covers_both_paths(two_route_app):
    call_tool(two_route_app, "define_risk_group", rg_id="rg",
              asset_ids=["fiber-north", "fiber-south"])
    out = call_tool(two_route_app, "get_exposure", service_id="svc1", risk_group_id="rg")
    assert out == {
        "service_id": "svc1", "risk_group_id": "rg",
        "working_intersects": True, "protection_intersects": True, "both_intersect": True,
        "working_intersection": ["fiber-north"], "protection_intersection": ["fiber-south"],
    }
