#!/usr/bin/python3

import getpass
import re
import subprocess
import sys
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

API_URL = "https://www.nationstates.net/cgi-bin/api.cgi"
SHIM_PATH = "/usr/local/sbin/dispatch-cred-shim"
USER_AGENT = "Autodispatcher Credential Exchange, by Democratic Wer"

NATION_PATTERN = re.compile(r"^[a-z0-9_]+$")


def normalize_nation(text: str) -> str:
    return text.strip().lower().replace(" ", "_")


def request_autologin(nation: str, password: str) -> str:
    query = urlencode({"nation": nation, "q": "ping"})
    request = Request(f"{API_URL}?{query}", headers={"User-Agent": USER_AGENT, "X-Password": password})  # noqa: S310
    try:
        with urlopen(request, timeout=30) as res:  # noqa: S310
            token = res.headers.get("X-Autologin")
    except HTTPError as e:
        if e.code in (401, 403):
            raise PermissionError("Nation or password incorrect") from None
        raise RuntimeError(f"NationStates API returned HTTP {e.code}; retry later") from None
    except URLError as e:
        raise RuntimeError(f"Could not reach the NationStates API: {e.reason}") from None
    if not token:
        raise RuntimeError("NationStates did not return an autologin token (???)")
    return str(token)


def prompt_nation(attempts: int = 3) -> str | None:
    for _ in range(attempts):
        try:
            raw = input("dispatch nation name: ")
        except (EOFError, KeyboardInterrupt):
            return None
        nation = normalize_nation(raw)
        if NATION_PATTERN.match(nation):
            return nation
        print("nation names are lowercase letters, digits and underscores", file=sys.stderr)
    return None


def prompt_password(attempts: int = 3) -> str | None:
    for _ in range(attempts):
        try:
            password = getpass.getpass("password: ")
        except (EOFError, KeyboardInterrupt):
            return None
        if not password:
            return None
        try:
            confirmation = getpass.getpass("confirm password: ")
        except (EOFError, KeyboardInterrupt):
            return None
        if password == confirmation:
            return password
        print("passwords do not match", file=sys.stderr)
    return None


def main() -> int:
    nation = prompt_nation()
    if nation is None:
        print("no nation given; aborting", file=sys.stderr)
        return 1
    password = prompt_password()
    if password is None:
        print("password entry skipped; aborting", file=sys.stderr)
        return 1

    try:
        token = request_autologin(nation, password)
    except (PermissionError, RuntimeError) as e:
        print(f"Failed to obtain autologin: {e}", file=sys.stderr)
        return 1

    sleep(20)  # NS does not like back-to-back logins
    result = subprocess.run(["/usr/bin/sudo", "-n", SHIM_PATH], input=f"{nation}\n{token}\n", text=True)  # noqa: S603
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
