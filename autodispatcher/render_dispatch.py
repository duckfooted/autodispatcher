import logging
import re
import tomllib
from collections.abc import Iterator, Sequence
from glob import glob
from math import ceil

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from autodispatcher import DispatchJob, PushMode, RequiresData

logger = logging.getLogger(__name__)

DURATION_PATTERN = re.compile(r"^(\d+)([hd])$")


def get_dispatches(folder: str) -> Iterator[str]:
    yield from glob("*.toml", root_dir=folder)


def parse_interval(string: str) -> int:
    match = DURATION_PATTERN.match(string.strip().lower())
    if match and int(match.group(1)) > 0:
        return int(match.group(1)) * (24 if match.group(2) == "d" else 1)

    raise ValueError(f"'interval' must be a duration like '24h' or '7d', got {string}")


def load_dispatch(filename: str) -> DispatchJob:
    with open(filename, "rb") as file:
        dispatch_data = tomllib.load(file)

    if "template" not in dispatch_data:
        raise ValueError("Template unconfigured!")
    if "title" not in dispatch_data:
        raise ValueError("Title unconfigured!")

    template = dispatch_data["template"]
    title = dispatch_data["title"]
    if not isinstance(template, str):
        raise ValueError("Template must be a string!")
    if not isinstance(title, str):
        raise ValueError("Title must be a string!")

    data = DispatchJob(
        id=dispatch_data.get("id"),
        title=title,
        template=template,
        nation=dispatch_data.get("nation"),
        region=dispatch_data.get("region"),
        compare_initial_text=dispatch_data.get("compare_initial_text", False),
    )

    if "category" in dispatch_data and "subcategory" in dispatch_data:
        data.category = (dispatch_data["category"], dispatch_data["subcategory"])

    if dispatch_data.get("push_mode") == PushMode.ALWAYS.value:
        data.push_mode = PushMode.ALWAYS
    elif "push_mode" in dispatch_data and dispatch_data["push_mode"] not in PushMode:
        logger.warning(f"Unknown push mode {dispatch_data['push_mode']}, defaulting to on_change")

    if "requires" in dispatch_data and "nations" in dispatch_data["requires"]:
        data.requires = RequiresData.NATIONS

    if "interval" in dispatch_data:
        try:
            data.interval_hours = parse_interval(dispatch_data["interval"])
        except ValueError as e:
            logger.warning(f"Failed to parse interval: {e}, defaulting to 24h")

    return data


def fmt_nation(value: str, flag: bool = True, long: bool = True) -> str:
    options = ""
    if long and not flag:
        options = "=long+noflag"
    elif long:
        options = "=long"
    elif not flag:
        options = "=noflag"
    return f"[nation{options}]{value}[/nation]"


def fmt_region(value: str) -> str:
    return f"[region]{value}[/region]"


def fmt_spoiler(value: str, spoiler_text: str | None = None) -> str:
    spoiler_text = f"={spoiler_text}" if spoiler_text is not None else ""
    return f"[spoiler{spoiler_text}]{value}[/spoiler]"


def fmt_mask_link(link: str, name: str) -> str:
    return f"[url={link}]{name}[/url]"


def fmt_table(values: Sequence[str], cols: int = 5, header: bool = True) -> str:
    if len(values) == 0:
        return ""

    values = sorted(values)
    res = "[table]" if header else "[table=noheader]"
    for i in range(ceil(len(values) / cols)):
        res += "[tr][td]" + "[/td][td]".join(values[i * cols : (i + 1) * cols]) + "[/td][/tr]"
    return res + "[/table]"


def fmt_nation_table(values: Sequence[str], cols: int = 5, plain: bool = True, flags: bool = False) -> str:
    if len(values) == 0:
        return ""

    values = sorted(values)
    flag_option = "=noflag" if not flags else ""
    res = "[table=plain]" if plain else "[table=noheader]"
    for i in range(ceil(len(values) / cols)):
        res += (
            f"[tr][td][nation{flag_option}]"
            + f"[/nation][/td][td][nation{flag_option}]".join(values[i * cols : (i + 1) * cols])
            + "[/nation][/td][/tr]"
        )
    return res + "[/table]"


class TemplateRenderer:
    env: Environment
    context: dict

    def __init__(self, template_dir: str, context: dict) -> None:
        self.env = Environment(
            loader=FileSystemLoader(template_dir), autoescape=select_autoescape(), undefined=StrictUndefined
        )
        self.context = context

        self.env.filters["nation"] = fmt_nation
        self.env.filters["region"] = fmt_region
        self.env.filters["spoiler"] = fmt_spoiler
        self.env.filters["mask_link"] = fmt_mask_link
        self.env.filters["table"] = fmt_table
        self.env.filters["nationtable"] = fmt_nation_table

    def render(self, template: str, context: dict) -> str:
        return self.env.get_template(template).render(self.context | context)
