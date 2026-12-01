import argparse
import logging
import sys

from autodispatcher.config import ConfigError, load_config
from autodispatcher.dispatcher import AutoDispatcher, DryRunMode

logger = logging.getLogger(__name__)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="autodispatcher",
        description="Render dispatch templates and push them to NS.",
    )
    parser.add_argument(
        "--config",
        type=str,
        required=True,
        help="Path to the TOML configuration file.",
    )
    parser.add_argument(
        "--dry-run",
        nargs="?",
        const="pushes",
        choices=["pushes", "all"],
        help=(
            "Validate without pushing: 'pushes' (default when given) still updates rosters and state, "
            "'all' performs no writes and no optional API reads."
        ),
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    parser.add_argument("--fail-on-error", action="store_true", help="Exit with non-zero code if any jobs failed")
    return parser.parse_args(argv)


def main() -> None:
    args = parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO)
    try:
        config = load_config(args.config, args.dry_run == DryRunMode.NONE)
    except ConfigError as e:
        logger.error(f"Config error: {e}")
        sys.exit(1)

    dry_run = DryRunMode.NONE
    if args.dry_run == "pushes":
        dry_run = DryRunMode.NO_PUSH
    elif args.dry_run == "all":
        dry_run = DryRunMode.ALL

    dispatcher = AutoDispatcher(config)
    try:
        all_succeeded = dispatcher.run(dry_run)
    except Exception as e:
        logger.exception(f"Run failed: {e}")
        sys.exit(2)

    if args.fail_on_error and not all_succeeded:
        sys.exit(3)
