import json
import logging
import os
import time
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

from autodispatcher import AppConfig, Dispatch
from autodispatcher.dispatcher import (
    AutoDispatcher,
    DryRunMode,
    StateEntry,
    compute_content_hash,
    load_state,
    save_state,
    write_atomic,
)


def write_template(app_config, name, body):
    path = Path(app_config.templates_directory) / name
    path.write_text(body)
    return name


def write_job(app_config, name, body):
    path = Path(app_config.dispatch_directory) / f"{name}.toml"
    path.write_text(body)
    return str(path)


class FakeRequester:
    def __init__(self):
        self.edits = []
        self.creates = []
        self.nations_calls = []
        self.get_dispatch_calls = []
        self.dispatch_text = "live body"
        self.nations_result = {"alpha", "beta"}
        self.nations_error = None

    def get_nations(self, region):
        self.nations_calls.append(region)
        if self.nations_error is not None:
            raise self.nations_error
        return self.nations_result

    def get_dispatch(self, d_id):
        self.get_dispatch_calls.append(d_id)
        return Dispatch(d_id=d_id, title="Live", text=self.dispatch_text)

    def edit_dispatch(self, dis, nation):
        self.edits.append((dis, nation))
        return dis.d_id

    def create_dispatch(self, dis, nation):
        self.creates.append((dis, nation))
        return "999"


def make_dispatcher(app_config, requester=None):
    dispatcher = AutoDispatcher(app_config)
    dispatcher.requester = requester or FakeRequester()
    return dispatcher


# --- hashing


def test_compute_content_hash_is_deterministic():
    assert compute_content_hash("body") == compute_content_hash("body")
    assert compute_content_hash("body") != compute_content_hash("other")


# --- state


def test_state_round_trip_with_id(tmp_path):
    entry = StateEntry("hash1", datetime(2026, 1, 1, 12, 0, tzinfo=UTC), "42")
    path = str(tmp_path / "state.json")
    save_state(path, {"job.toml": entry})
    assert load_state(path)["job.toml"] == entry


def test_state_round_trip_without_id(tmp_path):
    entry = StateEntry("hash1", datetime(2026, 1, 1, 12, 0, tzinfo=UTC))
    path = str(tmp_path / "state.json")
    save_state(path, {"job.toml": entry})
    loaded = load_state(path)
    assert loaded["job.toml"].id_ is None


def test_load_state_missing_file(tmp_path):
    assert load_state(str(tmp_path / "absent.json")) == {}


def test_load_state_malformed_json_warns(tmp_path, caplog):
    path = tmp_path / "state.json"
    path.write_text("{not json")
    assert load_state(str(path)) == {}
    assert "Failed to parse state" in caplog.text


def test_load_state_aware_timestamps_pass_through(tmp_path):
    entry = StateEntry("h", datetime(2026, 6, 1, 12, 0, tzinfo=UTC), "7")
    path = str(tmp_path / "state.json")
    save_state(path, {"j.toml": entry})
    loaded = load_state(path)
    assert loaded["j.toml"].last_pushed.utcoffset() == timedelta(0)
    assert loaded["j.toml"] == entry


def test_load_state_migrates_legacy_naive_timestamps_utc(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"state": {"j.toml": {"content_hash": "h", "last_pushed": "2026-11-30T09:00:00"}}}))
    monkeypatch.setenv("TZ", "UTC0")
    time.tzset()
    try:
        assert load_state(str(path))["j.toml"].last_pushed == datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
    finally:
        time.tzset()


def test_load_state_migrates_legacy_naive_timestamps_offset(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"state": {"j.toml": {"content_hash": "h", "last_pushed": "2026-11-30T09:00:00"}}}))
    monkeypatch.setenv("TZ", "XXX-9")  # POSIX TZ: UTC+9
    time.tzset()
    try:
        expected = datetime(2026, 11, 30, 9, 0, tzinfo=timezone(timedelta(hours=9))).astimezone(UTC)
        assert load_state(str(path))["j.toml"].last_pushed == expected
    finally:
        time.tzset()


def test_load_state_migrates_absolute_path_keys(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(
        json.dumps(
            {
                "state": {
                    "/var/lib/autodispatcher/dispatches/job.toml": {
                        "content_hash": "h",
                        "last_pushed": "2026-11-30T09:00:00+00:00",
                        "id": "42",
                    }
                }
            }
        )
    )
    assert load_state(str(path))["job.toml"] == StateEntry("h", datetime(2026, 11, 30, 9, 0, tzinfo=UTC), "42")


# --- write_atomic


def test_write_atomic_writes_content(tmp_path):
    target = tmp_path / "out.json"
    write_atomic(str(target), {"state": {}}, lambda f, d: json.dump(d, f))
    assert json.loads(target.read_text()) == {"state": {}}


def test_write_atomic_failure_does_not_propagate(tmp_path, caplog):
    target = tmp_path / "out.json"
    target.write_text("original")

    def broken(file, data):
        raise RuntimeError("disk full")

    write_atomic(str(target), {}, broken)
    assert target.read_text() == "original"
    assert "Failed to write" in caplog.text and str(target) in caplog.text
    assert "subsequent runs may repeat work" in caplog.text


# --- run(): throttling and change detection


def test_run_always_mode_skips_inside_interval(app_config):
    template = write_template(app_config, "t.tmpl", "body")
    Path(app_config.dispatch_directory, "job.toml").write_text(
        f'template = "{template}"\ntitle = "T"\npush_mode = "always"\ninterval = "24h"\n'
    )
    requester = FakeRequester()
    state_path = app_config.state_path
    job_path = "job.toml"
    save_state(state_path, {job_path: StateEntry("x", datetime.now(UTC) - timedelta(hours=1))})
    make_dispatcher(app_config, requester).run()
    assert requester.edits == [] and requester.creates == []


def test_run_always_mode_pushes_after_interval(app_config):
    template = write_template(app_config, "t.tmpl", "body")
    job_path = "job.toml"
    Path(app_config.dispatch_directory, "job.toml").write_text(
        f'template = "{template}"\ntitle = "T"\npush_mode = "always"\ninterval = "24h"\n'
    )
    requester = FakeRequester()
    save_state(app_config.state_path, {job_path: StateEntry("x", datetime.now(UTC) - timedelta(hours=25))})
    make_dispatcher(app_config, requester).run()
    assert len(requester.creates) == 1  # no id in job or state, so the push is a create


def test_run_on_change_skips_unchanged(app_config):
    template = write_template(app_config, "t.tmpl", "body")
    job_path = "job.toml"
    Path(app_config.dispatch_directory, "job.toml").write_text(f'template = "{template}"\ntitle = "T"\n')
    requester = FakeRequester()
    save_state(app_config.state_path, {job_path: StateEntry(compute_content_hash("body"), datetime.now(UTC))})
    make_dispatcher(app_config, requester).run()
    assert requester.edits == [] and requester.creates == []


def test_run_on_change_pushes_when_changed(app_config):
    template = write_template(app_config, "t.tmpl", "body")
    job_path = "job.toml"
    Path(app_config.dispatch_directory, "job.toml").write_text(f'template = "{template}"\ntitle = "T"\n')
    requester = FakeRequester()
    save_state(app_config.state_path, {job_path: StateEntry("stale-hash", datetime.now(UTC), "42")})
    make_dispatcher(app_config, requester).run()
    assert len(requester.edits) == 1
    assert load_state(app_config.state_path)[job_path].content_hash == compute_content_hash("body")


def test_run_compare_initial_text_skips_when_identical(app_config):
    template = write_template(app_config, "t.tmpl", "body")
    Path(app_config.dispatch_directory, "job.toml").write_text(
        f'template = "{template}"\ntitle = "T"\nid = 42\ncompare_initial_text = true\n'
    )
    requester = FakeRequester()
    requester.dispatch_text = "body"
    make_dispatcher(app_config, requester).run()
    assert requester.get_dispatch_calls == ["42"]
    assert requester.edits == []
    assert load_state(app_config.state_path)["job.toml"].content_hash == (compute_content_hash("body"))


def test_run_compare_initial_text_pushes_when_different(app_config):
    template = write_template(app_config, "t.tmpl", "body")
    Path(app_config.dispatch_directory, "job.toml").write_text(
        f'template = "{template}"\ntitle = "T"\nid = 42\ncompare_initial_text = true\n'
    )
    requester = FakeRequester()
    requester.dispatch_text = "different live text"
    make_dispatcher(app_config, requester).run()
    assert requester.get_dispatch_calls == ["42"]
    assert len(requester.edits) == 1


def test_run_compare_initial_text_without_id_does_not_fetch(app_config):
    template = write_template(app_config, "t.tmpl", "body")
    Path(app_config.dispatch_directory, "job.toml").write_text(
        f'template = "{template}"\ntitle = "T"\ncompare_initial_text = true\n'
    )
    requester = FakeRequester()
    make_dispatcher(app_config, requester).run()
    assert requester.get_dispatch_calls == []
    assert len(requester.creates) == 1


def test_run_creates_when_no_id(app_config):
    template = write_template(app_config, "t.tmpl", "body")
    job_path = "job.toml"
    Path(app_config.dispatch_directory, "job.toml").write_text(f'template = "{template}"\ntitle = "T"\n')
    requester = FakeRequester()
    make_dispatcher(app_config, requester).run()
    assert len(requester.creates) == 1
    assert load_state(app_config.state_path)[job_path].id_ == "999"


def test_run_reuses_id_from_state(app_config):
    template = write_template(app_config, "t.tmpl", "new body")
    job_path = "job.toml"
    Path(app_config.dispatch_directory, "job.toml").write_text(f'template = "{template}"\ntitle = "T"\n')
    requester = FakeRequester()
    save_state(app_config.state_path, {job_path: StateEntry("stale", datetime.now(UTC), "42")})
    make_dispatcher(app_config, requester).run()
    assert requester.creates == []
    assert requester.edits[0][0].d_id == "42"


# --- run(): data generation


def nations_job_template(app_config, name="job"):
    template = write_template(app_config, f"{name}.tmpl", "{{ test_region.nations.total | join(',') }}")
    body = f'template = "{template}"\ntitle = "T"\nrequires = "nations"\n'
    return Path(app_config.dispatch_directory, f"{name}.toml"), body


def test_run_nations_data_flows_into_template(app_config):
    job_path, body = nations_job_template(app_config)
    job_path.write_text(body)

    # first run: no previous roster, so the job fails while the baseline is saved
    make_dispatcher(app_config, FakeRequester()).run()
    assert load_state(app_config.state_path) == {}

    # second run: the roster exists, the template receives the nation data
    requester2 = FakeRequester()
    requester2.nations_result = {"alpha", "beta"}
    make_dispatcher(app_config, requester2).run()
    assert requester2.nations_calls == ["test_region"]
    assert len(requester2.creates) == 1
    assert set(requester2.creates[0][0].text.split(",")) == {"alpha", "beta"}


def test_run_nations_data_fetched_once_per_region(app_config):
    # roster already persisted by an earlier pass
    Path(app_config.data_directory, "generated", "test_region_nations.txt").write_text("alpha\nbeta\n")
    _, body1 = nations_job_template(app_config, "one")
    Path(app_config.dispatch_directory, "one.toml").write_text(body1)
    _, body2 = nations_job_template(app_config, "two")
    Path(app_config.dispatch_directory, "two.toml").write_text(body2)
    requester = FakeRequester()
    make_dispatcher(app_config, requester).run()
    assert requester.nations_calls == ["test_region"]
    assert len(requester.creates) == 2


def test_run_nations_roster_persisted_and_diffed(app_config):
    roster = Path(app_config.data_directory, "generated", "test_region_nations.txt")
    template = write_template(
        app_config, "diff.tmpl", "{{ test_region.nations.new | join(',') }}/{{ test_region.nations.gone | join(',') }}"
    )
    Path(app_config.dispatch_directory, "job.toml").write_text(
        f'template = "{template}"\ntitle = "T"\nrequires = "nations"\n'
    )

    # first run: no previous roster exists, so the job cannot diff yet and fails
    make_dispatcher(app_config, FakeRequester()).run()
    assert roster.exists()
    assert {line.strip() for line in roster.read_text().splitlines()} == {"alpha", "beta"}
    assert load_state(app_config.state_path) == {}

    # second run: diff against the persisted roster
    requester2 = FakeRequester()
    requester2.nations_result = {"beta", "gamma"}  # gamma arrived, alpha left
    make_dispatcher(app_config, requester2).run()
    new_names, gone_names = requester2.creates[0][0].text.split("/")
    assert {new_names, gone_names} == {"gamma", "alpha"}
    assert {line.strip() for line in roster.read_text().splitlines()} == {"beta", "gamma"}


def test_run_survives_nations_fetch_failure(app_config, caplog):
    _, body = nations_job_template(app_config, "bad")
    Path(app_config.dispatch_directory, "bad.toml").write_text(body)
    template = write_template(app_config, "t.tmpl", "body")
    Path(app_config.dispatch_directory, "good.toml").write_text(f'template = "{template}"\ntitle = "T"\n')
    requester = FakeRequester()
    requester.nations_error = ValueError("Invalid nation list!")
    make_dispatcher(app_config, requester).run()
    assert "Could not fetch new nations" in caplog.text
    assert len(requester.creates) == 1  # the good job still ran


# --- run(): error containment and dry run


def test_run_survives_missing_template(app_config, caplog):
    Path(app_config.dispatch_directory, "bad.toml").write_text('template = "missing.tmpl"\ntitle = "T"\n')
    template = write_template(app_config, "t.tmpl", "body")
    Path(app_config.dispatch_directory, "good.toml").write_text(f'template = "{template}"\ntitle = "T"\nid = 1\n')
    requester = FakeRequester()
    make_dispatcher(app_config, requester).run()
    assert "Could not render missing.tmpl" in caplog.text
    assert len(requester.edits) == 1


def test_run_survives_undefined_template_variable(app_config, caplog):
    Path(app_config.dispatch_directory, "strict.toml").write_text('template = "strict.tmpl"\ntitle = "T"\n')
    write_template(app_config, "strict.tmpl", "Hello {{ undefined_var }}")
    template = write_template(app_config, "t.tmpl", "body")
    Path(app_config.dispatch_directory, "good.toml").write_text(f'template = "{template}"\ntitle = "T"\nid = 1\n')
    requester = FakeRequester()
    make_dispatcher(app_config, requester).run()
    assert "Could not render strict.tmpl" in caplog.text
    assert len(requester.edits) == 1


def test_run_dry_run_pushes_makes_no_push_requests(app_config):
    template = write_template(app_config, "t.tmpl", "body")
    Path(app_config.dispatch_directory, "job.toml").write_text(
        f'template = "{template}"\ntitle = "T"\nid = 42\ncompare_initial_text = true\npush_mode = "always"\n'
    )
    requester = FakeRequester()
    make_dispatcher(app_config, requester).run(DryRunMode.NO_PUSH)
    assert requester.edits == [] and requester.creates == [] and requester.get_dispatch_calls == []
    assert load_state(app_config.state_path) == {}


def test_run_dry_run_all_makes_no_requests_or_writes(app_config):
    template = write_template(app_config, "t.tmpl", "body")
    Path(app_config.dispatch_directory, "job.toml").write_text(
        f'template = "{template}"\ntitle = "T"\nid = 42\ncompare_initial_text = true\npush_mode = "on_change"\n'
    )
    requester = FakeRequester()
    make_dispatcher(app_config, requester).run(DryRunMode.ALL)
    assert requester.edits == [] and requester.creates == [] and requester.get_dispatch_calls == []
    assert not Path(app_config.state_path).exists()


def test_run_dry_run_all_preserves_roster_baseline(app_config):
    template = write_template(app_config, "t.tmpl", "{{ test_region.nations.total | join(',') }}")
    roster = Path(app_config.data_directory, "generated", "test_region_nations.txt")
    roster.write_text("alpha\n")
    Path(app_config.dispatch_directory, "job.toml").write_text(
        f'template = "{template}"\ntitle = "T"\nid = 1\nrequires = "nations"\n'
    )
    requester = FakeRequester()
    requester.nations_result = {"alpha", "beta"}
    before = roster.read_bytes()
    make_dispatcher(app_config, requester).run(DryRunMode.ALL)
    assert requester.get_dispatch_calls == [] and requester.edits == [] and requester.creates == []
    assert roster.read_bytes() == before
    assert not Path(app_config.state_path).exists()


def test_run_dry_run_all_first_run_leaves_no_roster(app_config):
    template = write_template(app_config, "t.tmpl", "{{ test_region.nations.total | join(',') }}")
    Path(app_config.dispatch_directory, "job.toml").write_text(
        f'template = "{template}"\ntitle = "T"\nid = 1\nrequires = "nations"\n'
    )
    roster = Path(app_config.data_directory, "generated", "test_region_nations.txt")
    succeeded = make_dispatcher(app_config, FakeRequester()).run(DryRunMode.ALL)
    assert succeeded is False  # first run cannot diff yet, same as a real first run
    assert not roster.exists()
    assert not Path(app_config.state_path).exists()


def test_run_dry_run_pushes_still_writes_roster_baseline(app_config):
    template = write_template(app_config, "t.tmpl", "{{ test_region.nations.total | join(',') }}")
    Path(app_config.dispatch_directory, "job.toml").write_text(
        f'template = "{template}"\ntitle = "T"\nid = 1\nrequires = "nations"\n'
    )
    roster = Path(app_config.data_directory, "generated", "test_region_nations.txt")
    requester = FakeRequester()
    succeeded = make_dispatcher(app_config, requester).run(DryRunMode.NO_PUSH)
    assert succeeded is False  # job fails exactly as in a real first run
    assert roster.exists()
    assert {line.strip() for line in roster.read_text().splitlines()} == set(requester.nations_result)


def test_run_dry_run_pushes_performs_compare_fetch(app_config):
    template = write_template(app_config, "t.tmpl", "body")
    Path(app_config.dispatch_directory, "job.toml").write_text(
        f'template = "{template}"\ntitle = "T"\nid = 42\ncompare_initial_text = true\npush_mode = "on_change"\n'
    )
    requester = FakeRequester()
    requester.dispatch_text = "body"
    succeeded = make_dispatcher(app_config, requester).run(DryRunMode.NO_PUSH)
    assert succeeded
    assert requester.get_dispatch_calls == ["42"]
    assert requester.edits == [] and requester.creates == []
    assert load_state(app_config.state_path)["job.toml"].content_hash == (compute_content_hash("body"))


def test_run_applies_default_nation(app_config):
    template = write_template(app_config, "t.tmpl", "body")
    Path(app_config.dispatch_directory, "job.toml").write_text(f'template = "{template}"\ntitle = "T"\nid = 42\n')
    requester = FakeRequester()
    make_dispatcher(app_config, requester).run()
    assert requester.edits[0][1] == "test_nation"


def test_run_summary_counts(app_config, caplog):
    caplog.set_level(logging.INFO)
    Path(app_config.dispatch_directory, "bad.toml").write_text('template = "missing.tmpl"\ntitle = "T"\n')
    template = write_template(app_config, "t.tmpl", "body")
    Path(app_config.dispatch_directory, "good.toml").write_text(f'template = "{template}"\ntitle = "T"\nid = 1\n')
    make_dispatcher(app_config).run()
    assert "1 succeeded, 0 skipped, 1 failed" in caplog.text


# --- config defaults wiring


def test_default_nation_region_normalized(tmp_path):
    from autodispatcher.config import load_config

    for name in ("dispatches", "templates", "data"):
        (tmp_path / name).mkdir()
    (tmp_path / "creds.json").write_text("{}")
    body = (
        f'dispatch_directory = "{tmp_path}/dispatches"\n'
        f'template_directory = "{tmp_path}/templates"\n'
        f'data_directory = "{tmp_path}/data"\n'
        f'state_path = "{tmp_path}/state.json"\n'
        f'credentials_path = "{tmp_path}/creds.json"\n'
        'api_url = "https://api.invalid/cgi-bin/api.cgi"\n'
        'user_agent = "pytest-agent"\n'
        'default_nation = "My Nation"\n'
        'default_region = "My Region"\n'
    )
    (tmp_path / "config.toml").write_text(body)
    config = load_config(str(tmp_path / "config.toml"))
    assert config.default_nation == "my_nation"
    assert config.default_region == "my_region"


def test_app_config_wiring(tmp_path):
    config = AppConfig(
        dispatch_directory=str(tmp_path),
        templates_directory=str(tmp_path),
        data_directory=str(tmp_path),
        state_path=str(tmp_path / "s.json"),
        credentials_path=str(tmp_path / "c.json"),
        api_url="https://api.invalid/",
        user_agent="u",
        default_nation="n",
        default_region="r",
    )
    assert config.state_path == str(tmp_path / "s.json")
    assert os.path.isdir(config.dispatch_directory)
