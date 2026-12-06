import importlib.util
import json
import os
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "update_credentials", Path(__file__).resolve().parent.parent / "deploy" / "update_credentials.py"
)
assert _spec is not None and _spec.loader is not None
uc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(uc)


@pytest.fixture(autouse=True)
def allow_chown(monkeypatch):
    """write_paranoid chowns to root; tests run unprivileged."""
    monkeypatch.setattr(os, "chown", lambda *args, **kwargs: None)


# --- add_credential


def test_add_credential_writes_protected_file(tmp_path, monkeypatch):
    monkeypatch.setattr(uc, "get_autologin", lambda nation, password: "AUTOTOKEN12345678")
    pwfile = tmp_path / "pw.toml"
    pwfile.write_text('username = "Test Nation"\npassword = "hunter2"\n')
    credfile = tmp_path / "creds.json"

    assert uc.add_credential(str(credfile), str(pwfile), noninteractive=True) == 0

    stored = json.loads(credfile.read_text())
    assert stored == {"test_nation": "AUTOTOKEN12345678"}
    assert credfile.stat().st_mode & 0o777 == 0o600


def test_add_credential_merges_with_existing(tmp_path, monkeypatch):
    monkeypatch.setattr(uc, "get_autologin", lambda nation, password: "NEWTOKEN1234567890")
    credfile = tmp_path / "creds.json"
    credfile.write_text(json.dumps({"other_nation": "OLD-TOKEN"}))
    pwfile = tmp_path / "pw.toml"
    pwfile.write_text('username = "Test Nation"\npassword = "hunter2"\n')

    assert uc.add_credential(str(credfile), str(pwfile), noninteractive=True) == 0
    assert json.loads(credfile.read_text()) == {"other_nation": "OLD-TOKEN", "test_nation": "NEWTOKEN1234567890"}


def test_add_credential_noninteractive_without_password_fails(tmp_path, monkeypatch):
    def explode(nation, password):
        raise AssertionError("get_autologin must not run without credentials")

    monkeypatch.setattr(uc, "get_autologin", explode)
    assert uc.add_credential(str(tmp_path / "creds.json"), None, noninteractive=True) == 1


def test_add_credential_rejects_bad_password(tmp_path, monkeypatch):
    def denied(nation, password):
        raise PermissionError("Failed to authenticate with password!")

    monkeypatch.setattr(uc, "get_autologin", denied)
    pwfile = tmp_path / "pw.toml"
    pwfile.write_text('username = "test_nation"\npassword = "wrong"\n')
    assert uc.add_credential(str(tmp_path / "creds.json"), str(pwfile), noninteractive=True) == 1


# --- corrupt store protection


def test_add_credential_refuses_corrupt_store(tmp_path, monkeypatch):
    monkeypatch.setattr(uc, "get_autologin", lambda nation, password: "AUTOTOKEN12345678")
    credfile = tmp_path / "creds.json"
    credfile.write_text("{not json")
    pwfile = tmp_path / "pw.toml"
    pwfile.write_text('username = "Test Nation"\npassword = "hunter2"\n')

    assert uc.add_credential(str(credfile), str(pwfile), noninteractive=True) == uc.ExitCode.FILE_CORRUPT
    assert credfile.read_text() == "{not json"


def test_add_credential_refuses_non_object_store(tmp_path, monkeypatch):
    monkeypatch.setattr(uc, "get_autologin", lambda nation, password: "AUTOTOKEN12345678")
    credfile = tmp_path / "creds.json"
    credfile.write_text('["not", "an", "object"]')
    pwfile = tmp_path / "pw.toml"
    pwfile.write_text('username = "test_nation"\npassword = "hunter2"\n')

    assert uc.add_credential(str(credfile), str(pwfile), noninteractive=True) == uc.ExitCode.FILE_CORRUPT
    assert json.loads(credfile.read_text()) == ["not", "an", "object"]


def test_add_credential_treats_missing_store_as_fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(uc, "get_autologin", lambda nation, password: "AUTOTOKEN12345678")
    pwfile = tmp_path / "pw.toml"
    pwfile.write_text('username = "Test Nation"\npassword = "hunter2"\n')
    credfile = tmp_path / "creds.json"

    assert uc.add_credential(str(credfile), str(pwfile), noninteractive=True) == 0
    assert json.loads(credfile.read_text()) == {"test_nation": "AUTOTOKEN12345678"}


# --- input validation


def test_add_credential_rejects_invalid_nation(tmp_path, monkeypatch):
    def explode(nation, password):
        raise AssertionError("get_autologin must not run for an invalid nation name")

    monkeypatch.setattr(uc, "get_autologin", explode)
    pwfile = tmp_path / "pw.toml"
    pwfile.write_text('username = "Bad Nation!"\npassword = "hunter2"\n')
    credfile = tmp_path / "creds.json"

    assert uc.add_credential(str(credfile), str(pwfile), noninteractive=True) == 1
    assert not credfile.exists()


def test_add_credential_rejects_non_string_pwfile_fields(tmp_path, monkeypatch):
    def explode(nation, password):
        raise AssertionError("get_autologin must not run with non-string input")

    monkeypatch.setattr(uc, "get_autologin", explode)
    pwfile = tmp_path / "pw.toml"
    pwfile.write_text('username = 5\npassword = "hunter2"\n')
    credfile = tmp_path / "creds.json"

    assert uc.add_credential(str(credfile), str(pwfile), noninteractive=True) == 1
    assert not credfile.exists()


def test_add_credential_rejects_unexpected_token_format(tmp_path, monkeypatch):
    monkeypatch.setattr(uc, "get_autologin", lambda nation, password: "short")
    pwfile = tmp_path / "pw.toml"
    pwfile.write_text('username = "test_nation"\npassword = "hunter2"\n')
    credfile = tmp_path / "creds.json"

    assert uc.add_credential(str(credfile), str(pwfile), noninteractive=True) == 1
    assert not credfile.exists()


def test_add_credential_creates_lock_file_next_to_store(tmp_path, monkeypatch):
    monkeypatch.setattr(uc, "get_autologin", lambda nation, password: "AUTOTOKEN12345678")
    pwfile = tmp_path / "pw.toml"
    pwfile.write_text('username = "test_nation"\npassword = "hunter2"\n')
    credfile = tmp_path / "creds.json"

    uc.add_credential(str(credfile), str(pwfile), noninteractive=True)
    assert (tmp_path / ".credentials.lock").exists()


# --- atomic write


def test_write_paranoid_failure_preserves_target(tmp_path, monkeypatch):
    credfile = tmp_path / "creds.json"
    uc.write_paranoid(str(credfile), {"n": "AUTOTOKEN12345678"})
    original = credfile.read_text()

    def explode(data, file):
        raise RuntimeError("disk full")

    monkeypatch.setattr(uc.json, "dump", explode)
    with pytest.raises(RuntimeError, match="disk full"):
        uc.write_paranoid(str(credfile), {"other": "AUTOTOKEN12345678"})
    assert credfile.read_text() == original
    leftovers = [entry.name for entry in tmp_path.iterdir() if entry.name != "creds.json"]
    assert leftovers == []


def test_remove_credential_refuses_corrupt_store(tmp_path):
    credfile = tmp_path / "creds.json"
    credfile.write_text("{not json")

    assert uc.remove_credential(str(credfile), "Test Nation") == uc.ExitCode.FILE_CORRUPT
    assert credfile.read_text() == "{not json"


def test_remove_credential_rejects_invalid_nation(tmp_path):
    credfile = tmp_path / "creds.json"
    uc.write_paranoid(str(credfile), {"other": "AUTOTOKEN12345678"})

    assert uc.remove_credential(str(credfile), "Bad Nation!") == 1
    assert json.loads(credfile.read_text()) == {"other": "AUTOTOKEN12345678"}


# --- remove_credential


def test_remove_credential_existing(tmp_path):
    credfile = tmp_path / "creds.json"
    uc.write_paranoid(str(credfile), {"test_nation": "T1", "other": "T2"})
    assert uc.remove_credential(str(credfile), "Test Nation") == 0
    assert json.loads(credfile.read_text()) == {"other": "T2"}


def test_remove_credential_unknown_is_noop(tmp_path):
    credfile = tmp_path / "creds.json"
    uc.write_paranoid(str(credfile), {"other": "T2"})
    assert uc.remove_credential(str(credfile), "ghost") == 0
    assert json.loads(credfile.read_text()) == {"other": "T2"}
