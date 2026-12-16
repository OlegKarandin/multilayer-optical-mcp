"""recompute_qot_under_loading: which lightpaths see a channel that is not lit yet."""
from multilayer_optical_mcp.server import build_app
from multilayer_optical_network.model.assets import Lightpath
from multilayer_optical_network.testing import (
    MODE, ROUTE1, ROUTE2, _diamond_model, _model_with_lightpath,
)
from tests.conftest import call_tool, channel


def _recompute(app, *freqs):
    return call_tool(app, "recompute_qot_under_loading",
                     loading_channels=[channel(f, MODE) for f in freqs])


def test_an_unprovisioned_channel_degrades_the_existing_lightpath():
    """Make-before-break: the caller can ask what a new channel would do to lp1
    (193.4 THz) before provisioning it. The 193.5 THz channel is in both calls
    because GNPy needs two carriers; without it the simulator adds one itself."""
    app = build_app(model=_model_with_lightpath())
    before = _recompute(app, 193.4e12, 193.5e12)
    after = _recompute(app, 193.4e12, 193.5e12, 193.2e12)
    assert after["lp1"]["gsnr_db"] < before["lp1"]["gsnr_db"] - 1e-6
    # Channels of no known lightpath are applied everywhere, and reported.
    assert after["_broadcast_to_all_lightpaths_hz"] == [193.2e12, 193.5e12]


def test_the_answer_is_not_saved(lit_triangle_app):
    """It is a what-if question: a network read before and after it is the same."""
    reads = ("get_lightpaths", "get_ip_topology", "simulate_ip_routing")
    before = [call_tool(lit_triangle_app, tool) for tool in reads]
    out = call_tool(lit_triangle_app, "recompute_qot_under_loading",
                    loading_channels=[channel(191.4e12 + i * 100e9) for i in range(40)])
    assert out["lpAB"]["gsnr_db"] < before[0][0]["qot"]["gsnr_db"] - 1e-3
    assert [call_tool(lit_triangle_app, tool) for tool in reads] == before
    breakdown = call_tool(lit_triangle_app, "get_qot_breakdown", result_id=out["lpAB"]["result_id"])
    assert breakdown["limiting_element_id"] == out["lpAB"]["limiting_element_id"]


def test_a_reroute_on_the_same_frequency_is_not_seen():
    """A known limitation, pinned so that a change to it is noticed. lp1 holds F
    on route 1. A second channel at F, meant for route 2, cannot be told apart
    from lp1's own (a channel carries no path), so lp2 on route 2 does not see it.

    The repeated frequency must also be accepted: on disjoint fibers it is
    ordinary wavelength reuse, not the clash that compute_qot rejects."""
    F, G = 193.4e12, 193.7e12
    n = _diamond_model()
    n.add_lightpath(Lightpath("lp1", ROUTE1, MODE, F))
    n.add_lightpath(Lightpath("lp2", ROUTE2, MODE, G))
    app = build_app(model=n)

    before = _recompute(app, F, G)
    after = _recompute(app, F, G, F)
    assert before["_broadcast_to_all_lightpaths_hz"] == []
    assert after["_broadcast_to_all_lightpaths_hz"] == []
    assert after["lp2"]["gsnr_db"] == before["lp2"]["gsnr_db"]
