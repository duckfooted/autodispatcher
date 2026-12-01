import argparse
import contextlib
import fcntl
import getpass
import json
import os
import re
import sys
import tempfile
import tomllib
from collections.abc import Callable
from enum import IntEnum
from typing import cast

import requests
from urllib3.util import Retry

NATION_PATTERN = re.compile(r"^[a-z0-9_]+$")
TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9]{16,128}$")
EXIT_CORRUPT = 4


class ExitCode(IntEnum):
    OK = 0
    FAIL = 1
    NO_ROOT = 2
    FILE_CORRUPT = 3


def prompt_credentials(current_username: str, attempts: int = 3) -> tuple[str, str] | None:
    for _ in range(attempts):
        try:
            username = input(f"dispatch nation name [{current_username}]: ").strip()
            password = getpass.getpass("password: ")
            if not password:
                return None
            confirmation = getpass.getpass("confirm password: ")
        except (EOFError, KeyboardInterrupt):
            return None
        if password == confirmation:
            return username or current_username, password
        print("passwords do not match", file=sys.stderr)
    return None


def write_paranoid(path: str, data: dict[str, str]) -> None:
    tmp_fd, tmp_path = tempfile.mkstemp(dir=os.path.dirname(path) or ".")
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as file:
            json.dump(data, file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp_path, path)
    except Exception:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp_path)
        raise
    os.chown(path, 0, 0)
    os.chmod(path, 0o600)
    dir_fd = os.open(os.path.dirname(os.path.abspath(path)), os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def read_credentials(path: str) -> dict[str, str]:
    with open(path) as file:
        data: object = json.load(file)
    if not isinstance(data, dict) or not all(isinstance(value, str) for value in data.values()):
        raise ValueError(f"{path} does not contain a JSON object with string values")
    return cast(dict[str, str], data)


@contextlib.contextmanager
def lock_credentials(credfile: str):
    lock_path = os.path.join(os.path.dirname(os.path.abspath(credfile)), ".credentials.lock")
    fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def get_autologin(nation: str, password: str) -> str:
    session = requests.Session()
    session.headers["User-Agent"] = "Autodispatcher v0.1 Credential Verification, by Democratic Wer"
    session.headers["X-Password"] = password
    session.mount(
        "https://",
        requests.adapters.HTTPAdapter(max_retries=Retry(backoff_factor=0.5, status_forcelist=(502, 503, 504))),
    )
    res = session.get("https://www.nationstates.net/cgi-bin/api.cgi", params={"nation": nation, "q": "ping"})
    if res.status_code == 401 or res.status_code == 403:
        raise PermissionError("Failed to authenticate with password!")
    if res.status_code >= 400:
        raise RuntimeError("Request failed: " + res.text)

    if "X-Autologin" not in res.headers:
        raise RuntimeError("No X-Autologin header returned (???)")
    return res.headers["X-Autologin"]


def add_credential(credfile: str, pwfile: str | None, noninteractive: bool) -> ExitCode:
    username, password = "", ""
    if pwfile:
        try:
            with open(pwfile, "rb") as file:
                data = tomllib.load(file)
            username = data.get("username", "")
            password = data.get("password", "")
        except FileNotFoundError:
            print(f"{pwfile} not found", file=sys.stderr)
        except tomllib.TOMLDecodeError as e:
            print(f"cannot parse {pwfile}: {e}", file=sys.stderr)
        if not isinstance(username, str) or not isinstance(password, str):
            print(f"{pwfile} must contain string username and password", file=sys.stderr)
            return ExitCode.FAIL

    if noninteractive and (not username or not password):
        print("failed to set password non-interactively", file=sys.stderr)
        return ExitCode.FAIL

    if not noninteractive:
        entered = prompt_credentials(username)
        if entered is None:
            print("password entry skipped", file=sys.stderr)
            return ExitCode.FAIL

        username, password = entered
    username = username.lower().replace(" ", "_")
    if not NATION_PATTERN.match(username):
        print(f"Invalid nation name: {username}", file=sys.stderr)
        return ExitCode.FAIL
    try:
        autologin = get_autologin(username, password)
    except (PermissionError, RuntimeError) as e:
        print(f"Failed to obtain autologin: {e}")
        return ExitCode.FAIL
    if not TOKEN_PATTERN.match(autologin):
        print("NationStates returned an unexpected autologin token format", file=sys.stderr)
        return ExitCode.FAIL

    credentials: dict[str, str] = {}
    try:
        with lock_credentials(credfile):
            with contextlib.suppress(FileNotFoundError):
                credentials = read_credentials(credfile)
            credentials[username] = autologin
            write_paranoid(credfile, credentials)
    except (json.JSONDecodeError, ValueError) as e:
        print(f"{credfile} is corrupt; refusing to overwrite it: {e}", file=sys.stderr)
        return ExitCode.FILE_CORRUPT
    except OSError as e:
        print(f"Failed to update {credfile}: {e}", file=sys.stderr)
        return ExitCode.FAIL

    print(f"credentials written to {credfile}")
    return ExitCode.OK


def remove_credential(credfile: str, username: str) -> ExitCode:
    username = username.lower().replace(" ", "_")
    if not NATION_PATTERN.match(username):
        print(f"Invalid nation name: {username}", file=sys.stderr)
        return ExitCode.FAIL

    try:
        with lock_credentials(credfile):
            credentials = read_credentials(credfile)
            if username not in credentials:
                print("User was not in credentials")
                return ExitCode.OK
            credentials.pop(username)
            write_paranoid(credfile, credentials)
    except FileNotFoundError as e:
        print(f"Could not read {credfile}: {e}")
        return ExitCode.FAIL
    except (json.JSONDecodeError, ValueError) as e:
        print(f"{credfile} is corrupt; refusing to modify it: {e}", file=sys.stderr)
        return ExitCode.FILE_CORRUPT
    except OSError as e:
        print(f"Failed to update {credfile}: {e}", file=sys.stderr)
        return ExitCode.FAIL

    print(f"credentials written to {credfile}")
    return ExitCode.OK


def main() -> int:
    parser = argparse.ArgumentParser(description="Alter dispatch access credentials")
    subs = parser.add_subparsers(required=True)

    set_parser = subs.add_parser("set")
    set_parser.add_argument("--file", type=str, help="credential file", dest="credfile", required=True)
    set_parser.add_argument("--pwfile", type=str, help="file containing username and password")
    set_parser.add_argument("--noninteractive", action="store_true")
    set_parser.set_defaults(action=lambda args: add_credential(args.credfile, args.pwfile, args.noninteractive))

    remove_parser = subs.add_parser("remove")
    remove_parser.add_argument("username", type=str)
    remove_parser.add_argument("--file", type=str, help="credential file", dest="credfile", required=True)
    remove_parser.set_defaults(action=lambda args: remove_credential(args.credfile, args.username))

    args = parser.parse_args()

    if os.geteuid() != 0:
        print("Must be run with root rights!", file=sys.stderr)
        return ExitCode.NO_ROOT

    action: Callable[[argparse.Namespace], int] = args.action
    return action(args)


if __name__ == "__main__":
    sys.exit(main())
