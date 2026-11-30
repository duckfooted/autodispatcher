import json
import logging
import re
from html import unescape

import requests
from bs4 import BeautifulSoup
from urllib3.util import Retry

from autodispatcher import AppConfig, Dispatch

CATEGORIES = {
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


def lookup_catnumber(cat: str, subcat: str) -> tuple[str, str]:
    if cat in CATEGORIES and subcat in CATEGORIES[cat]["subcategories"]:
        return (CATEGORIES[cat]["num"], CATEGORIES[cat]["subcategories"][subcat])
    return ("3", "315")


def fix_dispatch_text(text: str) -> str:
    return unescape(text.encode("latin-1", "xmlcharrefreplace").decode("latin-1"))


logger = logging.getLogger(__name__)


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
            max_retries=Retry(backoff_factor=0.5, status_forcelist=(502, 503, 504))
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

    def load_auth(self):
        with open(self.credential_file) as f:
            self.auth = json.load(f)

    def make_request(self, params: dict[str, str] | str) -> requests.Response:
        headers = {}
        if "nation" in params:
            headers["X-Autologin"] = self.auth.get(params["nation"])

        res = self.session.get(self.api_url, params=params, headers=headers)
        logger.debug(res.request)

        if res.status_code == 401 or res.status_code == 403:
            try:
                self.load_auth()
                headers["X-Autologin"] = self.auth.get(params["nation"])
                res = self.session.get(self.api_url, params=params, headers=headers)
            except (FileNotFoundError, PermissionError, json.JSONDecodeError) as e:
                logger.error("Failed to read authentification: " + str(e))

        if res.status_code >= 400:
            logger.error("Request error: " + res.text)
        else:
            logger.info("API request successful")
            if "X-Pin" in res.headers:
                self.session.headers["X-Pin"] = res.headers["X-Pin"]

        return res

    def get_nations(self, region: str) -> set[str]:
        logger.info(f"Fetching nations in {region}...")
        res = self.make_request({"region": region, "q": "nations"})
        if res.status_code >= 400:
            raise RuntimeError("Could not fetch nations!")

        bs = BeautifulSoup(res.text, "xml")
        logger.debug(bs)
        if bs.find("NATIONS") is None:
            raise ValueError("Invalid nation list!")

        return {s.strip() for s in bs.find("NATIONS").string.split(":")}

    def get_dispatch(self, d_id: int | str) -> Dispatch:
        logger.info(f"Fetching dispatch {d_id}...")
        res = self.make_request(f"q=dispatch;dispatchid={d_id}")
        if res.status_code >= 400:
            raise RuntimeError("Could not fetch dispatch!")

        bs = BeautifulSoup(res.text, "xml")
        logger.debug(bs)

        if bs.find("TITLE") is None:
            raise ValueError(f"Invalid dispatch {d_id} -- was this perhaps deleted?")

        dis = Dispatch(
            d_id=d_id,
            title=fix_dispatch_text(bs.find("TITLE").string),
            text=fix_dispatch_text(bs.find("TEXT").string),
        )
        cat = bs.find("CATEGORY").string.lower()
        subcat = bs.find("SUBCATEGORY").string.lower()
        dis.cat, dis.subcat = lookup_catnumber(cat, subcat)

        return dis

    def edit_dispatch(self, dis: Dispatch, nation: str) -> str:
        logger.info(f"Editing dispatch {dis.d_id}...")
        params = {
            "c": "dispatch",
            "dispatch": "edit",
            "dispatchid": dis.d_id,
            "title": dis.title,
            "category": dis.cat,
            "subcategory": dis.subcat,
            "text": dis.text.encode("latin-1", "xmlcharrefreplace").decode("latin-1"),
            "nation": nation,
        }
        res = self.make_request(params | {"mode": "prepare"})
        if res.status_code >= 400:
            raise RuntimeError("Failed to edit dispatch!")

        try:
            token = BeautifulSoup(res.text, "xml").find("SUCCESS").string
        except Exception as e:
            raise RuntimeError(f"Token parsing error: {e} (most likely permission error)") from e

        res = self.make_request(params | {"mode": "execute", "token": token})
        if res.status_code >= 400:
            raise RuntimeError("Failed to edit dispatch!")

        logger.info("Dispatch edited successfully!")
        return dis.d_id

    def create_dispatch(self, dis: Dispatch, nation: str) -> str:
        logger.info(f"Editing dispatch {dis.d_id}...")
        params = {
            "c": "dispatch",
            "dispatch": "add",
            "title": dis.title,
            "category": dis.cat,
            "subcategory": dis.subcat,
            "text": dis.text.encode("latin-1", "xmlcharrefreplace").decode("latin-1"),
            "nation": nation,
        }
        res = self.make_request(params | {"mode": "prepare"})
        if res.status_code >= 400:
            raise RuntimeError("Failed to add dispatch!")

        try:
            token = BeautifulSoup(res.text, "xml").find("SUCCESS").string
        except Exception as e:
            raise RuntimeError(f"Token parsing error: {e} (most likely permission error)") from e

        res = self.make_request(params | {"mode": "execute", "token": token})
        if res.status_code >= 400:
            raise RuntimeError("Failed to add dispatch!")

        try:
            text = BeautifulSoup(res.text, "xml").find("SUCCESS").string
        except Exception as e:
            raise RuntimeError(f"Did not get a SUCCESS tag on dispatch creation: {e}") from e

        match = ID_PATTERN.search(text)
        if match is None:
            raise RuntimeError("Failed to get ID from returned SUCCESS tag!")

        logger.info("Dispatch created successfully!")
        return match.group(1)
