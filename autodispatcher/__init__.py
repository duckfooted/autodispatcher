from dataclasses import dataclass
from enum import Enum, Flag, auto


@dataclass(frozen=True)
class AppConfig:
    dispatch_directory: str
    templates_directory: str
    data_directory: str
    state_path: str
    credentials_path: str

    api_url: str
    user_agent: str

    default_nation: str
    default_region: str


class PushMode(Enum):
    ALWAYS = "always"
    ON_CHANGE = "on_change"


class RequiresData(Flag):
    NONE = auto()
    NATIONS = auto()


@dataclass
class DispatchJob:
    id: str | None
    title: str
    template: str
    category: tuple[str, str] = ("bulletin", "news")

    requires: RequiresData = RequiresData.NONE
    nation: str | None = None
    region: str | None = None

    push_mode: PushMode = PushMode.ON_CHANGE
    compare_initial_text: bool = False
    interval_hours: int = 24


@dataclass
class Dispatch:
    d_id: str | int | None
    title: str
    text: str
    cat: str = "3"
    subcat: str = "315"
