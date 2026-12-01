import contextlib
import hashlib
import json
import logging
import os
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import Enum, auto
from tempfile import mkstemp
from typing import Any, TypedDict

from requests import RequestException

from autodispatcher import AppConfig, Dispatch, DispatchJob, PushMode, RequiresData
from autodispatcher.api import APIRequester, lookup_catnumber, redact_token
from autodispatcher.render_dispatch import TemplateRenderer, get_dispatches, load_dispatch

logger = logging.getLogger(__name__)


class RunResult(Enum):
    SUCCESS = auto()
    FAIL = auto()
    SKIP = auto()


class DryRunMode(Enum):
    NONE = auto()
    NO_PUSH = auto()
    ALL = auto()


@dataclass
class NationsData(TypedDict):
    total: set[str]
    new: set[str]
    gone: set[str]


@dataclass(frozen=True)
class RegionNationsUpdate:
    region: str
    nations: set[str]


@dataclass
class StateEntry:
    content_hash: str
    last_pushed: datetime
    id_: str | None = None


@dataclass
class PassContext:
    now: datetime
    no_push: bool
    isolate: bool
    state: dict[str, StateEntry]
    extra_context: dict[str, Any]


def write_atomic(path: str, data: Any, write_func: Callable[[Any, Any], None]) -> None:
    tmp_fd, tmp_path = mkstemp(suffix=".tmp", dir=os.path.dirname(path), text=True)
    try:
        with os.fdopen(tmp_fd, "w") as f:
            write_func(f, data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
        dir_fd = os.open(os.path.dirname(os.path.abspath(path)), os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except Exception:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp_path)
        logger.exception(f"Failed to write {path}; subsequent runs may repeat work")


def load_state(statepath: str) -> dict[str, StateEntry]:
    try:
        with open(statepath) as file:
            data = json.load(file)
            logger.debug(data)
    except (FileNotFoundError, json.JSONDecodeError) as e:
        logger.warning(f"Failed to parse state: {e}")
        return {}

    state: dict[str, StateEntry] = {}
    for name, raw_entry in data.get("state", {}).items():
        name = str(name)
        if "/" in name:
            logger.debug(f"Migrating state key {name} to its basename")
            name = os.path.basename(name)
        try:
            state[name] = StateEntry(
                raw_entry["content_hash"],
                datetime.fromisoformat(raw_entry["last_pushed"]).astimezone(UTC),
                raw_entry.get("id"),
            )
        except (KeyError, TypeError, ValueError) as e:
            logger.warning(f"Failed to parse state of {name}: {e}")
    return state


def save_state(statepath: str, state: dict[str, StateEntry]) -> None:
    entries: dict[str, dict[str, str]] = {}
    for d_id, entry in sorted(state.items()):
        payload_entry = {
            "content_hash": entry.content_hash,
            "last_pushed": entry.last_pushed.isoformat(),
        }
        if entry.id_ is not None:
            payload_entry["id"] = entry.id_
        entries[d_id] = payload_entry
    write_atomic(statepath, {"state": entries}, lambda file, data: json.dump(data, file))


def compute_content_hash(content: str) -> str:
    digest = hashlib.sha256()
    digest.update(content.encode())
    return digest.hexdigest()


class AutoDispatcher:
    config: AppConfig
    renderer: TemplateRenderer
    requester: APIRequester

    generated_data: dict[tuple[str, RequiresData], bool]

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.renderer = TemplateRenderer(config.templates_directory, {})
        self.requester = APIRequester(config)

        self.generated_data = {}

        try:
            with open(os.path.join(self.config.data_directory, "data.toml"), "rb") as file:
                self.renderer.context = tomllib.load(file)
        except Exception:
            logger.warning(f"Could not load data.toml from {self.config.data_directory}")

    def generate_nations(self, region: str, isolate: bool = False) -> NationsData | None:
        try:
            new_nations = self.requester.get_nations(region)
        except (RuntimeError, ValueError, RequestException) as e:
            logger.error(f"Could not fetch new nations: {e}")
            return None

        path = os.path.join(self.config.data_directory, "generated", f"{region}_nations.txt")
        try:
            with open(path) as file:
                old_nations = {s.strip() for s in file.readlines()}
        except (FileNotFoundError, ValueError) as e:
            logger.error(f"Could not load previous nations: {e}")
            if isolate:
                logger.info(f"dry run: would save roster baseline for {region}")
            else:
                logger.info("Saving new nations instead...")
                write_atomic(path, new_nations, lambda f, d: f.writelines([f"{line}\n" for line in d]))
            return None

        logger.info(
            f"{len(old_nations)} old nations, {len(new_nations)} new_nations. "
            + f"Difference: {len(old_nations ^ new_nations)}"
        )

        return {"total": new_nations, "new": new_nations - old_nations, "gone": old_nations - new_nations}

    def run(self, dry_run: DryRunMode = DryRunMode.NONE) -> bool:
        ctx = PassContext(
            now=datetime.now(UTC),
            no_push=dry_run is not DryRunMode.NONE,
            isolate=dry_run is DryRunMode.ALL,
            state=load_state(self.config.state_path),
            extra_context={},
        )

        results: dict[RunResult, int] = dict.fromkeys(RunResult, 0)
        for file in get_dispatches(self.config.dispatch_directory):
            path = os.path.join(self.config.dispatch_directory, file)
            try:
                results[self.process_job(path, ctx)] += 1
            except Exception as e:
                logger.exception(f"Unexpected uncaught exception in job {path}: {e}")
                results[RunResult.FAIL] += 1

        logger.info(
            "%d succeeded, %d skipped, %d failed",
            results[RunResult.SUCCESS],
            results[RunResult.SKIP],
            results[RunResult.FAIL],
        )
        logger.debug(f"State: {ctx.state}")

        if not ctx.isolate:
            save_state(self.config.state_path, ctx.state)

        return results[RunResult.FAIL] == 0

    def process_job(self, path: str, ctx: PassContext) -> RunResult:
        state_key = os.path.basename(path)

        try:
            job = load_dispatch(path)
        except (ValueError, TypeError) as e:
            logger.error(f"Could not load dispatch {path}: {e}")
            return RunResult.FAIL

        if not job.nation:
            job.nation = self.config.default_nation
        if not job.region:
            job.region = self.config.default_region

        logger.debug(f"Job: {job}")

        dispatch_state = ctx.state.get(state_key)
        logger.debug(f"State: {dispatch_state}")

        if not self.is_due(path, job, dispatch_state, ctx.now):
            return RunResult.SKIP

        roster_update = None
        if RequiresData.NATIONS in job.requires and not self.generated_data.get((job.region, RequiresData.NATIONS)):
            roster_update = self.prepare_nations(job.region, ctx)
            if roster_update is None:
                logger.error(f"Failed to generate necessary data for {path}!")
                return RunResult.FAIL

        try:
            text = self.renderer.render(job.template, ctx.extra_context)
        except Exception as e:
            logger.error(f"Could not render {job.template}: {e}")
            return RunResult.FAIL

        logger.debug("Text: " + text)
        content_hash = compute_content_hash(text)
        logger.debug("Hash: " + content_hash)

        if dispatch_state is None and job.push_mode == PushMode.ON_CHANGE and job.compare_initial_text:
            fetched = self.fetch_initial_text(job, ctx)
            if fetched is not None:
                dispatch_state = fetched

        if (
            job.push_mode == PushMode.ON_CHANGE
            and dispatch_state is not None
            and dispatch_state.content_hash == content_hash
        ):
            logger.info("Hash has not changed, no update needed")
            if state_key not in ctx.state:
                ctx.state[state_key] = dispatch_state
            return RunResult.SKIP

        if job.id is None and dispatch_state is not None:
            job.id = dispatch_state.id_
        dispatch = Dispatch(job.id, job.title, text)
        dispatch.cat, dispatch.subcat = lookup_catnumber(*job.category)
        logger.debug(f"Generated dispatch: {dispatch}")

        if not self.push(dispatch, job.nation, path, ctx, content_hash, dispatch_state):
            return RunResult.FAIL

        if roster_update is not None:
            if ctx.isolate:
                logger.info(f"dry run: would update roster baseline for {roster_update.region}")
            else:
                logger.debug("Performing outstanding data write...")
                write_atomic(
                    os.path.join(self.config.data_directory, "generated", f"{roster_update.region}_nations.txt"),
                    roster_update.nations,
                    lambda f, d: f.writelines([f"{line}\n" for line in d]),
                )
        return RunResult.SUCCESS

    def is_due(self, path: str, job: DispatchJob, entry: StateEntry | None, now: datetime) -> bool:
        if (
            job.push_mode == PushMode.ALWAYS
            and entry is not None
            and now - entry.last_pushed < timedelta(hours=job.interval_hours)
        ):
            logger.info(f"Dispatch {path} not due yet")
            return False
        return True

    def prepare_nations(self, region: str, ctx: PassContext) -> RegionNationsUpdate | None:
        logger.info(f"Generating nation data for {region}")
        nation_data = self.generate_nations(region, ctx.isolate)
        if nation_data is None:
            return None

        ctx.extra_context.setdefault(region, {}).setdefault(
            "nations", NationsData(total=set(), new=set(), gone=set())
        ).update(nation_data)
        logger.debug(ctx.extra_context[region]["nations"].get("new"))
        self.generated_data[(region, RequiresData.NATIONS)] = True
        return RegionNationsUpdate(region, nation_data["total"])

    def fetch_initial_text(self, job: DispatchJob, ctx: PassContext) -> StateEntry | None:
        if job.id is None:
            return None
        if ctx.isolate:
            logger.info(f"dry run: would fetch dispatch {job.id} for comparison")
            return None
        try:
            current_hash = compute_content_hash(self.requester.get_dispatch(job.id).text)
            logger.debug("Hash of pre-existing text: " + current_hash)
            return StateEntry(current_hash, ctx.now)
        except (RuntimeError, ValueError, RequestException):
            logger.warning(f"Failed to fetch dispatch {job.id}, cannot check current hash")
            return None

    def push(
        self,
        dispatch: Dispatch,
        nation: str,
        path: str,
        ctx: PassContext,
        content_hash: str,
        dispatch_state: StateEntry | None,
    ) -> bool:
        state_key = os.path.basename(path)

        if ctx.no_push:
            action = "create" if dispatch.d_id is None else "edit"
            logger.info(f"dry run: would {action} dispatch {dispatch.d_id} {path}")
            logger.info(f"dry run: would update state to: {StateEntry(content_hash, ctx.now)}")
            return True

        if dispatch.d_id is not None:
            try:
                self.requester.edit_dispatch(dispatch, nation)
                ctx.state[state_key] = StateEntry(content_hash, ctx.now)
                if dispatch_state is not None:
                    ctx.state[state_key].id_ = dispatch_state.id_
            except (RuntimeError, RequestException) as e:
                reason = redact_token(str(e))
                logger.error(f"Failed to edit dispatch {dispatch.d_id} ({nation}, {path}): {reason}")
                return False
            return True

        logger.warning(f"Dispatch {path} has no ID, trying to create instead of editing")
        try:
            new_id = self.requester.create_dispatch(dispatch, nation)
            ctx.state[state_key] = StateEntry(content_hash, ctx.now, new_id)
        except (RuntimeError, RequestException) as e:
            reason = redact_token(str(e))
            logger.error(f"Failed to create dispatch for {nation} ({path}): {reason}")
            return False
        return True
