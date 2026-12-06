import pytest

from autodispatcher import Dispatch
from autodispatcher.api import (
    APIRequester,
    HTTPMethod,
    fix_dispatch_text,
    lookup_catnumber,
    redact_token,
)

XML_DISPATCH = (
    "<RESPONSE><TITLE>Some &amp; Title</TITLE><TEXT>Body text</TEXT>"
    "<CATEGORY>bulletin</CATEGORY><SUBCATEGORY>news</SUBCATEGORY></RESPONSE>"
)


def make_requester(app_config, session):
    requester = APIRequester(app_config)
    requester.session = session
    return requester


# --- pure helpers


@pytest.mark.parametrize(
    ("cat", "subcat", "expected"),
    [
        ("factbook", "history", ("1", "101")),
        ("bulletin", "news", ("3", "315")),
        ("bulletin", "campaign", ("3", "385")),
        ("account", "drama", ("5", "535")),
        ("meta", "gameplay", ("8", "835")),
    ],
)
def test_lookup_catnumber_valid(cat, subcat, expected):
    assert lookup_catnumber(cat, subcat) == expected


def test_lookup_catnumber_unknown_falls_back():
    assert lookup_catnumber("nonsense", "alsobad") == ("3", "315")


def test_fix_dispatch_text_unescapes_entities():
    assert fix_dispatch_text("Tom &amp; Jerry &lt;3") == "Tom & Jerry <3"


def test_fix_dispatch_text_preserves_unicode():
    # latin-1 chars pass through; non-latin1 chars round-trip through entities back to themselves
    assert fix_dispatch_text("ü €") == "ü €"


def test_redact_token_variants():
    assert redact_token("a?b=1&token=abc123") == "a?b=1&token=<redacted>"
    assert redact_token("token=abc123") == "token=<redacted>"
    assert redact_token("no token present") == "no token present"


# --- make_request


def test_make_request_sends_autologin_for_known_nation(app_config, session_factory):
    session = session_factory()
    requester = make_requester(app_config, session)
    requester.make_request({"nation": "test_nation", "q": "nations"})
    assert session.calls[0]["headers"]["X-Autologin"] == "fake-autologin-token"


def test_make_request_no_autologin_for_unknown_nation_or_string_params(app_config, session_factory):
    session = session_factory()
    requester = make_requester(app_config, session)
    requester.make_request({"nation": "stranger", "q": "nations"})
    requester.make_request("q=dispatch;dispatchid=1")
    assert "X-Autologin" not in session.calls[0]["headers"]
    assert "X-Autologin" not in session.calls[1]["headers"]


def test_make_request_retries_on_401_with_reloaded_auth(app_config, session_factory, response_factory):
    session = session_factory([response_factory(text="denied", status_code=401), response_factory(text="ok")])
    requester = make_requester(app_config, session)
    res = requester.make_request({"nation": "test_nation"})
    assert res.status_code == 200
    assert len(session.calls) == 2
    assert session.calls[0]["method"] == "GET"
    assert session.calls[1]["method"] == "GET"
    assert session.calls[0]["headers"]["X-Autologin"] == "fake-autologin-token"
    assert session.calls[1]["headers"]["X-Autologin"] == "fake-autologin-token"


def test_make_request_retries_401_with_post_method(app_config, session_factory, response_factory):
    session = session_factory(
        [
            response_factory(text="denied", status_code=401, method="POST"),
            response_factory(text="ok", method="POST"),
        ]
    )
    requester = make_requester(app_config, session)
    res = requester.make_request({"nation": "test_nation", "q": "dispatch"}, HTTPMethod.POST)
    assert res.status_code == 200
    assert len(session.calls) == 2
    assert session.calls[0]["method"] == "POST"
    assert session.calls[1]["method"] == "POST"
    assert session.calls[1]["params"] == {"nation": "test_nation", "q": "dispatch"}


def test_make_request_captures_xpin_for_later_requests(app_config, session_factory, response_factory):
    session = session_factory([response_factory(text="ok", headers={"X-Pin": "777"})])
    requester = make_requester(app_config, session)
    requester.make_request({"nation": "test_nation"})
    assert requester.session.headers["X-Pin"] == "777"


def test_make_request_returns_401_when_auth_unreadable(tmp_path, session_factory, response_factory, caplog):
    from autodispatcher import AppConfig

    config = AppConfig(
        dispatch_directory=str(tmp_path),
        templates_directory=str(tmp_path),
        data_directory=str(tmp_path),
        state_path=str(tmp_path / "state.json"),
        credentials_path=str(tmp_path / "missing.json"),
        api_url="https://api.invalid/cgi-bin/api.cgi",
        user_agent="pytest-agent",
        default_nation="test_nation",
        default_region="test_region",
    )
    session = session_factory([response_factory(text="denied", status_code=401)])
    requester = APIRequester(config)  # logs a warning, auth stays empty
    requester.session = session
    res = requester.make_request({"nation": "test_nation"})
    assert res.status_code == 401
    # load_auth fails, so no retry happens
    assert len(session.calls) == 1
    assert "X-Autologin" not in session.calls[0]["headers"]
    assert "Failed to read authentification" in caplog.text


def test_retry_adapter_configuration(app_config):
    adapter = APIRequester(app_config).session.adapters["https://"]
    assert adapter.max_retries.status_forcelist == (502, 503, 504)
    assert adapter.max_retries.backoff_factor == 0.5
    assert "POST" in adapter.max_retries.allowed_methods


# --- get_nations


def test_get_nations_parses_list(app_config, session_factory, response_factory):
    session = session_factory([response_factory("<RESPONSE><NATIONS>a:b:c</NATIONS></RESPONSE>")])
    assert make_requester(app_config, session).get_nations("test_region") == {"a", "b", "c"}


def test_get_nations_missing_tag_raises(app_config, session_factory, response_factory):
    session = session_factory([response_factory("<RESPONSE></RESPONSE>")])
    with pytest.raises(ValueError, match="Invalid nation list"):
        make_requester(app_config, session).get_nations("test_region")


def test_get_nations_http_error_raises(app_config, session_factory, response_factory):
    session = session_factory([response_factory(text="nope", status_code=404)])
    with pytest.raises(RuntimeError, match="Could not fetch nations"):
        make_requester(app_config, session).get_nations("test_region")


# --- get_dispatch


def test_get_dispatch_parses_and_unescapes(app_config, session_factory, response_factory):
    session = session_factory([response_factory(XML_DISPATCH)])
    dis = make_requester(app_config, session).get_dispatch("77")
    assert dis.d_id == "77"
    assert dis.title == "Some & Title"
    assert dis.text == "Body text"
    assert (dis.cat, dis.subcat) == ("3", "315")


def test_get_dispatch_queries_the_requested_id(app_config, session_factory, response_factory):
    session = session_factory([response_factory(XML_DISPATCH)])
    make_requester(app_config, session).get_dispatch("4242")
    assert session.calls[0]["params"] == "q=dispatch;dispatchid=4242"


def test_get_dispatch_missing_title_raises(app_config, session_factory, response_factory):
    session = session_factory([response_factory("<RESPONSE><TEXT>Body</TEXT></RESPONSE>")])
    with pytest.raises(ValueError, match="Invalid dispatch"):
        make_requester(app_config, session).get_dispatch("77")


def test_get_dispatch_http_error_raises(app_config, session_factory, response_factory):
    session = session_factory([response_factory(text="nope", status_code=404)])
    with pytest.raises(RuntimeError, match="Could not fetch dispatch"):
        make_requester(app_config, session).get_dispatch("77")


# --- edit_dispatch


def make_dispatcher_response_flow(session_factory, response_factory, *, prepared=True, executed=True):
    prepare = response_factory("<RESPONSE><SUCCESS>tok123</SUCCESS></RESPONSE>" if prepared else "<RESPONSE/>")
    execute = response_factory("<RESPONSE><SUCCESS>done</SUCCESS></RESPONSE>" if executed else "<RESPONSE/>")
    return session_factory([prepare, execute])


def test_edit_dispatch_sends_prepare_then_execute(app_config, session_factory, response_factory):
    session = make_dispatcher_response_flow(session_factory, response_factory)
    requester = make_requester(app_config, session)
    assert requester.edit_dispatch(Dispatch("42", "T", "B"), "test_nation") == "42"
    prepare, execute = session.calls[0]["params"], session.calls[1]["params"]
    assert session.calls[0]["method"] == "POST"
    assert session.calls[1]["method"] == "POST"
    assert prepare["mode"] == "prepare" and prepare["dispatchid"] == "42" and prepare["nation"] == "test_nation"
    assert execute["mode"] == "execute" and execute["token"] == "tok123" and execute["dispatchid"] == "42"


def test_edit_dispatch_requires_id(app_config, session_factory):
    with pytest.raises(RuntimeError, match="no ID to edit"):
        make_requester(app_config, session_factory()).edit_dispatch(Dispatch(None, "T", "B"), "test_nation")


def test_edit_dispatch_prepare_failure(app_config, session_factory, response_factory):
    session = session_factory([response_factory(text="bad", status_code=500)])
    with pytest.raises(RuntimeError, match="Failed to edit"):
        make_requester(app_config, session).edit_dispatch(Dispatch("42", "T", "B"), "test_nation")


def test_api_error_includes_status_and_redacted_body(app_config, session_factory, response_factory):
    denied = response_factory(text="denied token=secret123", status_code=403)
    session = session_factory([denied, response_factory(text="denied token=secret123", status_code=403)])
    with pytest.raises(RuntimeError, match=r"Failed to edit dispatch \(prepare\): HTTP 403: denied token=<redacted>"):
        make_requester(app_config, session).edit_dispatch(Dispatch("42", "T", "B"), "test_nation")


def test_api_error_truncates_long_bodies(app_config, session_factory, response_factory):
    session = session_factory([response_factory(text="x" * 1000, status_code=500)])
    with pytest.raises(RuntimeError) as excinfo:
        make_requester(app_config, session).edit_dispatch(Dispatch("42", "T", "B"), "test_nation")
    message = str(excinfo.value)
    assert "HTTP 500" in message
    assert len(message) <= len("Failed to edit dispatch (prepare): HTTP 500: ") + 300


def test_edit_dispatch_missing_token(app_config, session_factory, response_factory):
    session = session_factory([response_factory("<RESPONSE><ERROR>denied</ERROR></RESPONSE>")])
    with pytest.raises(RuntimeError, match="Token parsing error"):
        make_requester(app_config, session).edit_dispatch(Dispatch("42", "T", "B"), "test_nation")


# --- create_dispatch


def test_create_dispatch_extracts_new_id(app_config, session_factory, response_factory):
    session = session_factory(
        [
            response_factory("<RESPONSE><SUCCESS>tok123</SUCCESS></RESPONSE>"),
            response_factory("<RESPONSE><SUCCESS>created dispatch id=4242 with priority</SUCCESS></RESPONSE>"),
        ]
    )
    assert make_requester(app_config, session).create_dispatch(Dispatch(None, "T", "B"), "test_nation") == "4242"
    assert session.calls[0]["method"] == "POST"
    assert session.calls[1]["method"] == "POST"


def test_create_dispatch_execute_without_id(app_config, session_factory, response_factory):
    session = session_factory(
        [
            response_factory("<RESPONSE><SUCCESS>tok123</SUCCESS></RESPONSE>"),
            response_factory("<RESPONSE><SUCCESS>no id here</SUCCESS></RESPONSE>"),
        ]
    )
    with pytest.raises(RuntimeError, match="Failed to get ID"):
        make_requester(app_config, session).create_dispatch(Dispatch(None, "T", "B"), "test_nation")


def test_create_dispatch_missing_token(app_config, session_factory, response_factory):
    session = session_factory([response_factory("<RESPONSE/>")])
    with pytest.raises(RuntimeError, match="Token parsing error"):
        make_requester(app_config, session).create_dispatch(Dispatch(None, "T", "B"), "test_nation")


def test_create_dispatch_prepare_failure(app_config, session_factory, response_factory):
    session = session_factory([response_factory(text="bad", status_code=400)])
    with pytest.raises(RuntimeError, match="Failed to add"):
        make_requester(app_config, session).create_dispatch(Dispatch(None, "T", "B"), "test_nation")
