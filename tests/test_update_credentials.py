import importlib.util
import json
import os
import tomllib
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "update_credentials", Path(__file__).resolve().parent.parent / "deploy" / "update_credentials.py"
)
uc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(uc)


@pytest.fixture(autouse=True)
def allow_chown(monkeypatch):
    """write_paranoid chowns to root; tests run unprivileged."""
    monkeypatch.setattr(os, "chown", lambda *args, **kwargs: None)


# --- escape_string


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("plain", '"plain"'),
        ('say "hi"', '"say \\"hi\\""'),
        ("back\\slash", '"back\\\\slash"'),
        ("tab\tnewline\n", '"tab\\u0009newline\\u000A"'),
        ("null\x00", '"null\\u0000"'),
    ],
)
def test_escape_string(raw, expected):
    assert uc.escape_string(raw) == expected
    assert tomllib.loads(f"value = {uc.escape_string(raw)}")["value"] == raw


# --- add_credential


def test_add_credential_writes_protected_file(tmp_path, monkeypatch):
    monkeypatch.setattr(uc, "get_autologin", lambda nation, password: "AUTO-TOKEN")
    pwfile = tmp_path / "pw.toml"
    pwfile.write_text('username = "Test Nation"\npassword = "hunter2"\n')
    credfile = tmp_path / "creds.json"

    assert uc.add_credential(str(credfile), str(pwfile), noninteractive=True) == 0

    stored = json.loads(credfile.read_text())
    assert stored == {"test_nation": "AUTO-TOKEN"}
    assert credfile.stat().st_mode & 0o777 == 0o600


def test_add_credential_merges_with_existing(tmp_path, monkeypatch):
    monkeypatch.setattr(uc, "get_autologin", lambda nation, password: "NEW-TOKEN")
    credfile = tmp_path / "creds.json"
    credfile.write_text(json.dumps({"other_nation": "OLD-TOKEN"}))
    pwfile = tmp_path / "pw.toml"
    pwfile.write_text('username = "Test Nation"\npassword = "hunter2"\n')

    assert uc.add_credential(str(credfile), str(pwfile), noninteractive=True) == 0
    assert json.loads(credfile.read_text()) == {"other_nation": "OLD-TOKEN", "test_nation": "NEW-TOKEN"}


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
