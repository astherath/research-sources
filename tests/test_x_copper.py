"""X search as the account signed in to Copper (`x-copper`), against a fake `copper` CLI."""

import json
import shlex
from pathlib import Path
from types import SimpleNamespace

import pytest

from fake_copper import FakeCopper
from rsrc import cli, copper
from rsrc.channels.x import auth, browser, search
from rsrc.http import Client

FIXTURES = Path(__file__).parent / "fixtures"


def recorded_tweets():
    doc = json.loads((FIXTURES / "x_graphql_latest.json").read_text(encoding="utf-8"))
    timeline = doc["data"]["search_by_raw_query"]["search_timeline"]["timeline"]
    tweets = [entry["content"]["itemContent"]["tweet_results"]["result"]
              for instruction in timeline["instructions"] for entry in instruction.get("entries", [])
              if "tweet_results" in entry["content"].get("itemContent", {})]
    return doc, tweets


def ctx(fake, environ=None):
    return SimpleNamespace(runner=fake, environ=environ or {}, sleep=lambda s: None)


def answering(payload):
    return FakeCopper(lambda tab, function, arg: payload)


@pytest.fixture
def run(capsys):
    def command(argv, fake, environ=None, transport=None):
        def offline(*request):
            pytest.fail(f"unexpected HTTP request {request[:2]}")
        context = cli.Context(environ=environ or {}, transport=transport or offline, runner=fake,
                              sleep=lambda s: None)
        code = cli.main(["x", *argv], context)
        return code, json.loads(capsys.readouterr().out)
    return command


def test_recorded_page_through_one_background_tab():
    doc, tweets = recorded_tweets()
    fake = answering({"tweets": tweets, "cursor": None})
    with browser.Searcher(Client(min_interval=1, max_requests=2), ctx(fake)) as session:
        rows, cursor = session.page("q", "Latest", None, 20)
    assert rows == [r | {"source": "x-copper"} for r in search.parse_page(doc)[0]]
    assert cursor is None and session.client.requests_made == 2
    [tab] = fake.tabs
    assert tab.url == "https://x.com/robots.txt" and tab.closed
    config = fake.input()
    assert config["path"] == f"/i/api/graphql/{config['id']}/SearchTimeline"
    assert config["variables"] == {"rawQuery": "q", "product": "Latest", "querySource": "typed_query", "count": 20}
    assert fake.commands() == ["open", "eval", "eval", "eval", "close"]


def test_the_page_program_is_one_function_expression_with_the_tweet_projection():
    for name in ("browser", "timeline"):
        program = browser.page_program(name)
        assert program.startswith("async (") and "/* PROJECT_TWEET */" not in program
        assert "function project(" in program and "taskSpace" not in program and ".cdp(" not in program


@pytest.mark.parametrize(("code", "dispatched"), [
    ("auth_failed", False), ("auth_failed", True), ("rate_limited", True),
    ("blocked", True), ("timeout", True), ("upstream_error", True)])
def test_page_errors_stop_the_search_and_close_the_tab(code, dispatched):
    fake = answering({"error": code, "dispatched": dispatched})
    with pytest.raises(browser.BrowserError) as exc:
        with browser.Searcher(Client(min_interval=1, max_requests=2), ctx(fake)) as session:
            session.page("q", "Latest", None, 20)
    assert exc.value.code == code and str(exc.value) == browser.MESSAGES[code]
    assert session.client.requests_made == 1 + dispatched
    assert fake.all_closed()


def test_a_challenge_asks_the_user_to_complete_it_in_copper_and_never_hands_off():
    fake = answering({"error": "blocked", "challenge": True, "dispatched": False})
    with pytest.raises(browser.BrowserError) as exc:
        with browser.Searcher(Client(min_interval=1, max_requests=2), ctx(fake)) as session:
            session.page("q", "Latest", None, 20)
    assert exc.value.code == "blocked"
    assert "Open x.com in Copper" in str(exc.value) and "complete" in str(exc.value)
    assert fake.all_closed() and set(fake.commands()) == {"open", "eval", "close"}


def test_one_request_cannot_open_the_tab():
    fake = FakeCopper()
    with browser.Searcher(Client(min_interval=1, max_requests=1), ctx(fake)) as session:
        with pytest.raises(auth.CookieError, match="--max-requests 2"):
            session.page("q", "Top", None, 20)
        assert session.client.requests_made == 0
    assert fake.argvs == []


def test_concurrent_browser_search_queues_then_times_out_before_opening_a_tab():
    fake = FakeCopper()
    with browser.Searcher(Client(min_interval=1, max_requests=2), ctx(fake)):
        with pytest.raises(browser.BrowserError, match="another X browser command held the X session"):
            with browser.Searcher(Client(min_interval=1, max_requests=2), ctx(fake)):
                pytest.fail("acquired a busy browser")
    assert fake.argvs == []


@pytest.mark.parametrize("fake, message", [(FakeCopper(missing=True), copper.MISSING),
                                           (FakeCopper(lambda *a: {}, missing=False), None)])
def test_copper_setup_failure_is_config_with_no_request(run, fake, message):
    if message is None:  # running, but the tab's page never arrives
        fake.not_arrived = 10_000
    code, out = run(["search", "q", "--backend", "x-copper"], fake)
    assert not out["ok"] and out["backend"] == "x-copper"
    if message:
        assert code == 2 and out["error"] == {"code": "config", "message": message}
        assert out["meta"]["attempts"] == []
    else:
        assert code == 1 and out["error"]["code"] == "timeout"
        assert fake.all_closed()


def test_rate_limit_has_no_fallback(run):
    fake = answering({"error": "rate_limited"})
    code, out = run(["search", "q", "--backend", "x-copper"], fake)
    assert code == 1 and out["error"]["code"] == "rate_limited"
    assert [a["backend"] for a in out["meta"]["attempts"]] == ["x-copper"]
    assert fake.all_closed()


def test_default_order_uses_copper_when_it_answers(run):
    _, tweets = recorded_tweets()
    fake = answering({"tweets": tweets[:3], "cursor": None})
    code, out = run(["search", "q", "--limit", "3"], fake, {"AUTH_TOKEN": "a1", "CT0": "b2"})
    assert code == 0 and out["backend"] == "x-copper" and len(out["items"]) == 3
    assert fake.commands()[0] == "health" and fake.all_closed()


def test_default_order_without_copper_uses_the_cookie_pair():
    fake = FakeCopper(health=False)
    order = auth.load_search_order({"AUTH_TOKEN": "a1", "CT0": "b2"},
                                   copper_ready=lambda: copper.Copper(ctx(fake)).reachable())
    assert order == ("x-graphql",) and fake.commands() == ["health"]
    assert auth.load_search_order({}, copper_ready=lambda: False) == ("fxtwitter",)


def test_an_explicit_order_never_asks_copper():
    def ask():
        pytest.fail("asked Copper")
    assert auth.load_search_order({"RSRC_X_SEARCH": "fxtwitter,x-graphql"}, copper_ready=ask) == ("fxtwitter", "x-graphql")
    assert auth.load_search_order({"RSRC_X_SEARCH": "x-copper"}, copper_ready=ask) == ("x-copper",)


@pytest.mark.parametrize("value", ["x-browser", "x-chrome", "fxtwitter,x-chrome"])
def test_retired_backends_in_the_search_order_are_config_errors(run, value):
    code, out = run(["search", "q"], FakeCopper(), {"RSRC_X_SEARCH": value})
    assert code == 2 and out["error"]["code"] == "config"
    assert "routes browser work through Copper" in out["error"]["message"]


@pytest.mark.parametrize("action", [["search", "q"], ["timeline", "jack"]])
@pytest.mark.parametrize("name", ["x-browser", "x-chrome"])
def test_retired_backend_flags_are_usage_errors(run, action, name):
    fake = FakeCopper()
    code, out = run([*action, "--backend", name], fake)
    assert code == 2 and out["error"]["code"] == "usage" and fake.argvs == []
    assert f"{name} was removed: this build routes browser work through Copper" in out["error"]["message"]


@pytest.mark.parametrize("argv", [["connect"], ["connect", "--cdp", "http://127.0.0.1:9333"]])
def test_connect_is_gone(run, argv):
    fake = FakeCopper()
    code, out = run(argv, fake)
    assert code == 2 and out["error"]["code"] == "usage" and fake.argvs == []
    assert "routes browser work through Copper" in out["error"]["message"]


def test_remedy_names_copper_and_preserves_query_and_flags(run):
    query = """a 'quoted' query; $(whoami)"""
    argv = ["search", "--top", "--since", "2026-11-01", "--per-window", "10", "--", query]
    code, out = run(argv, FakeCopper(health=False), transport=lambda *_: (503, b""))
    assert code == 1 and "open Copper, sign in to x.com there" in out["error"]["message"]
    command = out["error"]["message"].split("run: ")[-1]
    assert shlex.split(command) == ["rsrc", "x", "search", "--backend", "x-copper", "--since",
                                    "2026-11-01", "--per-window", "10", "--top", "--", query]


@pytest.mark.parametrize(("cap", "success", "reason"), [
    (2, False, "max-requests stopped"), (6, False, "every SearchTimeline"), (3, True, None)])
def test_rejected_query_ids_rotate_in_the_same_tab(tmp_path, cap, success, reason):
    ids = []

    def page(tab, function, arg):
        ids.append(arg["id"])
        return {"tweets": [], "cursor": None} if success and len(ids) == 2 else {"error": "query_id_rejected"}

    fake = FakeCopper(page)
    with browser.Searcher(Client(min_interval=1, max_requests=cap), ctx(fake, {"XDG_CACHE_HOME": str(tmp_path)})) as session:
        if reason:
            with pytest.raises(search.SearchError, match=reason):
                session.page("test", "Top", None, 1)
        else:
            assert session.page("test", "Top", None, 1) == ([], None)
            assert search._read_cache(session.cache_path) == ids[-1]
    assert ids == list(search.QUERY_IDS[:len(ids)])
    assert session.client.requests_made == 1 + len(ids)
    assert len(fake.tabs) == 1 and fake.all_closed()


def test_an_exception_between_pages_still_closes_the_tab():
    fake = answering({"tweets": [], "cursor": "next"})
    with pytest.raises(RuntimeError):
        with browser.Searcher(Client(min_interval=1, max_requests=3), ctx(fake)) as session:
            session.page("q", "Latest", None, 20)
            raise RuntimeError("between pages")
    assert fake.all_closed() and fake.commands()[-1] == "close"
