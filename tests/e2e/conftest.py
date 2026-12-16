"""A packed operating state on the 17-node German network, built with real GNPy
(about a minute), shared by the end-to-end tests."""
import os

import pytest

from multilayer_optical_network.data import reference_topology
from multilayer_optical_network.model.allocation import make_adapter_evaluator
from multilayer_optical_network.model.modes import default_modes
from multilayer_optical_network.model.qot_results import QoTCache, QoTResultStore
from multilayer_optical_network.model.scenario import build_operating_network
from multilayer_optical_network.topology_loader import load_model_from_topology_file


@pytest.fixture(scope="session")
def german17_model():
    if not os.environ.get("OPTICAL_NET_RUN_GNPY_E2E"):
        pytest.skip("slow real-GNPy build; set OPTICAL_NET_RUN_GNPY_E2E=1 to run")
    model = load_model_from_topology_file(reference_topology("german_17"), modes=default_modes())
    store = QoTResultStore()
    qot = make_adapter_evaluator(model, store, cache=QoTCache())
    return build_operating_network(
        model, seed=0, qot=qot, target_mean_util=0.4, max_util_cap=0.95,
        max_iters=10, store=store).model
