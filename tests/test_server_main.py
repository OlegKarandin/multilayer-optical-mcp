import json
import sys
from types import SimpleNamespace

import pytest

from multilayer_optical_mcp import server
from multilayer_optical_network.state_file import dump_state, topology_fingerprint
from multilayer_optical_network.testing import TOPOLOGY, _built


def test_server_main_rejects_state_without_topology(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["multilayer-optical-mcp", "--state", "s.json"])
    with pytest.raises(SystemExit) as exc:
        server.main()
    assert exc.value.code != 0
    assert "--topology" in capsys.readouterr().err


def test_server_main_reports_a_fingerprint_mismatch_without_a_traceback(
        monkeypatch, tmp_path, capsys):
    # The usual cause: the topology was rebuilt and the state file was not.
    other = tmp_path / "other.json"
    changed = json.loads(json.dumps(TOPOLOGY))
    changed["graph"]["edges"][0]["length_km"] = 999.0
    other.write_text(json.dumps(changed), encoding="utf-8")

    state = tmp_path / "state.json"
    doc = dump_state(_built(), fingerprint=topology_fingerprint(TOPOLOGY), meta={})
    state.write_text(json.dumps(doc), encoding="utf-8")

    monkeypatch.setattr(sys, "argv", [
        "multilayer-optical-mcp", "--topology", str(other), "--state", str(state)])
    with pytest.raises(SystemExit) as exc:
        server.main()
    assert exc.value.code != 0
    err = capsys.readouterr().err
    assert "sha256:" in err
    assert str(other) in err and str(state) in err
    assert "Traceback" not in err


TOPOLOGY_TEXT = json.dumps(TOPOLOGY)
BAD_STATE = json.dumps(dump_state(
    _built(), fingerprint=topology_fingerprint(TOPOLOGY), meta={}) | {"ip_links": ["x"]})


@pytest.mark.parametrize("topology, state, blamed", [
    (None, None, "topology.json"),
    ("{not json", None, "topology.json"),
    ("[]", None, "topology.json"),
    ('{"nodes": []}', None, "topology.json"),
    ('{"graph": {"nodes": [{"id": "a"}], "edges": [{"src": "a"}]}}', None, "topology.json"),
    (TOPOLOGY_TEXT, None, "state.json"),
    (TOPOLOGY_TEXT, "{not json", "state.json"),
    (TOPOLOGY_TEXT, "[]", "state.json"),
    (TOPOLOGY_TEXT, BAD_STATE, "state.json"),
], ids=["no topology", "topology not JSON", "topology a list", "no graph", "incomplete edge",
        "no state", "state not JSON", "state a list", "bad state record"])
def test_server_main_names_the_file_it_cannot_load(
        monkeypatch, tmp_path, capsys, topology, state, blamed):
    """None: the file does not exist."""
    argv = ["multilayer-optical-mcp"]
    for name, text in (("topology", topology), ("state", state)):
        path = tmp_path / f"{name}.json"
        if text is not None:
            path.write_text(text, encoding="utf-8")
        if name == "topology" or blamed == "state.json":
            argv += [f"--{name}", str(path)]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as exc:
        server.main()
    assert exc.value.code == 2
    assert blamed in capsys.readouterr().err


# ------------------------------------------------------------------ --real

def run_main(monkeypatch, tmp_path, *switches, real=None):
    """Run main() on the ring topology without starting the server. `real` is the text of
    real.json; None: the file does not exist. Returns what build_app was called with."""
    (tmp_path / "topology.json").write_text(TOPOLOGY_TEXT, encoding="utf-8")
    if real is not None:
        (tmp_path / "real.json").write_text(real, encoding="utf-8")
    built = {}

    def build_app(**kwargs):
        built.update(kwargs)
        return SimpleNamespace(run=lambda: None)
    monkeypatch.setattr(server, "build_app", build_app)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["multilayer-optical-mcp", *switches])
    server.main()
    return built


ON_TOPOLOGY = ("--topology", "topology.json")


def test_without_real_there_is_no_real_network(monkeypatch, tmp_path):
    built = run_main(monkeypatch, tmp_path, *ON_TOPOLOGY)
    assert (built["real"], built["real_controls"]) == (None, False)


@pytest.mark.parametrize("switches, controls", [((), False), (("--real-controls",), True)])
def test_real_starts_with_what_the_file_says(monkeypatch, tmp_path, switches, controls):
    built = run_main(monkeypatch, tmp_path, *ON_TOPOLOGY, "--real", "real.json", *switches,
                     real='{"failed_assets": ["roadm_a"]}')
    assert built["real"].status().failed_assets == ("roadm_a",)
    assert built["model"].failed_assets() == frozenset()
    assert built["real_controls"] is controls


@pytest.mark.parametrize("switches, real, told", [
    (("--real", "real.json"), "{}", "--topology"),
    ((*ON_TOPOLOGY, "--real-controls"), None, "--real"),
    ((*ON_TOPOLOGY, "--real", "real.json"), None, "real.json"),
    ((*ON_TOPOLOGY, "--real", "real.json"), "{not json", "real.json"),
    ((*ON_TOPOLOGY, "--real", "real.json"), '{"extra_loss_db": {"typo": 1}}', "real.json"),
    ((*ON_TOPOLOGY, "--real", "real.json"), '{"extra_los_db": {}}', "real.json"),
], ids=["no topology", "controls alone", "no file", "not JSON", "unknown fiber", "unknown key"])
def test_a_wrong_use_of_real_ends_with_a_message(monkeypatch, tmp_path, capsys, switches, real, told):
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, tmp_path, *switches, real=real)
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert told in err.splitlines()[-1]
    assert "Traceback" not in err and "unrecognized" not in err


def test_a_real_file_that_vanishes_ends_with_a_message(monkeypatch, tmp_path, capsys):
    def vanished(*_):
        raise FileNotFoundError("real.json is gone")
    monkeypatch.setattr(server, "load_real_network", vanished)
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, tmp_path, *ON_TOPOLOGY, "--real", "real.json", real="{}")
    assert exc.value.code == 2 and "real.json" in capsys.readouterr().err
