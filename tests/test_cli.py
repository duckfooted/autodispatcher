from autodispatcher.cli import parse_args


def test_dry_run_bare_flag_defaults_to_pushes():
    assert parse_args(["--config", "x", "--dry-run"]).dry_run == "pushes"


def test_dry_run_all():
    assert parse_args(["--config", "x", "--dry-run", "all"]).dry_run == "all"
    assert parse_args(["--config", "x", "--dry-run=all"]).dry_run == "all"


def test_without_dry_run_flag_is_none():
    assert parse_args(["--config", "x"]).dry_run is None
