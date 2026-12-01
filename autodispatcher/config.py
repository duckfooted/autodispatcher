import os
import tomllib
from urllib.parse import urlsplit

from autodispatcher import AppConfig


class ConfigError(Exception):
    pass


def check_dir(path: str | None) -> str:
    if not path or not (os.path.exists(path) and os.path.isdir(path)):
        raise ConfigError(f"{path} is not a valid directory!")
    return path


def check_file(path: str | None) -> str:
    if not path or not (os.path.exists(path) and os.path.isfile(path)):
        raise ConfigError(f"{path} is not a valid file!")
    return path


def load_config(path: str, require_creds: bool = True) -> AppConfig:
    with open(path, "rb") as file:
        config = tomllib.load(file)

    try:
        api_url = str(config["api_url"])
    except KeyError as e:
        raise ConfigError("Missing mandatory configuration key " + str(e)) from e

    if urlsplit(api_url).scheme not in ("http", "https"):
        raise ConfigError(f"{api_url} is not a http(s) URL")

    try:
        return AppConfig(
            dispatch_directory=check_dir(config.get("dispatch_directory")),
            templates_directory=check_dir(config.get("template_directory")),
            data_directory=check_dir(config.get("data_directory")),
            state_path=config["state_path"],
            credentials_path=(
                check_file(config.get("credentials_path")) if require_creds else str(config.get("credentials_path", ""))
            ),
            api_url=api_url,
            user_agent=str(config["user_agent"]),
            default_nation=str(config.get("default_nation", "the_west_pacific_master_dispatch"))
            .lower()
            .replace(" ", "_"),
            default_region=str(config.get("default_region", "the_west_pacific")).lower().replace(" ", "_"),
        )
    except KeyError as e:
        raise ConfigError("Missing mandatory configuration key " + str(e)) from e
