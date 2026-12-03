import json
import logging
import re
from enum import StrEnum
from html import unescape
from time import sleep
from typing import TypedDict

import requests
from bs4 import BeautifulSoup
from urllib3.util import Retry

from autodispatcher import AppConfig, Dispatch


class CategoryDefinition(TypedDict):
    num: str
    subcategories: dict[str, str]


CATEGORIES: dict[str, CategoryDefinition] = {
    "factbook": {
        "num": "1",
        "subcategories": {
            "overview": "100",
            "history": "101",
            "geography": "102",
            "culture": "103",
            "politics": "104",
            "legislation": "105",
            "religion": "106",
            "military": "107",
            "economy": "108",
            "international": "109",
            "trivia": "110",
            "miscellaneous": "111",
        },
    },
    "bulletin": {
        "num": "3",
        "subcategories": {
            "policy": "305",
            "news": "315",
            "opinion": "325",
            "campaign": "385",
        },
    },
    "account": {
        "num": "5",
        "subcategories": {
            "military": "505",
            "trade": "515",
            "sport": "525",
            "drama": "535",
            "diplomacy": "545",
            "science": "555",
            "culture": "565",
            "other": "595",
        },
    },
    "meta": {"num": "8", "subcategories": {"gameplay": "835", "reference": "845"}},
}

ID_PATTERN = re.compile(r"id=(\d+)")
TOKEN_PATTERN = re.compile(r"token=[^&\s]+")

logger = logging.getLogger(__name__)


class HTTPMethod(StrEnum):
    GET = "GET"
    POST = "POST"


def redact_token(text: str) -> str:
    return TOKEN_PATTERN.sub("token=<redacted>", text)


def api_error(message: str, res: requests.Response) -> RuntimeError:
    """Build a RuntimeError carrying the status code and a redacted response snippet."""
    body = redact_token(res.text.strip())[:300]
    return RuntimeError(f"{message}: HTTP {res.status_code}" + (f": {body}" if body else ""))


def lookup_catnumber(cat: str, subcat: str) -> tuple[str, str]:
    if cat in CATEGORIES and subcat in CATEGORIES[cat]["subcategories"]:
        return (CATEGORIES[cat]["num"], CATEGORIES[cat]["subcategories"][subcat])
    logger.warning("Unknown (sub-)category, defaulting to bulletin -> news")
    return ("3", "315")


def fix_dispatch_text(text: str) -> str:
    return unescape(text.encode("latin-1", "xmlcharrefreplace").decode("latin-1"))


def get_tag_string(soup: BeautifulSoup, name: str) -> str | None:
    tag = soup.find(name)
    if tag is None:
        return None
    return tag.string


class APIRequester:
    session: requests.Session
    api_url: str
    credential_file: str
    auth: dict[str, str]

    def __init__(self, config: AppConfig, try_auth: bool = True):
        self.api_url = config.api_url
        self.credential_file = config.credentials_path

        self.session = requests.Session()
        self.session.headers["User-Agent"] = config.user_agent

        retry_adapter = requests.adapters.HTTPAdapter(
            max_retries=Retry(
                backoff_factor=0.5,
                status_forcelist=(502, 503, 504),
                allowed_methods=Retry.DEFAULT_ALLOWED_METHODS | {HTTPMethod.POST},
            )
        )
        self.session.mount("http://", retry_adapter)
        self.session.mount("https://", retry_adapter)

        self.auth = {}
        if not try_auth:
            return
        try:
            self.load_auth()
        except (FileNotFoundError, PermissionError, json.JSONDecodeError) as e:
            logger.warning("Failed to read authentification: " + str(e))

    def load_auth(self) -> None:
        with open(self.credential_file) as f:
            self.auth = json.load(f)

    def make_request(self, params: dict[str, str] | str, method: HTTPMethod = HTTPMethod.GET) -> requests.Response:
        headers: dict[str, str] = {}
        nation = params.get("nation") if isinstance(params, dict) else None
        if nation is not None:
            autologin = self.auth.get(nation)
            if autologin is not None:
                headers["X-Autologin"] = autologin

        res = (
            self.session.get(self.api_url, params=params, headers=headers)
            if method == HTTPMethod.GET
            else self.session.post(self.api_url, data=params, headers=headers)
        )
        debug_query = (
            {k: "<redacted>" if k == "token" else v for k, v in params.items()} if isinstance(params, dict) else params
        )
        logger.debug(f"API request: {res.request.method} {self.api_url} {debug_query}")

        if res.status_code == 401 or res.status_code == 403:
            try:
                self.load_auth()
                if nation is not None:
                    autologin = self.auth.get(nation)
                    if autologin is not None:
                        headers["X-Autologin"] = autologin
                res = (
                    self.session.get(self.api_url, params=params, headers=headers)
                    if method == HTTPMethod.GET
                    else self.session.post(self.api_url, data=params, headers=headers)
                )
            except (FileNotFoundError, PermissionError, json.JSONDecodeError) as e:
                logger.error("Failed to read authentification: " + str(e))

        if res.status_code >= 400:
            logger.error("Request error: " + redact_token(res.text))
        else:
            logger.info("API request successful")
            if "X-Pin" in res.headers:
                self.session.headers["X-Pin"] = res.headers["X-Pin"]

        return res

    def get_nations(self, region: str) -> set[str]:
        logger.info(f"Fetching nations in {region}...")
        res = self.make_request({"region": region, "q": "nations"})
        if res.status_code >= 400:
            raise api_error("Could not fetch nations", res)

        bs = BeautifulSoup(res.text, "xml")
        logger.debug(bs)
        nations = get_tag_string(bs, "NATIONS")
        if nations is None:
            raise ValueError("Invalid nation list!")

        return {s.strip() for s in nations.split(":")}

    def get_dispatch(self, d_id: int | str) -> Dispatch:
        logger.info(f"Fetching dispatch {d_id}...")
        res = self.make_request(f"q=dispatch;dispatchid={d_id}")
        if res.status_code >= 400:
            raise api_error("Could not fetch dispatch", res)

        bs = BeautifulSoup(res.text, "xml")
        logger.debug(bs)

        title = get_tag_string(bs, "TITLE")
        text = get_tag_string(bs, "TEXT")
        if title is None or text is None:
            raise ValueError(f"Invalid dispatch {d_id} -- was this perhaps deleted?")

        dis = Dispatch(
            d_id=d_id,
            title=fix_dispatch_text(title),
            text=fix_dispatch_text(text),
        )
        dis.cat, dis.subcat = lookup_catnumber(
            get_tag_string(bs, "CATEGORY") or "",
            get_tag_string(bs, "SUBCATEGORY") or "",
        )

        return dis

    def edit_dispatch(self, dis: Dispatch, nation: str) -> str | int:
        if dis.d_id is None:
            raise RuntimeError("Dispatch has no ID to edit!")
        logger.info(f"Editing dispatch {dis.d_id} for {nation}...")
        params = {
            "c": "dispatch",
            "dispatch": "edit",
            "dispatchid": str(dis.d_id),
            "title": dis.title,
            "category": dis.cat,
            "subcategory": dis.subcat,
            "text": dis.text.encode("latin-1", "xmlcharrefreplace").decode("latin-1"),
            "nation": nation,
        }
        res = self.make_request(params | {"mode": "prepare"}, HTTPMethod.POST)
        if res.status_code >= 400:
            raise api_error("Failed to edit dispatch (prepare)", res)

        token = get_tag_string(BeautifulSoup(res.text, "xml"), "SUCCESS")
        if token is None:
            raise api_error("Token parsing error while editing (most likely permission error)", res)

        res = self.make_request(params | {"mode": "execute", "token": token}, HTTPMethod.POST)
        if res.status_code >= 400:
            raise api_error("Failed to edit dispatch (execute)", res)

        logger.info(f"Dispatch {dis.d_id} edited successfully for {nation}!")
        return dis.d_id

    def create_dispatch(self, dis: Dispatch, nation: str) -> str:
        logger.info(f"Creating dispatch for {nation}...")
        params = {
            "c": "dispatch",
            "dispatch": "add",
            "title": dis.title,
            "category": dis.cat,
            "subcategory": dis.subcat,
            "text": dis.text.encode("latin-1", "xmlcharrefreplace").decode("latin-1"),
            "nation": nation,
        }
        res = self.make_request(params | {"mode": "prepare"}, HTTPMethod.POST)
        if res.status_code >= 400:
            raise api_error("Failed to add dispatch (prepare)", res)

        token = get_tag_string(BeautifulSoup(res.text, "xml"), "SUCCESS")
        if token is None:
            raise api_error("Token parsing error while adding (most likely permission error)", res)

        res = self.make_request(params | {"mode": "execute", "token": token}, HTTPMethod.POST)
        if res.status_code >= 400:
            raise api_error("Failed to add dispatch (execute)", res)

        success = get_tag_string(BeautifulSoup(res.text, "xml"), "SUCCESS")
        if success is None:
            raise api_error("Did not get a SUCCESS tag on dispatch creation", res)

        match = ID_PATTERN.search(success)
        if match is None:
            raise api_error("Failed to get ID from returned SUCCESS tag", res)

        logger.info(f"Dispatch {match.group(1)} created successfully for {nation}!")
        sleep(5)  # enforced chill time
        return match.group(1)
