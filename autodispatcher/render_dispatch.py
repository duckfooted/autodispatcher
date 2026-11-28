import logging
import re
import tomllib
from glob import glob

from jinja2 import Environment, FileSystemLoader, select_autoescape

from autodispatcher import DispatchJob, PushMode, RequiresData

logger = logging.getLogger(__name__)

DURATION_PATTERN = re.compile(r"^(\d+)([hd])$")


def get_dispatches(folder: str):
    yield from glob("*.toml", root_dir=folder)


def parse_interval(string: str) -> int | None:
    match = DURATION_PATTERN.match(string.strip().lower())
    if match and int(match.group(1)) > 0:
        return int(match.group(1)) * (24 if match.group(2) == "d" else 1)

    raise ValueError(f"'interval' must be a duration like '24h' or '7d', got {string}")


def load_dispatch(filename: str) -> DispatchJob:
    with open(filename, "rb") as file:
        dispatch_data = tomllib.load(file)

    if "template" not in dispatch_data:
        raise ValueError("Template unconfigured!")
    if "id" not in dispatch_data:
        raise NotImplementedError("Dispatch creation not supported yet, must have ID")

    data = DispatchJob(
        id=dispatch_data.get("id"),
        title=dispatch_data.get("title"),
        template=dispatch_data.get("template"),
        nation=dispatch_data.get("nation"),
        region=dispatch_data.get("region"),
    )

    if "category" in dispatch_data and "subcategory" in dispatch_data:
        data.category = (dispatch_data["category"], dispatch_data["subcategory"])

    if dispatch_data.get("push_mode") == PushMode.ALWAYS.value:
        data.push_mode = PushMode.ALWAYS
    elif "push_mode" in dispatch_data and dispatch_data["push_mode"] not in PushMode:
        logger.warning(f"Unknown push mode {dispatch_data['push_mode']}, defaulting to on_change")

    if "requires" in dispatch_data:
        if "nations" in dispatch_data["requires"]:
            data.requires |= RequiresData.NATIONS

    if "interval" in dispatch_data:
        try:
            data.interval_hours = parse_interval(dispatch_data["interval"])
        except ValueError as e:
            logger.warning(f"Failed to parse interval: {e}, defaulting to 24h")

    return data


class TemplateRenderer:
    env: Environment
    context: dict

    def __init__(self, template_dir: str, context: dict):
        self.env = Environment(loader=FileSystemLoader(template_dir), autoescape=select_autoescape())
        self.context = context

    def render(self, template: str, context: dict) -> str:
        return self.env.get_template(template).render(self.context | context)
