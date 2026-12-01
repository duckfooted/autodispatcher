#!/usr/bin/python3

import contextlib
import fcntl
import io
import json
import os
import re
import sys
import syslog
import tempfile
from enum import IntEnum
from typing import cast
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

API_URL = "https://www.nationstates.net/cgi-bin/api.cgi"
CREDENTIALS_PATH = "/etc/autodispatcher/credentials.json"
LOCK_PATH = "/etc/autodispatcher/.credentials.lock"
USER_AGENT = "Autodispatcher Credential Shim, by Democratic Wer"

NATION_PATTERN = re.compile(r"^[a-z0-9_]+$")
TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9]{16,128}$")


class ExitCode(IntEnum):
    OK = 0
    USAGE = 1
    VERIFY = 2
    IO = 3
    CORRUPT = 4


def sanitize_logstring(text: str, limit: int = 64) -> str:
    if len(text) > limit:
        text = text[:limit] + "..."
    return "".join(c if c.isprintable() else f"\\x{ord(c):02x}" for c in text)


def fail(message: str, code: int) -> int:
    print(message, file=sys.stderr)
    syslog.syslog(syslog.LOG_ERR, message)
    return code


def parse_stdin(stream: io.TextIOBase) -> tuple[str, str]:
    data = stream.read(4096)
    lines = [line.strip() for line in data.splitlines()]
    if len(lines) != 2 or not lines[0] or not lines[1]:
        raise ValueError("expected exactly two lines: nation name, then autologin token")
    return lines[0], lines[1]


def verify_token(nation: str, token: str) -> tuple[bool, str | None]:
    query = urlencode({"nation": nation, "q": "ping"})
    request = Request(f"{API_URL}?{query}", headers={"User-Agent": USER_AGENT, "X-Autologin": token})  # noqa: S310
    try:
        with urlopen(request, timeout=30) as res:  # noqa: S310
            return res.status == 200, None
    except HTTPError as e:
        if e.code in (401, 403):
            return False, "NationStates rejected the autologin token for this nation."
        return False, f"NationStates API returned HTTP {e.code}; retry later."
    except URLError as e:
        return False, f"Could not reach the NationStates API: {e.reason}"


def write_credentials(path: str, credentials: dict[str, str]) -> None:
    tmp_fd, tmp_path = tempfile.mkstemp(dir=os.path.dirname(path))
    try:
        with os.fdopen(tmp_fd, "w") as file:
            json.dump(credentials, file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp_path, path)
        dir_fd = os.open(os.path.dirname(os.path.abspath(path)), os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except Exception:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp_path)
        raise


def update_credentials(path: str, nation: str, token: str) -> int:
    try:
        lock_fd = os.open(LOCK_PATH, os.O_WRONLY | os.O_CREAT, 0o600)
    except OSError as e:
        print(f"Cannot create lock file {LOCK_PATH}: {e}", file=sys.stderr)
        return ExitCode.IO
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        try:
            with open(path) as file:
                credentials = json.load(file)
            if not isinstance(credentials, dict):
                raise ValueError("not a JSON object")
        except FileNotFoundError:
            credentials = {}
        except (json.JSONDecodeError, ValueError):
            print(f"{path} is corrupt; refusing to overwrite it", file=sys.stderr)
            return ExitCode.CORRUPT

        credentials[nation] = token
        try:
            write_credentials(path, credentials)
        except OSError as e:
            print(f"Failed to write {path}: {e}", file=sys.stderr)
            return ExitCode.IO
        return ExitCode.OK
    finally:
        os.close(lock_fd)


def main() -> int:
    syslog.openlog("dispatch-cred-shim", logoption=syslog.LOG_PID)
    if os.geteuid() != 0:
        return fail("dispatch-cred-shim must run as root via sudo", ExitCode.USAGE)
    if len(sys.argv) != 1:
        return fail("usage: dispatch-cred-shim (nation and token on stdin)", ExitCode.USAGE)

    try:
        nation, token = parse_stdin(cast(io.TextIOBase, sys.stdin))
    except ValueError as e:
        return fail(f"Invalid input: {e}", ExitCode.USAGE)
    if not NATION_PATTERN.match(nation):
        sanitized_name = sanitize_logstring(nation)
        return fail(f"Invalid nation name: {sanitized_name}", ExitCode.USAGE)
    if not TOKEN_PATTERN.match(token):
        return fail("Invalid autologin token format", ExitCode.USAGE)

    verified, reason = verify_token(nation, token)
    if not verified:
        return fail(reason or "token verification failed", ExitCode.VERIFY)

    result = update_credentials(CREDENTIALS_PATH, nation, token)
    if result != ExitCode.OK:
        return result

    user = os.environ.get("SUDO_USER") or "unknown"
    syslog.syslog(syslog.LOG_INFO, f"user {user} stored credentials for {nation}")
    print(f"Credentials for {nation} stored.")
    return ExitCode.OK


if __name__ == "__main__":
    sys.exit(main())
