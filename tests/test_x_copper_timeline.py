import http.client
import json
import urllib.request
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

import pytest

from fake_copper import FakeCopper
from rsrc import cli, copper
from rsrc.channels.x import browser
from rsrc.http import TIMEOUT_S, urllib_transport

FIXTURES = Path(__file__).parent / "fixtures"
HANDLE = "sama"


def recorded_page():
    return json.loads((FIXTURES / "x_user_tweets.json").read_text(encoding="utf-8"))


def expected_tweets():
    entries = recorded_page()["timeline"]["timeline"]["instructions"][0]["entries"]
    wrapper = entries[0]["content"]["itemContent"]["tweet_results"]["result"]
    original = wrapper["legacy"]["retweeted_status_result"]["result"]
    return [{"tweet": original, "reposted_by": HANDLE}, *[
        {"tweet": item["item"]["itemContent"]["tweet_results"]["result"]}
        for item in entries[1]["content"]["items"]
    ]]


def copper_run(capsys, argv, fake, environ, transport=None):
    def offline(*request):
        pytest.fail(f"unexpected HTTP request {request[:2]}")
    ctx = cli.Context(environ=environ, transport=transport or offline, runner=fake, sleep=lambda s: None)
    code = cli.main(["x", *argv], ctx)
    return code, json.loads(capsys.readouterr().out)


def test_copper_timeline_and_recorded_reposts(capsys):
    expected = expected_tweets()
    profile = {"rest_id": "123", "core": {"screen_name": HANDLE}}
    fake = FakeCopper(lambda tab, function, arg: {"account": profile, "tweets": expected, "requests": 3})
    code, doc = copper_run(capsys, ["timeline", HANDLE], fake, {"RSRC_X_SEARCH": "x-copper"})
    assert code == 0 and doc["backend"] == "x-copper"
    assert doc["meta"]["attempts"][0]["requests"] == 3
    config = fake.input()
    assert (config["handle"], config["limit"], config["maxRequests"]) == (HANDLE, 20, 5)
    assert set(config["ops"]) == {"UserByScreenName", "UserTweets"}
    assert fake.tabs[0].url == "https://x.com/robots.txt" and fake.all_closed()
    account, *posts = doc["items"]
    assert account["id"] == profile["rest_id"] and account["author"] == HANDLE and account["source"] == "x-copper"
    assert [p["id"] for p in posts] == [e["tweet"]["rest_id"] for e in expected]
    assert posts[0]["raw"]["reposted_by"] == HANDLE and posts[0]["author"] != HANDLE
    assert all(p["author"] == HANDLE for p in posts[1:])


def test_cookie_pair_timeline_and_recorded_reposts(run_x):
    expected = expected_tweets()
    profile = {"rest_id": "123", "core": {"screen_name": HANDLE}}
    replies = [profile, recorded_page()]
    def transport(method, url, headers, body):
        assert method == "GET" and "cookie" in headers
        return 200, json.dumps({"data": {"user": {"result": replies.pop(0)}}}).encode()
    code, doc, _ = run_x(["timeline", HANDLE], transport, {"AUTH_TOKEN": "test", "CT0": "test"})
    assert code == 0 and doc["backend"] == "x-graphql"
    assert doc["meta"]["attempts"][0]["requests"] == 2
    assert [p["id"] for p in doc["items"][1:]] == [e["tweet"]["rest_id"] for e in expected]


@pytest.mark.parametrize("fault", ["auth_failed", "rate_limited", "blocked"])
def test_copper_page_failure_stops_before_fallback(capsys, fault):
    fake = FakeCopper(lambda tab, function, arg: {"error": fault, "requests": 2})
    code, doc = copper_run(capsys, ["timeline", HANDLE], fake, {"RSRC_X_SEARCH": "x-copper"})
    assert code == 1 and doc["error"] == {"code": fault, "message": browser.MESSAGES[fault]}
    assert [(a["backend"], a["requests"]) for a in doc["meta"]["attempts"]] == [("x-copper", 2)]
    assert fake.all_closed()


def test_copper_challenge_is_blocked_with_the_copper_remedy(capsys):
    fake = FakeCopper(lambda tab, function, arg: {"error": "blocked", "challenge": True, "requests": 1})
    code, doc = copper_run(capsys, ["timeline", HANDLE], fake, {"RSRC_X_SEARCH": "x-copper"})
    assert code == 1 and doc["error"] == {"code": "blocked", "message": browser.MESSAGES["challenge"]}
    assert fake.all_closed()


def test_copper_down_uses_the_public_timeline(capsys):
    fixture = (FIXTURES / "x_fx_timeline.json").read_bytes()
    code, doc = copper_run(capsys, ["timeline", "mitchellh", "--limit", "2"], FakeCopper(missing=True),
                           {"RSRC_X_SEARCH": "x-copper"}, transport=lambda *_: (200, fixture))
    assert code == 0 and doc["backend"] == "fxtwitter"
    assert [(a["backend"], a["requests"]) for a in doc["meta"]["attempts"]] == [("x-copper", 0), ("fxtwitter", 1)]
    assert doc["meta"]["notes"][0] == copper.MISSING


def test_too_small_copper_cap_never_opens_a_tab(capsys):
    fake = FakeCopper()
    code, doc = copper_run(capsys, ["timeline", HANDLE, "--max-requests", "2", "--backend", "x-copper"], fake, {})
    assert code != 0 and doc["meta"]["attempts"][0]["requests"] == 0 and fake.argvs == []


def test_direct_timeline_keeps_verified_posts_when_capped(run_x):
    page = recorded_page()
    entries = page["timeline"]["timeline"]["instructions"][0]["entries"]
    entries.append({"content": {"cursorType": "Bottom", "value": "next"}})
    replies = [{"rest_id": "123", "core": {"screen_name": HANDLE}}, page]
    def transport(*args):
        return 200, json.dumps({"data": {"user": {"result": replies.pop(0)}}}).encode()
    code, doc, _ = run_x(["timeline", HANDLE, "--max-requests", "2"], transport,
                         {"AUTH_TOKEN": "test", "CT0": "test"})
    assert code == 0 and len(doc["items"]) == 1 + len(expected_tweets())
    assert doc["meta"]["truncated"] == "request_cap"
    assert doc["meta"]["attempts"][0]["requests"] == 2


@pytest.mark.parametrize("status,error", [(200, None), (401, "auth_failed"), (403, "auth_failed"),
                                          (429, "rate_limited"), (302, "blocked")])
def test_direct_timeline_uses_one_connection_and_stops_on_refusal(run_x, monkeypatch, status, error):
    profile = {"rest_id": "123", "core": {"screen_name": HANDLE}}
    responses = []
    for code, result in [(200, profile), (status, recorded_page())]:
        response = BytesIO(json.dumps({"data": {"user": {"result": result}}}).encode())
        response.status = code
        response.headers = {"Location": "https://example.org/"} if code == 302 else {}
        responses.append(response)
    connect = Mock()
    connect.return_value.getresponse.side_effect = responses
    monkeypatch.setattr(http.client, "HTTPSConnection", connect)
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})
    config = {"AUTH_TOKEN": "test", "CT0": "test", "RSRC_X_SEARCH": "x-graphql,fxtwitter"}
    code, doc, _ = run_x(["timeline", HANDLE], urllib_transport, config)
    connect.assert_called_once_with("x.com", timeout=TIMEOUT_S)
    connect.return_value.close.assert_called_once_with()
    assert connect.return_value.request.call_count == doc["meta"]["attempts"][0]["requests"] == 2
    assert len(doc["meta"]["attempts"]) == 1
    if error:
        assert code == 1 and not doc["ok"] and doc["error"]["code"] == error
    else:
        assert code == 0 and [p["id"] for p in doc["items"][1:]] == [
            e["tweet"]["rest_id"] for e in expected_tweets()]


@pytest.mark.parametrize("status,body,error", [
    (200, b" <html>challenge</html>", "blocked"),
    (503, b"<html>challenge</html>", "blocked"),
    (200, b'{"errors":[{"code":326}]}', "blocked"),
    (200, b'{"errors":[{"code":88}]}', "rate_limited"),
    (200, b'{"errors":[{"code":89}]}', "auth_failed"),
])
def test_timeline_warning_stops_before_fallback(run_x, status, body, error):
    profile = {"rest_id": "123", "core": {"screen_name": HANDLE}}
    responses = iter([(200, json.dumps({"data": {"user": {"result": profile}}}).encode()),
                      (status, body)])
    config = {"AUTH_TOKEN": "test", "CT0": "test", "RSRC_X_SEARCH": "x-graphql,fxtwitter"}
    code, doc, _ = run_x(["timeline", HANDLE], lambda *_: next(responses), config)
    assert code == 1 and doc["error"]["code"] == error
    assert [(a["backend"], a["requests"]) for a in doc["meta"]["attempts"]] == [("x-graphql", 2)]
