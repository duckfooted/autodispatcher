import pytest
from jinja2.exceptions import UndefinedError

from autodispatcher import PushMode, RequiresData
from autodispatcher.render_dispatch import (
    TemplateRenderer,
    fmt_mask_link,
    fmt_nation,
    fmt_nation_table,
    fmt_region,
    fmt_spoiler,
    fmt_table,
    get_dispatches,
    load_dispatch,
    parse_interval,
)

# --- parse_interval


def test_parse_interval_hours():
    assert parse_interval("24h") == 24


def test_parse_interval_days():
    assert parse_interval("7d") == 168


def test_parse_interval_tolerates_case_and_whitespace():
    assert parse_interval(" 48H ") == 48


@pytest.mark.parametrize("value", ["0h", "24x", "", "abc", "-4h"])
def test_parse_interval_rejects_invalid(value):
    with pytest.raises(ValueError, match="interval"):
        parse_interval(value)


# --- get_dispatches


def test_get_dispatches_yields_only_toml(tmp_path):
    (tmp_path / "a.toml").write_text("")
    (tmp_path / "b.txt").write_text("")
    (tmp_path / "sub.toml").write_text("")
    assert sorted(get_dispatches(str(tmp_path))) == ["a.toml", "sub.toml"]


# --- load_dispatch


def write_job(tmp_path, body, name="job.toml"):
    path = tmp_path / name
    path.write_text(body)
    return str(path)


BASE_JOB = 'template = "t.tmpl"\ntitle = "T"\n'


def test_load_dispatch_defaults(tmp_path):
    job = load_dispatch(write_job(tmp_path, BASE_JOB))
    assert job.template == "t.tmpl"
    assert job.title == "T"
    assert job.id is None
    assert job.category == ("bulletin", "news")
    assert job.push_mode == PushMode.ON_CHANGE
    assert job.requires == RequiresData.NONE
    assert job.compare_initial_text is False
    assert job.interval_hours == 24


def test_load_dispatch_reads_push_mode(tmp_path):
    always = load_dispatch(write_job(tmp_path, BASE_JOB + 'push_mode = "always"\n'))
    assert always.push_mode == PushMode.ALWAYS
    onchange = load_dispatch(write_job(tmp_path, BASE_JOB + 'push_mode = "on_change"\n', "b.toml"))
    assert onchange.push_mode == PushMode.ON_CHANGE


def test_load_dispatch_unknown_push_mode_warns_and_defaults(tmp_path, caplog):
    job = load_dispatch(write_job(tmp_path, BASE_JOB + 'push_mode = "bogus"\n'))
    assert job.push_mode == PushMode.ON_CHANGE
    assert "Unknown push mode bogus" in caplog.text


def test_load_dispatch_requires_nations(tmp_path):
    job = load_dispatch(write_job(tmp_path, BASE_JOB + 'requires = "nations"\n'))
    assert job.requires == RequiresData.NATIONS


def test_load_dispatch_category_pair(tmp_path):
    job = load_dispatch(write_job(tmp_path, BASE_JOB + 'category = "factbook"\nsubcategory = "history"\n'))
    assert job.category == ("factbook", "history")


def test_load_dispatch_interval(tmp_path):
    job = load_dispatch(write_job(tmp_path, BASE_JOB + 'interval = "7d"\n'))
    assert job.interval_hours == 168


def test_load_dispatch_invalid_interval_warns_and_defaults(tmp_path, caplog):
    job = load_dispatch(write_job(tmp_path, BASE_JOB + 'interval = "5x"\n'))
    assert job.interval_hours == 24
    assert "Failed to parse interval" in caplog.text


def test_load_dispatch_missing_template_rejected(tmp_path):
    with pytest.raises(ValueError, match="Template unconfigured"):
        load_dispatch(write_job(tmp_path, 'title = "T"\n'))


def test_load_dispatch_missing_title_rejected(tmp_path):
    with pytest.raises(ValueError, match="Title unconfigured"):
        load_dispatch(write_job(tmp_path, 'template = "t.tmpl"\n'))


@pytest.mark.parametrize("field", ["template", "title"])
@pytest.mark.parametrize("value", ["5", "true", '["list"]'])
def test_load_dispatch_non_string_fields_rejected(tmp_path, field, value):
    template = value if field == "template" else '"t.tmpl"'
    title = value if field == "title" else '"T"'
    body = f"template = {template}\ntitle = {title}\n"
    with pytest.raises(ValueError, match="must be a string"):
        load_dispatch(write_job(tmp_path, body))


def test_load_dispatch_passthrough_fields(tmp_path):
    body = (
        BASE_JOB
        + "id = 1234\n"
        + 'nation = "testlandia"\n'
        + 'region = "testregionia"\n'
        + "compare_initial_text = true\n"
    )
    job = load_dispatch(write_job(tmp_path, body))
    assert job.id == "1234"
    assert job.nation == "testlandia"
    assert job.region == "testregionia"
    assert job.compare_initial_text is True


@pytest.mark.parametrize("snippet", ['id = "abc"', "id = true", "id = 1.5", "id = -5", "id = 0", 'id = ""'])
def test_load_dispatch_invalid_id_rejected(tmp_path, snippet):
    with pytest.raises(ValueError, match="id must be a positive integer"):
        load_dispatch(write_job(tmp_path, BASE_JOB + snippet + "\n"))


def test_load_dispatch_string_id_accepted(tmp_path):
    job = load_dispatch(write_job(tmp_path, BASE_JOB + 'id = "4242"\n'))
    assert job.id == "4242"


def test_load_dispatch_warns_on_unknown_keys(tmp_path, caplog):
    job = load_dispatch(write_job(tmp_path, BASE_JOB + 'pus_mode = "always"\n'))
    assert "Unknown key 'pus_mode'" in caplog.text
    assert job.push_mode == PushMode.ON_CHANGE  # typo did not silently enable "always"


@pytest.mark.parametrize(
    ("snippet", "match"),
    [
        ('category = 5\nsubcategory = "history"\n', "category and subcategory must be strings"),
        ('category = "factbook"\nsubcategory = 5\n', "category and subcategory must be strings"),
        ("push_mode = 5\n", "push_mode must be a string"),
        ("requires = 5\n", "requires must be a string"),
        ('compare_initial_text = "yes"\n', "compare_initial_text must be a boolean"),
    ],
)
def test_load_dispatch_invalid_types_rejected(tmp_path, snippet, match):
    with pytest.raises(ValueError, match=match):
        load_dispatch(write_job(tmp_path, BASE_JOB + snippet))


def test_load_dispatch_non_string_interval_warns_and_defaults(tmp_path, caplog):
    job = load_dispatch(write_job(tmp_path, BASE_JOB + "interval = 5\n"))
    assert job.interval_hours == 24
    assert "Failed to parse interval" in caplog.text


# --- fmt_* helpers


def test_fmt_nation_combinations():
    assert fmt_nation("a", flag=True, long=True) == "[nation=long]a[/nation]"
    assert fmt_nation("a", flag=False, long=True) == "[nation=long+noflag]a[/nation]"
    assert fmt_nation("a", flag=True, long=False) == "[nation]a[/nation]"
    assert fmt_nation("a", flag=False, long=False) == "[nation=noflag]a[/nation]"
    assert fmt_nation("a") == "[nation=long]a[/nation]"


def test_fmt_region():
    assert fmt_region("the_west_pacific") == "[region]the_west_pacific[/region]"


def test_fmt_spoiler():
    assert fmt_spoiler("hidden") == "[spoiler]hidden[/spoiler]"
    assert fmt_spoiler("hidden", "click") == "[spoiler=click]hidden[/spoiler]"


def test_fmt_mask_link():
    assert fmt_mask_link("https://x.example", "text") == "[url=https://x.example]text[/url]"


def test_fmt_table_empty():
    assert fmt_table([]) == ""


def test_fmt_table_rows():
    assert fmt_table(["a", "b", "c"], cols=2) == "[table][tr][td]a[/td][td]b[/td][/tr][tr][td]c[/td][/tr][/table]"


def test_fmt_table_noheader():
    assert fmt_table(["a"], header=False) == "[table=noheader][tr][td]a[/td][/tr][/table]"


def test_fmt_nation_table_empty():
    assert fmt_nation_table([]) == ""


def test_fmt_nation_table_rows():
    out = fmt_nation_table(["a", "b", "c"], cols=2)
    assert out == (
        "[table=plain][tr][td][nation=noflag]a[/nation][/td][td][nation=noflag]b[/nation][/td][/tr]"
        "[tr][td][nation=noflag]c[/nation][/td][/tr][/table]"
    )


def test_fmt_nation_table_with_flags():
    out = fmt_nation_table(["a", "b"], cols=1, flags=True)
    assert "[nation]a[/nation]" in out and "[nation]b[/nation]" in out


# --- TemplateRenderer


def render(template_body, context, extra=None):
    import tempfile
    from pathlib import Path

    directory = tempfile.mkdtemp()
    (Path(directory) / "t.tmpl").write_text(template_body)
    renderer = TemplateRenderer(directory, context)
    return renderer.render("t.tmpl", extra or {})


def test_renderer_merges_static_and_extra_context():
    assert render("{{ a }}-{{ b }}", {"a": "1"}, {"b": "2"}) == "1-2"


def test_renderer_custom_filters():
    assert render("{{ name | nation }}", {}, {"name": "testlandia"}) == "[nation=long]testlandia[/nation]"
    assert render("{{ r | region }}", {}, {"r": "testregionia"}) == "[region]testregionia[/region]"
    assert render("{{ s | spoiler }}", {}, {"s": "x"}) == "[spoiler]x[/spoiler]"
    assert render("{{ l | mask_link('nm') }}", {}, {"l": "https://x"}) == "[url=https://x]nm[/url]"
    assert render("{{ vals | table }}", {}, {"vals": ["a", "b"]}) == "[table][tr][td]a[/td][td]b[/td][/tr][/table]"


def test_renderer_nationtable_filter():
    out = render("{{ vals | nationtable }}", {}, {"vals": ["a", "b"]})
    assert "[table=plain]" in out and "[nation=noflag]a[/nation]" in out


def test_renderer_undefined_variable_aborts():
    # StrictUndefined: the README-promised behavior -- render raises instead of emitting an empty payload
    with pytest.raises(UndefinedError):
        render("Hello {{ undefined_var }} end", {})
