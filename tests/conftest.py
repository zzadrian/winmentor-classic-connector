import json
from copy import deepcopy
from pathlib import Path

import pytest

from winmentor_connector.config import Config
from winmentor_connector.journal import Journal
from winmentor_connector.models import Request

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    """The waits between DocImpServer sessions are real seconds on Windows; none in tests."""
    monkeypatch.setattr("winmentor_connector.adapter.READBACK_PAUSE_SECONDS", 0)
    monkeypatch.setattr("winmentor_connector.windows.VENDOR_EXIT_WAIT_SECONDS", 0)
    monkeypatch.setattr("winmentor_connector.windows.VENDOR_EXIT_POLL_SECONDS", 0)


@pytest.fixture
def config_data(tmp_path):
    data = json.loads((ROOT / "examples/config.mock.json").read_text())
    data["state_dir"] = str(tmp_path / "state")
    data["companies"][0]["allow_replacements"] = True
    Journal(Config.parse(data), initialize=True).close()
    return data


@pytest.fixture
def config(config_data):
    return Config.parse(config_data)


@pytest.fixture
def request_data():
    return json.loads((ROOT / "examples/incoming-delivery.json").read_text())


@pytest.fixture
def job(request_data):
    return Request.parse(request_data)


def change(job, **changes):
    data = deepcopy(job.wire())
    data.update(changes)
    return Request.parse(data)


@pytest.fixture
def fiscal_config(tmp_path):
    """A company that names suppliers by fiscal code, as replacements require (0.1.11)."""
    data = json.loads((ROOT / "examples/config.mock.json").read_text())
    data["state_dir"] = str(tmp_path / "fiscal-state")
    data["companies"][0]["allow_replacements"] = True
    data["companies"][0]["partner_id"] = "CodFiscal"
    config = Config.parse(data)
    Journal(config, initialize=True).close()
    return config
