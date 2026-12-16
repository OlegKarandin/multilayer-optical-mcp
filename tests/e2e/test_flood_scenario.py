"""A risk group that covers both paths of a protected service, end to end through
the tools on a real 17-node network: find the exposure, see the protection fail,
move it out of the group, commit and reconcile.

Slow, so opt in with OPTICAL_NET_RUN_GNPY_E2E=1.
"""
from multilayer_optical_mcp.server import build_app
from multilayer_optical_network.model.exposure import service_asset_set
from multilayer_optical_network.model.plan import service_oms_sequence
from multilayer_optical_network.model.spectrum import SpectrumGrid
from tests.conftest import call_tool, current

GROUP_BASIS = {"basis": "risk_group", "level": "link"}


def _pick_service_and_zone(model):
    """The first protected service, with one fiber or amplifier from each path."""
    for svc in model.list_services():
        working, protection = (
            sorted(a for a in service_asset_set(model, svc.id, which=leg)
                   if a.startswith(("fiber_", "amp_")))
            for leg in ("working", "protection"))
        if working and protection and working[0] != protection[0]:
            return svc, working[0], protection[0]
    raise AssertionError("no protected service in the network")


def _min_capacity(app, ip_path):
    links = {link["id"]: link for link in call_tool(app, "get_ip_topology")["ip_links"]}
    return min(links[ip_id]["capacity_gbps"] for ip_id in ip_path)


def _protection_plan(model, svc, leg):
    """Turn one leg of a route_service pair into a plan, as a client would: light
    its new lightpaths, then move the protection path onto them."""
    grid = SpectrumGrid.default()
    router_at = {r.site: r.id for r in model.list_routers()}
    links = [(link.id, {link.a_router, link.z_router}) for link in model.list_ip_links()
             if link.lightpath_id in leg["reused_lightpaths"]]
    ops = []
    for i, run in enumerate(leg["new_lightpaths"]):
        oms = run["oms_sequence"]
        ends = (router_at[model.get_oms(oms[0]).src_node_id],
                router_at[model.get_oms(oms[-1]).dst_node_id])
        ops.append({
            "op": "provision_lightpath",
            "lightpath": {"id": f"lp-new-{i}", "oms_sequence": oms, "mode_id": run["mode_id"],
                          "center_freq_hz": grid.freq(run["lam"])},
            "ip_link": {"id": f"ip-new-{i}", "a_router": ends[0], "z_router": ends[1]}})
        links.append((f"ip-new-{i}", set(ends)))

    ip_path, at = [], svc.src_router
    while links:  # the leg lists its links unordered: chain them from the source
        link = next(link for link in links if at in link[1])
        links.remove(link)
        ip_path.append(link[0])
        [at] = link[1] - {at}
    ops.append({"op": "reroute_service", "service_id": svc.id, "ip_path": ip_path,
                "which": "protection"})
    return {"ops": ops}


def test_correlated_service_is_found_and_moved_out_of_the_risk_group(german17_model):
    app = build_app(model=german17_model.clone())
    svc, working_asset, protection_asset = _pick_service_and_zone(german17_model)
    query = {"service_id": svc.id, "risk_group_id": "zone"}

    # The audit: physically disjoint, but both paths are in the group.
    call_tool(app, "define_risk_group", rg_id="zone",
              asset_ids=[working_asset, protection_asset])
    exposure = call_tool(app, "get_exposure", **query)
    assert exposure["both_intersect"] is True
    assert exposure["working_intersection"] == [working_asset]
    assert exposure["protection_intersection"] == [protection_asset]

    endpoints = [current(app).get_router(r).site for r in (svc.src_router, svc.dst_router)]
    paths = {"path_a": list(service_oms_sequence(current(app), svc.working_path)),
             "path_b": list(service_oms_sequence(current(app), svc.protection_path)),
             "endpoints_a": endpoints, "endpoints_b": endpoints}
    assert call_tool(app, "check_disjointness", **paths, basis="physical")["disjoint"] is True
    by_group = call_tool(app, "check_disjointness", **paths, **GROUP_BASIS)
    assert by_group["disjoint"] is False
    assert by_group["shared_groups"] == ["zone"]

    report = call_tool(app, "validate_plan", plan={"ops": []}, **GROUP_BASIS)
    assert ("disjointness_collapse", svc.id) in {
        (v["type"], v["asset_id"]) for v in report["violations"]}

    # One failure leaves the protection path up; the correlated pair takes both down.
    start = call_tool(app, "snapshot_create")["id"]
    call_tool(app, "inject_failure", asset_ids=[working_asset])
    assert _min_capacity(app, svc.working_path) == 0
    assert svc.id in call_tool(app, "simulate_ip_routing")["restored"]
    call_tool(app, "inject_failure", asset_ids=[protection_asset])
    assert _min_capacity(app, svc.protection_path) == 0
    assert svc.id not in call_tool(app, "simulate_ip_routing")["restored"]
    call_tool(app, "snapshot_restore", snapshot_id=start)

    # The remedy: a protection path outside the group. The network has other
    # standing violations, hence baseline="standing".
    menu = call_tool(app, "route_service", service_id=svc.id, protected=True,
                     **GROUP_BASIS, avoid={"risk_groups": ["zone"]})
    assert menu["pairs"][0]["disjoint"] is True
    plan = _protection_plan(current(app), svc, menu["pairs"][0]["protection"])
    options = {"plan": plan, **GROUP_BASIS, "baseline": "standing"}

    dry = call_tool(app, "commit_plan", **options)
    assert dry["status"] == "dry_run"
    assert dry["validation"]["ok"] is True, dry["validation"]["violations"]
    live = call_tool(app, "commit_plan", **options, dry_run=False, confirm=True)
    assert live["status"] == "committed"
    assert call_tool(app, "reconcile",
                     intended_snapshot_id=live["intended_snapshot_id"])["in_sync"] is True

    after = call_tool(app, "get_exposure", **query)
    assert after["working_intersects"] is True
    assert after["protection_intersects"] is False
