import argparse
import getpass
import json
import os
import sys
import tomllib

import requests
from urllib3.util import Retry


def escape_string(value: str) -> str:
    pieces = ['"']
    for character in value:
        if character == '"':
            pieces.append('\\"')
        elif character == "\\":
            pieces.append("\\\\")
        elif ord(character) < 0x20 or ord(character) == 0x7F:
            pieces.append(f"\\u{ord(character):04X}")
        else:
            pieces.append(character)
    pieces.append('"')
    return "".join(pieces)


def prompt_credentials(current_username: str, attempts: int = 3) -> tuple[str, str] | None:
    for _ in range(attempts):
        try:
            username = input(f"dispatch nation name [{current_username}]: ").strip()
            password = getpass.getpass("password: ", echo_char="*")
            if not password:
                return None
            confirmation = getpass.getpass("confirm password: ", echo_char="*")
        except (EOFError, KeyboardInterrupt):
            return None
        if password == confirmation:
            return username or current_username, password
        print("passwords do not match", file=sys.stderr)
    return None


def write_paranoid(path: str, data: dict[str, str]):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        json.dump(data, file)
        file.flush()
        os.fsync(fd)
    os.chown(path, 0, 0)
    os.chmod(path, 0o600)


def read_credentials(path: str) -> dict[str, str]:
    with open(path) as file:
        data = json.load(file)
    return data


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


def add_credential(credfile: str, pwfile: str | None, noninteractive: bool) -> int:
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

    if noninteractive and (not username or not password):
        print("failed to set password non-interactively", file=sys.stderr)
        return 1

    if not noninteractive:
        entered = prompt_credentials(username)
        if entered is None:
            print("password entry skipped", file=sys.stderr)
            return 1

        username, password = entered
    username = username.lower().replace(" ", "_")
    try:
        autologin = get_autologin(username, password)
    except (PermissionError, RuntimeError) as e:
        print(f"Failed to obtain autologin: {e}")
        return 1

    credentials = {}
    try:
        credentials.update(read_credentials(credfile))
    except (FileNotFoundError, json.JSONDecodeError):
        pass

    credentials[username] = autologin
    write_paranoid(credfile, credentials)
    print(f"credentials written to {credfile}")
    return 0


def remove_credential(credfile: str, username: str) -> int:
    try:
        credentials = read_credentials(credfile)
    except (FileNotFoundError, json.JSONDecodeError) as e:
        print(f"Could not read {credfile}: {e}")
        return 1

    username = username.lower().replace(" ", "_")
    if username not in credentials:
        print("User was not in credentials")
        return 0

    credentials.pop(username)
    write_paranoid(credfile, credentials)
    print(f"credentials written to {credfile}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Alter dispatch access credentials")
    subs = parser.add_subparsers(required=True)

    set_parser = subs.add_parser("set")
    set_parser.add_argument("--file", type=str, help="credential file", dest="credfile", required=True)
    set_parser.add_argument(
        "--pwfile", type=str, help="file containing username and password", default="credentials.toml"
    )
    set_parser.add_argument("--noninteractive", action="store_true")
    set_parser.set_defaults(action=lambda args: add_credential(args.credfile, args.pwfile, args.noninteractive))

    remove_parser = subs.add_parser("remove")
    remove_parser.add_argument("username", type=str)
    remove_parser.add_argument("--file", type=str, help="credential file", dest="credfile", required=True)
    remove_parser.set_defaults(action=lambda args: remove_credential(args.credfile, args.username))

    args = parser.parse_args()

    if os.geteuid() != 0:
        print("Must be run with root rights!", file=sys.stderr)
        return 2

    return args.action(args)


if __name__ == "__main__":
    sys.exit(main())
