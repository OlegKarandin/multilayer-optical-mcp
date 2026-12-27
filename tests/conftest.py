"""Shared helpers and small networks for the server tests.

Tests call tools through `call_tool`, which runs the registered tool function
without an MCP transport. The networks come from the simulator's
`add_bidir_span`: one 80 km span each way, about 18 dB GSNR, which clears every
transceiver mode.
"""
import pytest

from multilayer_optical_mcp.server import build_app
from multilayer_optical_network.model.assets import (
    OMS, ROADM, SRLG, Amplifier, Fiber, FiberType, Lightpath,
)
from multilayer_optical_network.model.ip_assets import IPLink, Router, Service
from multilayer_optical_network.model.real_network import RealNetwork
from multilayer_optical_network.testing import add_bidir_span

LOWEST_MODE = "300G@4.8dB"
HIGHEST_MODE = "800G@15.1dB"
FREQ = 193.4e12


def call_tool(app, name, **kwargs):
    """Call a registered tool by name, as a client would."""
    return app._tool_manager._tools[name].fn(**kwargs)


def current(app):
    """The live network model behind the app."""
    return app._snapshots.current()


def provision(app, lp_id, *, oms=("omsAB",), ends=("rA", "rB"), freq=FREQ, mode=LOWEST_MODE):
    """Call provision_lightpath, binding IP link `ip-<lp_id>` between `ends`."""
    return call_tool(app, "provision_lightpath",
                     lightpath={"id": lp_id, "oms_sequence": list(oms),
                                "mode_id": mode, "center_freq_hz": freq},
                     ip_link={"id": f"ip-{lp_id}", "a_router": ends[0], "z_router": ends[1]})


def light(app, lp_id, **kwargs):
    """`provision` as test setup: it must succeed."""
    out = provision(app, lp_id, **kwargs)
    assert out.get("lightpath_id") == lp_id, out


def channel(freq=FREQ, mode=LOWEST_MODE):
    return {"center_freq_hz": freq, "slot_width_hz": 100e9, "mode_id": mode}


def _app_with_spans(*spans):
    app = build_app()
    n = current(app)
    n.register_fiber_type(FiberType(type_variety="SSMF", loss_coef_db_per_km=0.2))
    for src, dst in spans:
        add_bidir_span(n, src, dst, f"oms{src}{dst}")
    for site in sorted({site for span in spans for site in span}):
        n.add_router(Router(id=f"r{site}", site=site))
    return app


@pytest.fixture
def span_app():
    """Sites A and B joined by omsAB (elements boost_, f_, pre_omsAB). No lightpaths."""
    return _app_with_spans(("A", "B"))


@pytest.fixture
def triangle_app():
    """A to B directly (omsAB) or through C (omsAC, omsCB). No lightpaths."""
    return _app_with_spans(("A", "B"), ("A", "C"), ("C", "B"))


@pytest.fixture
def lit_triangle_app(triangle_app):
    """The triangle with a 300G lightpath and IP link on each side."""
    light(triangle_app, "lpAB", oms=("omsAB",), ends=("rA", "rB"))
    light(triangle_app, "lpAC", oms=("omsAC",), ends=("rA", "rC"))
    light(triangle_app, "lpCB", oms=("omsCB",), ends=("rC", "rB"))
    return triangle_app


@pytest.fixture
def real_app(lit_triangle_app):
    """lit_triangle_app with a real network that is equal so far, and its controls."""
    model = current(lit_triangle_app)
    return build_app(model=model, real=RealNetwork(model), real_controls=True)


@pytest.fixture
def two_route_app():
    """Two parallel routes A to B, north and south. svc1 works on the north one
    and is protected on the south one. No reverse direction, so no QoT."""
    app = build_app()
    n = current(app)
    n.register_fiber_type(FiberType("SSMF", 0.2))
    for node in ("A", "B"):
        n.add_roadm(ROADM(id=f"roadm_{node}"))
        n.add_router(Router(f"r{node}", node))
    for route in ("north", "south"):
        amps = (f"amp-{route}-1", f"amp-{route}-2")
        for amp in amps:
            n.add_amplifier(Amplifier(id=amp, type_variety="advanced_toy",
                                      gain_db=20.0, nf_db=5.5))
        n.add_fiber(Fiber(f"fiber-{route}", *amps, 80.0, "SSMF"))
        n.add_oms(OMS(f"oms-{route}", "A", "B",
                      ("roadm_A", amps[0], f"fiber-{route}", amps[1])))
        n.add_lightpath(Lightpath(f"lp-{route}", (f"oms-{route}",), "400G@7.1dB", FREQ))
        n.add_ip_link(IPLink(f"ip-{route}", "rA", "rB", f"lp-{route}"))
    n.add_service(Service("svc1", "rA", "rB", 10.0,
                          working_path=("ip-north",), protection_path=("ip-south",)))
    n.add_srlg(SRLG("srlg-pole", ("fiber-north",)))
    return app
