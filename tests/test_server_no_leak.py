"""Where the real network has a hidden loss must not show in any answer.

For every tool that works on the model, the answer is the same with and without a hidden loss.
A new tool without a row in CALLS (or in REAL_TOOLS, if it reads the real network on purpose)
fails here."""
import asyncio
import json
import os
import re
import sys

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from multilayer_optical_mcp.server import build_app
from multilayer_optical_network.gnpy_adapter.synthesize import clear_network_cache
from multilayer_optical_network.model.assets import SRLG
from multilayer_optical_network.model.ip_assets import Service
from multilayer_optical_network.model.real_network import RealNetwork
from multilayer_optical_network.state_file import dump_state, topology_fingerprint
from multilayer_optical_network.testing import TOPOLOGY, _built
from tests.conftest import HIGHEST_MODE, LOWEST_MODE, _app_with_spans, call_tool, channel, current, light

REAL_TOOLS = {"measure_lightpaths", "get_real_status", "sync_failures",
              "real_set_extra_loss", "real_fail", "real_repair"}
# lpAB is down, lpAC only weaker: some answers show nothing but up and down, others need
# a lightpath that still works.
HIDDEN = {"f_omsAB": 30.0, "f_omsAC": 3.0}

QOT = {"oms_sequence": ["omsAB"], "direction": "forward", "mode_id": LOWEST_MODE,
       "loading_channels": [channel()]}
DEMAND = {"id": "d", "src": "A", "dst": "B", "demand_gbps": 10.0}
NEW = {"lightpath": {"id": "lpNew", "oms_sequence": ["omsAB"], "mode_id": LOWEST_MODE,
                     "center_freq_hz": 193.5e12},
       "ip_link": {"id": "ip-lpNew", "a_router": "rA", "z_router": "rB"}}
PLAN = {"ops": [{"op": "provision_lightpath", **NEW}]}
REROUTE = {"service_id": "svc", "ip_path": ["ip-lpAC", "ip-lpCB"]}

# One valid call for every tool that works on the model. <saved>, <worse> and <result> stand
# for the ids that `prepared_app` makes.
CALLS: dict[str, dict] = {
    "get_transceiver_modes": {},
    "snapshot_create": {},
    "snapshot_branch": {"parent_id": "<saved>"},
    "snapshot_restore": {"snapshot_id": "<saved>"},
    "snapshot_diff": {"a_id": "<saved>", "b_id": "<worse>"},
    "compute_qot": QOT,
    "recompute_qot_under_loading": {"loading_channels": [channel(), channel(193.6e12)]},
    "get_qot_breakdown": {"result_id": "<result>"},
    "get_topology": {},
    "get_lightpaths": {},
    "get_services": {},
    "get_traffic_matrix": {},
    "get_ip_topology": {},
    "get_grooming_map": {},
    "get_affected_services": {"asset_id": "f_omsAB"},
    "simulate_ip_routing": {},
    "reroute_service": REROUTE,
    "list_srlgs": {},
    "get_srlg_members": {"srlg_id": "srlg"},
    "define_risk_group": {"rg_id": "rg2", "asset_ids": ["f_omsAB"]},
    "list_risk_groups": {},
    "get_risk_group": {"rg_id": "rg"},
    "get_exposure": {"service_id": "svc", "risk_group_id": "rg"},
    "compute_paths": {"src": "A", "dst": "B"},
    "check_disjointness": {"path_a": ["omsAB"], "path_b": ["omsAC", "omsCB"]},
    "compute_disjoint_paths": {"src": "A", "dst": "B"},
    "check_spectrum_feasibility": {"path": ["omsAB"], "center_freq_hz": 193.5e12},
    "solve_rsa": {"demands": [DEMAND]},
    "solve_allocation": {"demands": [DEMAND], "spare_inventory": {}},
    "whatif_margin_threshold_sweep": {"threshold_db": 100.0},
    "whatif_max_feasible_mode": {},
    "inject_degradation": {"asset_id": "f_omsAB", "loss_delta": 1.0},
    "inject_failure": {"asset_ids": ["f_omsAC"]},
    "whatif_sensitivity": {"state_a": "<saved>", "state_b": "<worse>", **QOT},
    "compute_restoration": {"service_id": "svc"},
    "validate_plan": {"plan": PLAN},
    "provision_lightpath": NEW,
    "teardown_lightpath": {"lightpath_id": "lpCB"},
    "set_modulation_format": {"lightpath_id": "lpAB", "mode_id": HIGHEST_MODE},
    "commit_plan": {"plan": PLAN, "dry_run": False, "confirm": True},
    "route_service": {"service_id": "svc"},
    "evaluate_objective": {},
    "reconcile": {"intended_snapshot_id": "<saved>"},
}
TAKES_LIVE = ["provision_lightpath", "reroute_service", "set_modulation_format",
              "teardown_lightpath"]


def prepared_app(hidden):
    """A fresh lit triangle with a real network that has the loss *hidden* and has been read,
    and the ids for the placeholders in CALLS."""
    base = _app_with_spans(("A", "B"), ("A", "C"), ("C", "B"))
    light(base, "lpAB", oms=("omsAB",), ends=("rA", "rB"))
    light(base, "lpAC", oms=("omsAC",), ends=("rA", "rC"))
    light(base, "lpCB", oms=("omsCB",), ends=("rC", "rB"))
    model = current(base)
    model.add_service(Service("svc", "rA", "rB", 10.0, working_path=("ip-lpAB",)))
    model.add_srlg(SRLG("srlg", ("f_omsAB",)))
    model.define_risk_group("rg", ("f_omsAB",))
    app = build_app(model=model, real=RealNetwork(model), real_controls=True)
    call_tool(app, "real_set_extra_loss", extra_loss_db=hidden)
    call_tool(app, "measure_lightpaths")
    call_tool(app, "get_real_status")
    ids = {"<saved>": call_tool(app, "snapshot_create")["id"]}
    call_tool(app, "inject_degradation", asset_id="f_omsAC", loss_delta=1.0)
    ids["<worse>"] = call_tool(app, "snapshot_create")["id"]
    call_tool(app, "snapshot_restore", snapshot_id=ids["<saved>"])
    ids["<result>"] = call_tool(app, "compute_qot", **QOT)["result_id"]
    return app, ids


def answer(app, ids, tool, args):
    """The answer as text, with the random ids replaced."""
    text = json.dumps(args)
    for placeholder, value in ids.items():
        text = text.replace(placeholder, value)
    out = call_tool(app, tool, **json.loads(text))
    if isinstance(out, dict):       # the row must be a valid call, or it proves nothing
        assert "error" not in out and out.get("ok") is not False, out
        assert out.get("status") != "rejected", out
    return re.sub(r"\b[0-9a-f]{32}\b", "ID", json.dumps(out, sort_keys=True, default=str))


def test_every_tool_has_a_row():
    app, _ = prepared_app({})
    assert set(CALLS) | REAL_TOOLS == set(app._tool_manager._tools)
    assert not set(CALLS) & REAL_TOOLS


def test_every_tool_that_can_change_the_real_network_is_also_tried_live():
    app, _ = prepared_app({})
    assert TAKES_LIVE == sorted(name for name, tool in app._tool_manager._tools.items()
                                if "live" in tool.parameters["properties"])


@pytest.mark.parametrize("tool, args", [
    *(pytest.param(tool, CALLS[tool], id=tool) for tool in sorted(CALLS)),
    *(pytest.param(tool, {**CALLS[tool], "live": True}, id=f"{tool}-live")
      for tool in TAKES_LIVE),
])
def test_a_hidden_loss_changes_no_answer_of_the_model(tool, args):
    plain, hiding = prepared_app({}), prepared_app(HIDDEN)
    assert answer(*hiding, tool, args) == answer(*plain, tool, args)
    # Nor does it change what the call leaves behind, also after the failures are passed on.
    for app, _ in (plain, hiding):
        call_tool(app, "sync_failures")
    for reading in ("get_topology", "get_lightpaths"):
        assert answer(*hiding, reading, {}) == answer(*plain, reading, {})


NAMES_THE_SPAN = ("f_omsAB", "boost_omsAB", "pre_omsAB")


@pytest.mark.parametrize("loss", [3.0, 30.0])
def test_the_real_answers_do_not_name_the_fibre(loss):
    app, _ = prepared_app({"f_omsAB": loss})
    answers = {tool: call_tool(app, tool)
               for tool in ("measure_lightpaths", "get_real_status", "sync_failures")}
    reading = {m["lightpath_id"]: m for m in answers["measure_lightpaths"]}
    assert reading["lpAB"]["gsnr_db"] < reading["lpAC"]["gsnr_db"]      # the loss is there
    assert not [name for name in NAMES_THE_SPAN if name in json.dumps(answers)]


@pytest.mark.parametrize("live", [False, True])
def test_a_refusal_does_not_name_the_fibre(live):
    app, ids = prepared_app({"f_omsAB": 30.0})
    other = {**NEW["lightpath"], "id": "lpOther"}       # on the channel that NEW wants
    call_tool(app, "provision_lightpath", lightpath=other, live=True)
    call_tool(app, "snapshot_restore", snapshot_id=ids["<saved>"])
    refused = (call_tool(app, "provision_lightpath", **NEW, live=True) if live else
               call_tool(app, "commit_plan", plan=PLAN, dry_run=False, confirm=True))
    assert "in use" in json.dumps(refused, default=str)
    assert not [name for name in NAMES_THE_SPAN if name in json.dumps(refused, default=str)]


def test_the_log_does_not_name_an_element(caplog, capfd):
    """GNPy warns by name about an amplifier that cannot make up for a loss."""
    app, _ = prepared_app({"f_omsAB": 28.3})
    call_tool(app, "measure_lightpaths")
    written = caplog.text + "".join(capfd.readouterr())
    assert not [name for name in NAMES_THE_SPAN if name in written]


def test_a_guess_of_the_hidden_loss_leaves_the_same_log_as_any_other(caplog):
    """GNPy writes to the log for a network it builds, and nothing for one it finds built. So
    a what-if must not find what was built for the real network: silence would confirm the
    guess."""
    clear_network_cache()
    app, ids = prepared_app({"f_omsAB": 3.0})
    logs = {}
    for name in ("AB", "AC", "CB"):
        caplog.clear()
        call_tool(app, "inject_degradation", asset_id=f"f_oms{name}", loss_delta=3.0)
        logs[name] = caplog.text.replace(f"oms{name}", "oms")
        call_tool(app, "snapshot_restore", snapshot_id=ids["<saved>"])
    assert logs["AB"] and logs["AB"] == logs["AC"] == logs["CB"]


def test_a_running_server_writes_nothing_that_names_an_element(tmp_path):
    """The same over stdio, where a client may keep what the server writes to stderr."""
    files = {"topology": TOPOLOGY,
             "state": dump_state(_built(), fingerprint=topology_fingerprint(TOPOLOGY), meta={}),
             "real": {"extra_loss_db": {"fiber_a_b_0": 30.0}}}
    args = ["-c", "from multilayer_optical_mcp.server import main; main()"]
    for name, content in files.items():
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(content), encoding="utf-8")
        args += [f"--{name}", str(path)]
    server = StdioServerParameters(command=sys.executable, args=args, env={
        **os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)})

    async def measure(errlog):
        async with stdio_client(server, errlog=errlog) as streams, ClientSession(*streams) as client:
            await client.initialize()
            names = {tool.name for tool in (await client.list_tools()).tools}
            answers = [(await client.call_tool(name)).model_dump_json()
                       for name in ("measure_lightpaths", "get_real_status")]
            return names, "".join(answers)

    with open(tmp_path / "stderr.txt", "w+", encoding="utf-8") as errlog:
        names, answers = asyncio.run(measure(errlog))
        errlog.seek(0)
        written = errlog.read()
    assert not [name for name in names if name.startswith("real_")]
    assert "lp-cand-d0000-0" in answers
    assert not [name for name in ("fiber_a_b", "amp_a_b") if name in answers + written]
