"""A failed lightpath has margin -inf, which is not valid JSON. Every tool that
reports QoT must send it as the string "-Infinity"."""
import json

import pytest

from multilayer_optical_network.model.ip_assets import Service
from tests.conftest import call_tool, channel, current, light


@pytest.mark.parametrize("tool, args", [
    ("get_lightpaths", {}),
    ("whatif_margin_threshold_sweep", {"threshold_db": 0.0}),
    ("recompute_qot_under_loading", {"loading_channels": [channel()]}),
    ("inject_degradation", {"asset_id": "boost_omsAB", "nf_delta": 1.0}),
    ("validate_plan", {"plan": {"ops": []}}),
    ("evaluate_objective", {}),
    # The route avoids the failed span; its cost still sums every margin.
    ("route_service", {"service_id": "svcAC"}),
])
def test_infinite_margin_is_sent_as_a_string(triangle_app, tool, args):
    light(triangle_app, "lp1")
    current(triangle_app).add_service(Service("svcAC", "rA", "rC", 100.0))
    call_tool(triangle_app, "inject_failure", asset_ids=["f_omsAB"])

    out = call_tool(triangle_app, tool, **args)

    payload = json.dumps(out, allow_nan=False)  # raises on a bare inf or NaN
    assert '"-Infinity"' in payload
