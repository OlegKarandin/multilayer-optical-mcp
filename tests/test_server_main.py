import json
import sys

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
