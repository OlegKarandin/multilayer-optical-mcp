"""Path computation and disjointness tools."""
import pytest

from tests.conftest import call_tool


def _define_group_over_both_routes(app):
    call_tool(app, "define_risk_group", rg_id="rg", asset_ids=["fiber-north", "fiber-south"])


def test_compute_paths_returns_both_routes(two_route_app):
    out = call_tool(two_route_app, "compute_paths", src="A", dst="B", k=2)
    assert out["status"] == "solution"
    assert {tuple(p["oms_sequence"]) for p in out["paths"]} == {("oms-north",), ("oms-south",)}


def test_compute_paths_no_solution(two_route_app):
    out = call_tool(two_route_app, "compute_paths", src="A", dst="B", k=2,
                    constraints={"avoid": {"assets": ["fiber-north", "fiber-south"]}})
    assert out["status"] == "no_solution"
    assert out["paths"] == []


def test_compute_paths_rejects_k_below_one(two_route_app):
    """Asking for zero paths must not read as "no route exists"."""
    out = call_tool(two_route_app, "compute_paths", src="A", dst="B", k=0)
    assert "error" in out
    assert out["k"] == 0


def test_check_disjointness_depends_on_the_basis(two_route_app):
    """Physically disjoint routes, correlated by a risk group over both."""
    _define_group_over_both_routes(two_route_app)
    paths = {"path_a": ["oms-north"], "path_b": ["oms-south"]}
    physical = call_tool(two_route_app, "check_disjointness", **paths,
                         basis="physical", level="link")
    assert physical["disjoint"] is True
    by_group = call_tool(two_route_app, "check_disjointness", **paths,
                         basis="risk_group", level="risk_group")
    assert by_group["disjoint"] is False
    assert by_group["shared_groups"] == ["rg"]


def test_compute_disjoint_paths_solution_and_best_effort(two_route_app):
    out = call_tool(two_route_app, "compute_disjoint_paths", src="A", dst="B",
                    basis="physical", level="link")
    assert out["status"] == "solution"
    assert out["disjoint"] is True

    _define_group_over_both_routes(two_route_app)
    query = {"src": "A", "dst": "B", "basis": "risk_group", "level": "risk_group"}
    strict = call_tool(two_route_app, "compute_disjoint_paths", **query)
    assert strict["status"] == "no_solution"
    partial = call_tool(two_route_app, "compute_disjoint_paths", **query, best_effort=True)
    assert partial["status"] == "partial"
    assert partial["shared_groups"] == ["rg"]


def test_compute_disjoint_paths_passes_the_avoid_constraint(two_route_app):
    """With one of the two routes excluded there is no pair left. The test above
    shows that the same query without `avoid` has a solution."""
    out = call_tool(two_route_app, "compute_disjoint_paths", src="A", dst="B",
                    basis="physical", level="link",
                    constraints={"avoid": {"assets": ["fiber-north"]}})
    assert out["status"] == "no_solution"


@pytest.mark.parametrize("avoid", [{"asset": ["fiber-north"]}, {"srlgs": ["srlg-poel"]}])
def test_an_avoid_that_cannot_be_read_is_refused(two_route_app, avoid):
    """Ignored, a typo would return the very route to avoid."""
    for out in (
        call_tool(two_route_app, "compute_paths", src="A", dst="B", constraints={"avoid": avoid}),
        call_tool(two_route_app, "route_service", service_id="svc1", avoid=avoid)):
        assert out["error"] == "invalid_constraints"
