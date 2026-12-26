import pytest

from tradebrain.data import synthetic
from tradebrain.workspace import Workspace


@pytest.fixture(autouse=True)
def one_process(monkeypatch):
    monkeypatch.setattr(Workspace, "luck_processes", 0)


@pytest.fixture
def ws(tmp_path):
    workspace = Workspace(tmp_path)
    yield workspace
    workspace.memory.close()


@pytest.fixture
def market(ws):
    """A workspace with a small synthetic universe called 'sim'."""
    ws.create("sim", [synthetic(f"S{i}", i, n=900) for i in range(2)], "synthetic", "1d")
    return ws
