import importlib.util
import io
import json
import stat
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest

_spec = importlib.util.spec_from_file_location(
    "cred_shim", Path(__file__).resolve().parent.parent / "deploy" / "shared_credentials" / "cred_shim.py"
)
assert _spec is not None and _spec.loader is not None
shim = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(shim)


class FakeResponse:
    def __init__(self, status: int = 200):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.fixture(autouse=True)
def isolate_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(shim, "CREDENTIALS_PATH", str(tmp_path / "credentials.json"))
    monkeypatch.setattr(shim, "LOCK_PATH", str(tmp_path / "credentials.lock"))
    return tmp_path


# --- parse_stdin


def test_parse_stdin_reads_nation_and_token():
    assert shim.parse_stdin(io.StringIO("test_nation\nsome-token-1234\n")) == ("test_nation", "some-token-1234")


def test_parse_stdin_strips_whitespace():
    assert shim.parse_stdin(io.StringIO("  test_nation \n some-token-1234 \n")) == (
        "test_nation",
        "some-token-1234",
    )


def test_parse_stdin_rejects_wrong_line_count():
    with pytest.raises(ValueError, match="exactly two lines"):
        shim.parse_stdin(io.StringIO("test_nation\n"))
    with pytest.raises(ValueError, match="exactly two lines"):
        shim.parse_stdin(io.StringIO("test_nation\ntoken\nextra\n"))


def test_parse_stdin_rejects_empty_lines():
    with pytest.raises(ValueError):
        shim.parse_stdin(io.StringIO("\nsome-token-1234\n"))


# --- verify_token


def test_verify_token_accepts_valid(monkeypatch):
    monkeypatch.setattr(shim, "urlopen", lambda request, timeout: FakeResponse(200))
    assert shim.verify_token("test_nation", "t" * 16) == (True, None)


def test_verify_token_rejects_denied(monkeypatch):
    def denied(request, timeout):
        raise HTTPError("http://api.invalid", 403, "Forbidden", None, None)

    monkeypatch.setattr(shim, "urlopen", denied)
    verified, reason = shim.verify_token("test_nation", "t" * 16)
    assert not verified and "rejected" in reason


def test_verify_token_reports_transient_api_error(monkeypatch):
    def server_error(request, timeout):
        raise HTTPError("http://api.invalid", 503, "Busy", None, None)

    monkeypatch.setattr(shim, "urlopen", server_error)
    verified, reason = shim.verify_token("test_nation", "t" * 16)
    assert not verified and "retry later" in reason


def test_verify_token_reports_unreachable(monkeypatch):
    def unreachable(request, timeout):
        raise URLError("connection refused")

    monkeypatch.setattr(shim, "urlopen", unreachable)
    verified, reason = shim.verify_token("test_nation", "t" * 16)
    assert not verified and "Could not reach" in reason


def test_verify_token_sends_autologin_header(monkeypatch):
    seen = {}

    def capture(request, timeout):
        seen["url"] = request.full_url
        seen["headers"] = dict(request.header_items())
        return FakeResponse(200)

    monkeypatch.setattr(shim, "urlopen", capture)
    shim.verify_token("test_nation", "t" * 16)
    assert "q=ping" in seen["url"] and "nation=test_nation" in seen["url"]
    assert seen["headers"].get("X-autologin") == "t" * 16


# --- update_credentials


def test_update_credentials_merges_and_sets_mode(isolate_paths):
    path = isolate_paths / "credentials.json"
    path.write_text(json.dumps({"other_nation": "old-token-old-token"}))
    assert shim.update_credentials(str(path), "test_nation", "t" * 16) == shim.ExitCode.OK
    stored = json.loads(path.read_text())
    assert stored == {"other_nation": "old-token-old-token", "test_nation": "t" * 16}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_update_credentials_creates_missing_file(isolate_paths):
    path = isolate_paths / "credentials.json"
    assert shim.update_credentials(str(path), "test_nation", "t" * 16) == shim.ExitCode.OK
    assert json.loads(path.read_text()) == {"test_nation": "t" * 16}


def test_update_credentials_replaces_stale_token(isolate_paths):
    path = isolate_paths / "credentials.json"
    path.write_text(json.dumps({"test_nation": "old"}))
    assert shim.update_credentials(str(path), "test_nation", "t" * 16) == shim.ExitCode.OK
    assert json.loads(path.read_text()) == {"test_nation": "t" * 16}


def test_update_credentials_refuses_corrupt_store(isolate_paths):
    path = isolate_paths / "credentials.json"
    path.write_text("{not json")
    assert shim.update_credentials(str(path), "test_nation", "t" * 16) == shim.ExitCode.CORRUPT
    assert path.read_text() == "{not json"


def test_update_credentials_refuses_non_object_store(isolate_paths):
    path = isolate_paths / "credentials.json"
    path.write_text('["not", "an", "object"]')
    assert shim.update_credentials(str(path), "test_nation", "t" * 16) == shim.ExitCode.CORRUPT


# --- main


def test_main_stores_verified_token(isolate_paths, monkeypatch):
    monkeypatch.setenv("SUDO_USER", "invoker")
    monkeypatch.setattr("os.geteuid", lambda: 0)
    monkeypatch.setattr("sys.argv", ["dispatch-cred-shim"])
    monkeypatch.setattr("sys.stdin", io.StringIO("test_nation\nabcd1234ef567890abcd\n"))
    monkeypatch.setattr(shim, "verify_token", lambda nation, token: (True, None))
    assert shim.main() == shim.ExitCode.OK
    stored = json.loads((isolate_paths / "credentials.json").read_text())
    assert stored == {"test_nation": "abcd1234ef567890abcd"}


def test_main_rejects_non_root(isolate_paths, monkeypatch):
    monkeypatch.setattr("os.geteuid", lambda: 1234)
    monkeypatch.setattr("sys.argv", ["dispatch-cred-shim"])
    assert shim.main() == shim.ExitCode.USAGE


def test_main_rejects_arguments(isolate_paths, monkeypatch):
    monkeypatch.setattr("os.geteuid", lambda: 0)
    monkeypatch.setattr("sys.argv", ["dispatch-cred-shim", "extra"])
    monkeypatch.setattr("sys.stdin", io.StringIO("test_nation\nabcd1234ef567890abcd\n"))
    assert shim.main() == shim.ExitCode.USAGE


def test_main_rejects_bad_nation(isolate_paths, monkeypatch):
    monkeypatch.setattr("os.geteuid", lambda: 0)
    monkeypatch.setattr("sys.argv", ["dispatch-cred-shim"])
    monkeypatch.setattr("sys.stdin", io.StringIO("Bad Nation!\nabcd1234ef567890abcd\n"))
    assert shim.main() == shim.ExitCode.USAGE
    assert not (isolate_paths / "credentials.json").exists()


def test_main_rejects_bad_token(isolate_paths, monkeypatch):
    monkeypatch.setattr("os.geteuid", lambda: 0)
    monkeypatch.setattr("sys.argv", ["dispatch-cred-shim"])
    monkeypatch.setattr("sys.stdin", io.StringIO("test_nation\nnot a token!\n"))
    assert shim.main() == shim.ExitCode.USAGE


def test_main_does_not_store_unverified_token(isolate_paths, monkeypatch):
    monkeypatch.setattr("os.geteuid", lambda: 0)
    monkeypatch.setattr("sys.argv", ["dispatch-cred-shim"])
    monkeypatch.setattr("sys.stdin", io.StringIO("test_nation\nabcd1234ef567890abcd\n"))
    monkeypatch.setattr(shim, "verify_token", lambda nation, token: (False, "NationStates rejected it"))
    assert shim.main() == shim.ExitCode.VERIFY
    assert not (isolate_paths / "credentials.json").exists()
