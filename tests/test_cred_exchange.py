import importlib.util
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError, URLError

import pytest

_spec = importlib.util.spec_from_file_location(
    "cred_exchange", Path(__file__).resolve().parent.parent / "deploy" / "shared_credentials" / "cred_exchange.py"
)
assert _spec is not None and _spec.loader is not None
exchange = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(exchange)


class FakeResponse:
    def __init__(self, headers: dict[str, str]):
        self.headers = headers
        self.status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def fake_result(returncode: int):
    return SimpleNamespace(returncode=returncode)


# --- normalize_nation


def test_normalize_nation():
    assert exchange.normalize_nation("  Test Nation ") == "test_nation"


def test_nation_pattern_rejects_invalid():
    assert not exchange.NATION_PATTERN.match("Bad Nation!")
    assert not exchange.NATION_PATTERN.match("with-dash")
    assert exchange.NATION_PATTERN.match("the_west_pacific_master_dispatch")


# --- request_autologin


def test_request_autologin_returns_token(monkeypatch):
    monkeypatch.setattr(exchange, "urlopen", lambda request, timeout: FakeResponse({"X-Autologin": "tok" * 8}))
    assert exchange.request_autologin("test_nation", "pw") == "tok" * 8


def test_request_autologin_sends_password_header(monkeypatch):
    seen = {}

    def capture(request, timeout):
        seen["url"] = request.full_url
        seen["headers"] = dict(request.header_items())
        return FakeResponse({"X-Autologin": "tok" * 8})

    monkeypatch.setattr(exchange, "urlopen", capture)
    exchange.request_autologin("test_nation", "hunter2")
    assert "q=ping" in seen["url"] and "nation=test_nation" in seen["url"]
    assert seen["headers"].get("X-password") == "hunter2"


def test_request_autologin_wrong_password(monkeypatch):
    def denied(request, timeout):
        raise HTTPError("http://api.invalid", 403, "Forbidden", None, None)

    monkeypatch.setattr(exchange, "urlopen", denied)
    with pytest.raises(PermissionError):
        exchange.request_autologin("test_nation", "pw")


def test_request_autologin_api_error(monkeypatch):
    def server_error(request, timeout):
        raise HTTPError("http://api.invalid", 503, "Busy", None, None)

    monkeypatch.setattr(exchange, "urlopen", server_error)
    with pytest.raises(RuntimeError, match="503"):
        exchange.request_autologin("test_nation", "pw")


def test_request_autologin_unreachable(monkeypatch):
    def unreachable(request, timeout):
        raise URLError("connection refused")

    monkeypatch.setattr(exchange, "urlopen", unreachable)
    with pytest.raises(RuntimeError, match="Could not reach"):
        exchange.request_autologin("test_nation", "pw")


def test_request_autologin_missing_token(monkeypatch):
    monkeypatch.setattr(exchange, "urlopen", lambda request, timeout: FakeResponse({}))
    with pytest.raises(RuntimeError, match="did not return"):
        exchange.request_autologin("test_nation", "pw")


# --- prompts


def test_prompt_nation_accepts_and_normalizes(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _prompt: "Test Nation")
    assert exchange.prompt_nation() == "test_nation"


def test_prompt_nation_retries_then_accepts(monkeypatch, capsys):
    answers = iter(["Bad Nation!", "test_nation"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    assert exchange.prompt_nation() == "test_nation"
    assert "lowercase" in capsys.readouterr().err


def test_prompt_nation_eof_aborts(monkeypatch):
    def raise_eof(_prompt):
        raise EOFError

    monkeypatch.setattr("builtins.input", raise_eof)
    assert exchange.prompt_nation() is None


def test_prompt_password_match(monkeypatch):
    answers = iter(["hunter2", "hunter2"])
    monkeypatch.setattr("getpass.getpass", lambda _prompt: next(answers))
    assert exchange.prompt_password() == "hunter2"


def test_prompt_password_mismatch_retries_then_aborts(monkeypatch):
    answers = iter(["a", "b", "c", "d", "e", "f"])
    monkeypatch.setattr("getpass.getpass", lambda _prompt: next(answers))
    assert exchange.prompt_password() is None


def test_prompt_password_empty_aborts(monkeypatch):
    monkeypatch.setattr("getpass.getpass", lambda _prompt: "")
    assert exchange.prompt_password() is None


# --- main flow


def test_main_hands_token_to_sudo_via_stdin(monkeypatch):
    monkeypatch.setattr(exchange, "prompt_nation", lambda: "test_nation")
    monkeypatch.setattr(exchange, "prompt_password", lambda: "hunter2")
    monkeypatch.setattr(exchange, "request_autologin", lambda nation, password: "tok" * 8)
    calls = {}

    def fake_run(argv, **kwargs):
        calls["argv"] = argv
        calls["input"] = kwargs.get("input")
        return fake_result(0)

    monkeypatch.setattr(exchange.subprocess, "run", fake_run)
    assert exchange.main() == 0
    assert calls["argv"] == ["/usr/bin/sudo", "-n", exchange.SHIM_PATH]
    assert calls["input"] == "test_nation\n" + "tok" * 8 + "\n"


def test_main_propagates_sudo_failure(monkeypatch):
    monkeypatch.setattr(exchange, "prompt_nation", lambda: "test_nation")
    monkeypatch.setattr(exchange, "prompt_password", lambda: "hunter2")
    monkeypatch.setattr(exchange, "request_autologin", lambda nation, password: "tok" * 8)
    monkeypatch.setattr(exchange.subprocess, "run", lambda *a, **kw: fake_result(2))
    assert exchange.main() == 2


def test_main_aborts_when_prompts_declined(monkeypatch):
    monkeypatch.setattr(exchange, "prompt_nation", lambda: None)
    monkeypatch.setattr(exchange.subprocess, "run", lambda *a, **kw: pytest.fail("sudo must not run"))
    assert exchange.main() == 1
