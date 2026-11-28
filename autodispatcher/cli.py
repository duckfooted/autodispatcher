import argparse
import logging
from sys import exit

from autodispatcher.config import ConfigError, load_config
from autodispatcher.dispatcher import AutoDispatcher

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
        action="store_true",
        help="Render and validate all jobs without pushing anything.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    args = parser.parse_args(argv)
    return args


def main():
    args = parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO)
    try:
        config = load_config(args.config)
    except ConfigError as e:
        logger.error(f"Config error: {e}")
        exit(1)

    dispatcher = AutoDispatcher(config)
    try:
        dispatcher.run(args.dry_run)
    except Exception as e:
        logger.error(e)
        exit(1)
