import json
import socket
from pathlib import Path
from types import SimpleNamespace

import pytest

from autodispatcher import AppConfig

API_URL = "https://api.invalid/cgi-bin/api.cgi"
FAKE_AUTOLOGIN = "fake-autologin-token"


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch):
    """Fail loudly if any test tries to open a network connection."""

    def forbidden(*args, **kwargs):
        raise AssertionError("Test attempted a network connection")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)


@pytest.fixture
def app_config(tmp_path: Path) -> AppConfig:
    dispatches = tmp_path / "dispatches"
    templates = tmp_path / "templates"
    data = tmp_path / "data"
    for directory in (dispatches, templates, data / "generated"):
        directory.mkdir(parents=True)
    creds = tmp_path / "creds.json"
    creds.write_text(json.dumps({"test_nation": FAKE_AUTOLOGIN}))
    return AppConfig(
        dispatch_directory=str(dispatches),
        templates_directory=str(templates),
        data_directory=str(data),
        state_path=str(tmp_path / "state.json"),
        credentials_path=str(creds),
        api_url=API_URL,
        user_agent="pytest-agent",
        default_nation="test_nation",
        default_region="test_region",
    )


class FakeResponse:
    def __init__(
        self, text: str = "ok", status_code: int = 200, headers: dict[str, str] | None = None, method: str = "GET"
    ):
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}
        self.request = SimpleNamespace(method=method, url="https://api.invalid/requested")


class FakeSession:
    def __init__(self, responses: list[FakeResponse] | None = None):
        self.headers: dict[str, str] = {}
        self.calls: list[dict] = []
        self.responses = list(responses or [])

    def get(self, url, params=None, headers=None):
        self.calls.append({"method": "GET", "url": url, "params": params, "headers": headers})
        if self.responses:
            return self.responses.pop(0)
        return FakeResponse()

    def post(self, url, data=None, headers=None):
        self.calls.append({"method": "POST", "url": url, "params": data, "headers": headers})
        if self.responses:
            return self.responses.pop(0)
        return FakeResponse(method="POST")


@pytest.fixture
def response_factory():
    return FakeResponse


@pytest.fixture
def session_factory():
    return FakeSession
