"""QoT evaluation and what-if tools."""
import pytest

from tests.conftest import FREQ, HIGHEST_MODE, LOWEST_MODE, call_tool, channel, current, light


def test_compute_qot_result_can_be_broken_down_by_element(span_app):
    out = call_tool(span_app, "compute_qot", oms_sequence=["omsAB"], direction="forward",
                    mode_id=LOWEST_MODE, loading_channels=[channel()])
    assert out["mode_feasible"] is True
    breakdown = call_tool(span_app, "get_qot_breakdown", result_id=out["result_id"])
    assert breakdown["limiting_element_id"] == out["limiting_element_id"]
    assert out["limiting_element_id"] in {s["element_id"] for s in breakdown["snapshots"]}


def test_compute_qot_rejects_two_channels_on_one_frequency(span_app):
    """GNPy itself would propagate them without complaint."""
    with pytest.raises(ValueError, match="spectrum clash"):
        call_tool(span_app, "compute_qot", oms_sequence=["omsAB"], direction="forward",
                  mode_id=LOWEST_MODE, loading_channels=[channel(FREQ), channel(FREQ)])


def test_compute_qot_answers_for_the_channel_it_is_asked_about(span_app):
    """Without center_freq_hz it is the first listed channel in mode_id."""
    freqs = [FREQ + i * 100e9 for i in range(5)]

    def gsnr(order, **kwargs):
        return call_tool(span_app, "compute_qot", oms_sequence=["omsAB"], direction="forward",
                         mode_id=LOWEST_MODE, loading_channels=[channel(f) for f in order],
                         **kwargs)["gsnr_db"]

    edge, middle = (gsnr(freqs, center_freq_hz=f) for f in (freqs[0], freqs[2]))
    assert edge != middle
    assert gsnr(freqs[::-1], center_freq_hz=freqs[2]) == middle
    assert gsnr(freqs) == edge
    with pytest.raises(ValueError, match="no channel at"):
        gsnr(freqs, center_freq_hz=FREQ + 900e9)


def test_margin_threshold_sweep_lists_lightpaths_below_the_threshold(span_app):
    light(span_app, "lp1")
    margin = current(span_app).get_qot_state("lp1").margin_db
    above = call_tool(span_app, "whatif_margin_threshold_sweep", threshold_db=margin + 0.1)
    assert [row["lightpath_id"] for row in above["fragile"]] == ["lp1"]
    below = call_tool(span_app, "whatif_margin_threshold_sweep", threshold_db=margin - 0.1)
    assert below["fragile"] == []


def test_max_feasible_mode_reports_headroom(span_app):
    light(span_app, "lp1", mode=LOWEST_MODE)
    [row] = call_tool(span_app, "whatif_max_feasible_mode")
    assert row["lightpath_id"] == "lp1"
    assert row["direction"] == "headroom"
    assert HIGHEST_MODE in row.values()


def test_inject_failure_downs_the_lightpaths_that_cross_the_asset(triangle_app):
    light(triangle_app, "lpAB", oms=("omsAB",), ends=("rA", "rB"))
    light(triangle_app, "lpAC", oms=("omsAC",), ends=("rA", "rC"))
    out = call_tool(triangle_app, "inject_failure", asset_ids=["f_omsAB"])
    assert out == {"downed_lightpaths": ["lpAB"], "failed_assets": ["f_omsAB"]}


def test_inject_failure_takes_the_return_fiber_and_site_names_too(triangle_app):
    light(triangle_app, "lpAB", oms=("omsAB",), ends=("rA", "rB"))
    light(triangle_app, "lpAC", oms=("omsAC",), ends=("rA", "rC"))
    out = call_tool(triangle_app, "inject_failure", asset_ids=["f_omsAB_rev", "C"])
    assert out == {"downed_lightpaths": ["lpAB", "lpAC"],
                   "failed_assets": ["f_omsAB_rev", "roadm_C"]}


def test_inject_failure_refuses_an_unknown_name(triangle_app):
    light(triangle_app, "lpAB", oms=("omsAB",), ends=("rA", "rB"))
    out = call_tool(triangle_app, "inject_failure", asset_ids=["f_omsAB", "unknown"])
    assert out == {"error": "unknown_name", "kind": "asset", "names": ["unknown"]}
    assert current(triangle_app).failed_assets() == frozenset()


def test_a_refused_degradation_changes_nothing(span_app):
    light(span_app, "lp1")
    both = call_tool(span_app, "inject_degradation", asset_id="pre_omsAB",
                     nf_delta=1.0, loss_delta=1.0)
    assert both["kind"] == "fiber"                  # an amplifier takes no loss_delta
    with pytest.raises(ValueError, match="below 0"):
        call_tool(span_app, "inject_degradation", asset_id="pre_omsAB", nf_delta=-20.0)
    assert current(span_app).get_amplifier("pre_omsAB").nf_db == 5.5
    assert current(span_app).get_qot_state("lp1").mode_feasible


def test_whatif_sensitivity_flags_the_perturbed_amplifier(span_app):
    nominal = call_tool(span_app, "snapshot_create")["id"]
    call_tool(span_app, "inject_degradation", asset_id="pre_omsAB", nf_delta=6.0)
    degraded = call_tool(span_app, "snapshot_create")["id"]

    out = call_tool(span_app, "whatif_sensitivity", state_a=nominal, state_b=degraded,
                    oms_sequence=["omsAB"], direction="forward", mode_id=LOWEST_MODE,
                    loading_channels=[channel()])
    assert out["delta_margin_db"] < 0
    assert out["rows"][0]["element_id"] == "pre_omsAB"
    other = next(r for r in out["rows"] if r["element_id"] == "boost_omsAB")
    assert abs(other["gsnr_contribution_delta_db"]) < 0.05
