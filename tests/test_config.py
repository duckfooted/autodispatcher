import pytest

from autodispatcher.config import ConfigError, load_config


def write_config(tmp_path, body, name="config.toml"):
    path = tmp_path / name
    path.write_text(body)
    return str(path)


def base_body(tmp_path, **overrides):
    values = {
        "dispatch_directory": str(tmp_path / "dispatches"),
        "template_directory": str(tmp_path / "templates"),
        "data_directory": str(tmp_path / "data"),
        "state_path": str(tmp_path / "state.json"),
        "credentials_path": str(tmp_path / "creds.json"),
        "api_url": "https://api.invalid/cgi-bin/api.cgi",
        "user_agent": "pytest-agent",
    }
    values.update(overrides)
    return "".join(f'{key} = "{value}"\n' for key, value in values.items())


@pytest.fixture
def prepared_dirs(tmp_path):
    for name in ("dispatches", "templates", "data"):
        (tmp_path / name).mkdir()
    (tmp_path / "creds.json").write_text("{}")
    return tmp_path


def test_loads_valid_config_with_defaults(prepared_dirs):
    body = base_body(prepared_dirs, default_nation="My Dispatch Nation", default_region="My Region")
    config = load_config(write_config(prepared_dirs, body))
    assert config.api_url == "https://api.invalid/cgi-bin/api.cgi"
    assert config.user_agent == "pytest-agent"
    assert config.default_nation == "my_dispatch_nation"
    assert config.default_region == "my_region"


def test_defaults_when_keys_absent(prepared_dirs):
    config = load_config(write_config(prepared_dirs, base_body(prepared_dirs)))
    assert config.default_nation == "the_west_pacific_master_dispatch"
    assert config.default_region == "the_west_pacific"


def test_missing_api_url_names_the_key(prepared_dirs):
    body = "\n".join(line for line in base_body(prepared_dirs).splitlines() if not line.startswith("api_url"))
    with pytest.raises(ConfigError, match="Missing mandatory configuration key 'api_url'"):
        load_config(write_config(prepared_dirs, body))


def test_non_http_scheme_rejected(prepared_dirs):
    body = base_body(prepared_dirs, api_url="ftp://api.invalid")
    with pytest.raises(ConfigError, match="not a http\\(s\\) URL"):
        load_config(write_config(prepared_dirs, body))


def test_missing_mandatory_key_named(prepared_dirs):
    body = "\n".join(line for line in base_body(prepared_dirs).splitlines() if not line.startswith("state_path"))
    with pytest.raises(ConfigError, match="state_path"):
        load_config(write_config(prepared_dirs, body))


def test_missing_directory_rejected(prepared_dirs):
    body = base_body(prepared_dirs, dispatch_directory=str(prepared_dirs / "does-not-exist"))
    with pytest.raises(ConfigError, match="not a valid directory"):
        load_config(write_config(prepared_dirs, body))


def test_missing_credentials_file_rejected(prepared_dirs):
    body = base_body(prepared_dirs, credentials_path=str(prepared_dirs / "no-creds.json"))
    with pytest.raises(ConfigError, match="not a valid file"):
        load_config(write_config(prepared_dirs, body), require_creds=True)


def test_missing_credentials_file_allowed_for_dry_run(prepared_dirs):
    body = base_body(prepared_dirs, credentials_path=str(prepared_dirs / "no-creds.json"))
    config = load_config(write_config(prepared_dirs, body), require_creds=False)
    assert config.credentials_path == str(prepared_dirs / "no-creds.json")
