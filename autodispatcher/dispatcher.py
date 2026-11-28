import hashlib
import json
import logging
import os
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum, auto
from tempfile import mkstemp

from autodispatcher import AppConfig, Dispatch, PushMode, RequiresData
from autodispatcher.api import APIRequester, lookup_catnumber
from autodispatcher.render_dispatch import TemplateRenderer, get_dispatches, load_dispatch

logger = logging.getLogger(__name__)


class RunResult(Enum):
    SUCCESS = auto()
    FAIL = auto()
    SKIP = auto()


def write_atomic(path: str, data, write_func: Callable):
    tmp_fd, tmp_path = mkstemp(suffix=".tmp", dir=os.path.dirname(path), text=True)
    try:
        with os.fdopen(tmp_fd, "w") as f:
            write_func(f, data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
        os.chmod(path, 0o644)
        dir_fd = os.open(os.path.dirname(os.path.abspath(path)), os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except Exception as e:
        try:
            os.unlink(tmp_path)
        except FileNotFoundError:
            pass
        logger.exception(e)


@dataclass(frozen=True)
class StateEntry:
    content_hash: str
    last_pushed: datetime
    id_: str | None = None


def load_state(statepath: str) -> dict[str, StateEntry]:
    try:
        with open(statepath) as file:
            data = json.load(file)
            logger.debug(data)
    except (FileNotFoundError, json.JSONDecodeError) as e:
        logger.warning(f"Failed to parse state: {e}")
        return {}

    state: dict[str, StateEntry] = {}
    for id, raw_entry in data.get("state", {}).items():
        id = str(id)
        state[id] = StateEntry(
            raw_entry["content_hash"], datetime.fromisoformat(raw_entry["last_pushed"]), raw_entry.get("id")
        )
    return state


def save_state(statepath: str, state: dict[str, StateEntry]):
    payload = {
        "state": {
            d_id: {
                "content_hash": entry.content_hash,
                "last_pushed": entry.last_pushed.isoformat(),
            }
            for d_id, entry in sorted(state.items())
        },
    }
    for d_id, entry in sorted(state.items()):
        if entry.id_ is not None:
            payload["state"][d_id]["id"] = entry.id_
    write_atomic(statepath, payload, lambda file, data: json.dump(data, file))


def compute_content_hash(content: str) -> str:
    digest = hashlib.sha256()
    digest.update(content.encode())
    return digest.hexdigest()


def has_changed(state: dict[str, StateEntry], id: str, content_hash: str) -> bool:
    entry = state.get(id)
    return entry is None or entry.content_hash != content_hash


class AutoDispatcher:
    config: AppConfig
    renderer: TemplateRenderer
    requester: APIRequester

    generated_data: dict[tuple[str, RequiresData], bool]

    def __init__(self, config: AppConfig):
        self.config = config
        self.renderer = TemplateRenderer(config.templates_directory, {})
        self.requester = APIRequester(config)

        self.generated_data = {}

        try:
            with open(os.path.join(self.config.data_directory, "data.toml"), "rb") as file:
                self.renderer.context = tomllib.load(file)
        except Exception:
            logger.warning(f"Could not load data.toml from {self.config.data_directory}")

    def generate_nations(self, region: str) -> dict[str, set[str]]:
        try:
            new_nations = self.requester.get_nations(region)
        except RuntimeError as e:
            logger.error(f"Could not fetch new nations: {e}")
            return {}

        path = os.path.join(self.config.data_directory, "generated", f"{region}_nations.txt")
        try:
            with open(path) as file:
                old_nations = set([s.strip() for s in file.readlines()])
        except (FileNotFoundError, ValueError) as e:
            logger.error(f"Could not load previous nations: {e}")
            logger.info("Saving new nations instead...")
            write_atomic(path, new_nations, lambda f, d: f.writelines([f"{line}\n" for line in d]))
            return {}

        logger.info(
            f"{len(old_nations)} old nations, {len(new_nations)} new_nations. Difference: {len(old_nations ^ new_nations)}"
        )

        return {"total": new_nations, "new": new_nations - old_nations, "gone": old_nations - new_nations}

    def run(self, dry_run: bool):
        state = load_state(self.config.state_path)
        now = datetime.now()

        results: dict[RunResult, int] = dict.fromkeys(RunResult, 0)
        extra_context = {}

        for file in get_dispatches(self.config.dispatch_directory):
            file = os.path.join(self.config.dispatch_directory, file)
            logger.info(f"Loading {file}")
            try:
                dispatchJob = load_dispatch(file)
            except (ValueError, NotImplementedError) as e:
                logger.error(f"Could not load dispatch {file}: {e}")
                results[RunResult.FAIL] += 1
                continue

            if not dispatchJob.nation:
                dispatchJob.nation = self.config.default_nation
            if not dispatchJob.region:
                dispatchJob.region = self.config.default_region

            logger.debug(f"Job: {dispatchJob}")

            dispatch_state = state.get(file)
            logger.debug(f"State: {dispatch_state}")
            if dispatchJob.push_mode == PushMode.ALWAYS:
                if dispatch_state is not None and now - dispatch_state.last_pushed < timedelta(
                    hours=dispatchJob.interval_hours
                ):
                    logger.info(f"Dispatch {file} not due yet")
                    results[RunResult.SKIP] += 1
                    continue

            writes_outstanding = []
            if RequiresData.NATIONS in dispatchJob.requires and not self.generated_data.get(
                (dispatchJob.region, RequiresData.NATIONS)
            ):
                logger.info(f"Generating nation data for {dispatchJob.region}")
                nation_data = self.generate_nations(dispatchJob.region)
                if not nation_data:
                    logger.error(f"Failed to generate necessary data for {file}!")
                    results[RunResult.FAIL] += 1
                    continue

                extra_context.setdefault(dispatchJob.region, {})
                extra_context[dispatchJob.region].setdefault("nations", {})
                extra_context[dispatchJob.region]["nations"].update(nation_data)

                logger.debug(extra_context[dispatchJob.region]["nations"].get("new"))
                self.generated_data[(dispatchJob.region, RequiresData.NATIONS)] = True

                writes_outstanding.append(
                    lambda data=nation_data["total"], region=dispatchJob.region: write_atomic(
                        os.path.join(self.config.data_directory, "generated", f"{region}_nations.txt"),
                        data,
                        lambda f, d: f.writelines([f"{line}\n" for line in d]),
                    )
                )

            try:
                text = self.renderer.render(dispatchJob.template, extra_context)
            except Exception as e:
                logger.error(f"Could not render {dispatchJob.template}: {e}")
                results[RunResult.FAIL] += 1
                continue

            logger.debug("Text: " + text)
            content_hash = compute_content_hash(text)
            logger.debug("Hash: " + content_hash)

            if (
                dispatchJob.push_mode == PushMode.ON_CHANGE
                and dispatch_state is None
                and dispatchJob.compare_initial_text
            ):
                try:
                    current_hash = compute_content_hash(self.requester.get_dispatch(dispatchJob.id).text)
                    logger.debug("Hash of pre-existing text: " + current_hash)
                    dispatch_state = StateEntry(current_hash, now)
                except (RuntimeError, ValueError):
                    logger.warning(f"Failed to fetch dispatch {dispatchJob.id}, cannot check current hash")

            if (
                dispatchJob.push_mode == PushMode.ON_CHANGE
                and dispatch_state is not None
                and dispatch_state.content_hash == content_hash
            ):
                logger.info("Hash has not changed, no update needed")
                if file not in state:
                    state[file] = dispatch_state
                results[RunResult.SKIP] += 1
                continue

            if dispatchJob.id is None and dispatch_state is not None:
                dispatchJob.id = dispatch_state.id_
            dispatch = Dispatch(dispatchJob.id, dispatchJob.title, text)
            dispatch.cat, dispatch.subcat = lookup_catnumber(*dispatchJob.category)
            logger.debug(f"Generated dispatch: {dispatch}")

            if not dry_run and dispatchJob.id is not None:
                try:
                    self.requester.edit_dispatch(dispatch, dispatchJob.nation)
                    state[file] = StateEntry(
                        content_hash, now, dispatch_state.id_ if dispatch_state is not None else None
                    )
                except RuntimeError as e:
                    logger.error(f"Failed to edit dispatch: {e}")
                    results[RunResult.FAIL] += 1
                    continue
            elif not dry_run:
                logger.warning("Dispatch does not have an ID, trying to create instead of editing")
                try:
                    new_id = self.requester.create_dispatch(dispatch, dispatchJob.nation)
                    state[file] = StateEntry(content_hash, now, new_id)
                except RuntimeError as e:
                    logger.error(f"Failed to create dispatch: {e}")
                    results[RunResult.FAIL] += 1
                    continue
            else:
                logger.info(f"dry run: would edit dispatch {dispatchJob.id} {file}")
                logger.info(f"dry run: would update state to: {StateEntry(content_hash, now)}")

            results[RunResult.SUCCESS] += 1

            for func in writes_outstanding:
                logger.debug("Performing outstanding data write...")
                func()

        logger.info(
            "%d succeeded, %d skipped, %d failed",
            results[RunResult.SUCCESS],
            results[RunResult.SKIP],
            results[RunResult.FAIL],
        )
        logger.debug(f"State: {state}")

        save_state(self.config.state_path, state)
