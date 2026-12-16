"""The tool list, the transceiver modes and the snapshot tools."""
import asyncio
import time

import pytest
from mcp.client import Client

from multilayer_optical_mcp import server
from multilayer_optical_mcp.server import build_app
from multilayer_optical_network.model.modes import default_modes
from tests.conftest import call_tool

# Clients call tools by name, so renaming or removing one is a breaking change.
TOOL_NAMES = {
    "check_disjointness", "check_spectrum_feasibility", "commit_plan",
    "compute_disjoint_paths", "compute_paths", "compute_qot", "compute_restoration",
    "define_risk_group", "evaluate_objective", "get_affected_services", "get_exposure",
    "get_grooming_map", "get_ip_topology", "get_lightpaths", "get_qot_breakdown",
    "get_risk_group", "get_services", "get_srlg_members", "get_topology",
    "get_traffic_matrix", "get_transceiver_modes", "inject_degradation", "inject_failure",
    "list_risk_groups", "list_srlgs", "provision_lightpath", "recompute_qot_under_loading",
    "reconcile", "reroute_service", "route_service", "set_modulation_format",
    "simulate_ip_routing", "snapshot_branch", "snapshot_create", "snapshot_diff",
    "snapshot_restore", "solve_allocation", "solve_rsa", "teardown_lightpath",
    "validate_plan", "whatif_margin_threshold_sweep", "whatif_max_feasible_mode",
    "whatif_sensitivity",
}


def test_the_tool_names_are_the_published_ones():
    assert set(build_app()._tool_manager._tools) == TOOL_NAMES


def test_the_descriptions_are_enough_to_call_the_tools():
    """Clients see only these texts: they give the plan format, which the schema
    does not, and point at no file a client cannot open."""
    tools = build_app()._tool_manager._tools
    for word in ("ops", "provision_lightpath", "teardown_lightpath", "set_modulation_format",
                 "reroute_service", "oms_sequence", "mode_id", "center_freq_hz",
                 "a_router", "z_router", "lightpath_id", "service_id", "ip_path", "which"):
        assert f'"{word}"' in tools["validate_plan"].description
    for tool in tools.values():
        assert ".md" not in tool.description and ".py" not in tool.description


def test_tool_calls_run_one_at_a_time(monkeypatch):
    """The SDK runs each call in its own thread, all on one network. A read during
    a change would see it half done."""
    running, most = 0, 0

    def slow_read(model):
        nonlocal running, most
        running += 1
        most = max(most, running)
        time.sleep(0.05)
        running -= 1
        return {}

    monkeypatch.setattr(server, "services_dict", slow_read)
    monkeypatch.setattr(server, "traffic_matrix_dict", slow_read)

    async def call_four():
        async with Client(build_app()) as client:
            return await asyncio.gather(*(
                client.call_tool(tool, {})
                for tool in ("get_services", "get_traffic_matrix") * 2))

    assert not any(result.is_error for result in asyncio.run(call_four()))
    assert most == 1


def test_get_transceiver_modes_reports_every_mode():
    rows = call_tool(build_app(), "get_transceiver_modes")
    assert rows == [
        {"id": m.id, "bitrate_gbps": m.bitrate_gbps,
         "required_gsnr_db": m.required_gsnr_db,
         "symbol_rate_baud": m.symbol_rate_baud,
         "channel_spacing_hz": m.channel_spacing_hz}
        for m in default_modes().list()]


def test_snapshot_branch_returns_the_branch_point():
    app = build_app()
    snap = call_tool(app, "snapshot_create")["id"]
    assert call_tool(app, "snapshot_branch", parent_id=snap) == {"id": snap}
    # Naming the state after the branch point takes a new snapshot.
    assert call_tool(app, "snapshot_create")["id"] != snap


def test_snapshot_restore_returns_restored_key():
    app = build_app()
    snap = call_tool(app, "snapshot_create")["id"]
    assert call_tool(app, "snapshot_restore", snapshot_id=snap) == {"restored": snap}


def test_snapshot_diff_returns_structured_delta():
    app = build_app()
    a = call_tool(app, "snapshot_create")["id"]
    b = call_tool(app, "snapshot_create")["id"]
    assert {"lightpaths", "fibers", "amplifiers"} <= set(
        call_tool(app, "snapshot_diff", a_id=a, b_id=b))


@pytest.mark.parametrize("tool, args", [
    ("snapshot_restore", {"snapshot_id": "nope"}),
    ("snapshot_branch", {"parent_id": "nope"}),
    ("snapshot_diff", {"a_id": "nope", "b_id": "also-nope"}),
])
def test_an_unknown_snapshot_id_is_a_typed_error(tool, args):
    assert "error" in call_tool(build_app(), tool, **args)
