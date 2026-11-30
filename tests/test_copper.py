"""The Copper transport against recorded `copper --json` answers (fixtures/copper/)."""

import json
from types import SimpleNamespace

import pytest

from fake_copper import USER_TABS, FakeCopper, answer, text_answer
from rsrc import copper, proc


def ctx(runner, environ=None):
    return SimpleNamespace(runner=runner, environ=environ or {}, sleep=lambda s: None)


def test_open_names_the_new_tab_not_one_of_the_users():
    fake = FakeCopper()
    tab = copper.Copper(ctx(fake)).open("https://x.com/robots.txt")
    assert tab.id == fake.tabs[0].id and tab.id not in USER_TABS
    assert fake.argvs == [[copper.DEFAULT_BIN, "--json", "open", "https://x.com/robots.txt"]]


def test_the_binary_can_be_overridden():
    seen = []

    def runner(argv, timeout):
        seen.append(argv)
        return answer("health.json")

    copper.Copper(ctx(runner, {copper.BIN_ENV: "/opt/copper/bin/copper"})).health()
    assert seen == [["/opt/copper/bin/copper", "--json", "health"]]


@pytest.mark.parametrize("fake, message", [
    (FakeCopper(missing=True), copper.MISSING),
    (FakeCopper(health=False), copper.NOT_RUNNING),
    (FakeCopper(health=proc.Timeout("slow")), "did not answer"),
])
def test_health_failures_are_setup_errors(fake, message):
    driver = copper.Copper(ctx(fake))
    with pytest.raises(copper.CopperError, match=message) as exc:
        driver.health()
    assert exc.value.code == ("timeout" if "answer" in message else "config")
    assert driver.reachable() is False


def test_a_cli_that_prints_no_json_means_copper_is_not_running():
    runner = lambda argv, timeout: proc.Result(1, "", "error: could not reach Copper (connection refused)")
    with pytest.raises(copper.CopperError, match="not running") as exc:
        copper.Copper(ctx(runner)).call(["open", "https://x.com/robots.txt"])
    assert exc.value.code == "config"


def test_wait_loaded_rides_out_a_page_that_has_not_arrived():
    fake = FakeCopper(not_arrived=3)
    tab = copper.Copper(ctx(fake)).open("https://x.com/robots.txt")
    assert tab.wait_loaded() == "https://x.com/robots.txt"
    assert fake.commands() == ["open", "eval", "eval", "eval", "eval"]


def test_wait_loaded_loads_the_page_again_once_then_gives_up():
    fake = FakeCopper(not_arrived=10_000)
    tab = copper.Copper(ctx(fake)).open("https://x.com/robots.txt")
    with pytest.raises(copper.CopperError, match="did not finish loading") as exc:
        tab.wait_loaded(timeout=40)
    assert exc.value.code == "timeout"
    assert fake.commands().count("go") == 1
    go = next(argv for argv in fake.argvs if "go" in argv)
    assert go[2:] == ["--tab", tab.id, "go", "https://x.com/robots.txt"]


def test_run_polls_until_the_page_function_finishes():
    fake = FakeCopper(lambda tab, function, arg: {"echo": arg, "fn": function}, pending=4)
    with copper.open_tab(ctx(fake), "https://x.com/robots.txt") as tab:
        value = tab.run("async (a) => a", {"q": "it's \"quoted\" </script>"}, timeout=10)
    assert value == {"echo": {"q": "it's \"quoted\" </script>"}, "fn": "async (a) => a"}
    assert fake.commands() == ["open", "eval", "eval", *["eval"] * 5, "close"]
    assert fake.all_closed()


def test_every_page_command_names_the_tab_rsrc_opened():
    fake = FakeCopper(lambda *a: 1)
    with copper.open_tab(ctx(fake), "https://www.reddit.com/") as tab:
        tab.run("async () => 1", None, timeout=5)
    for argv in fake.argvs[1:-1]:
        assert argv[2:4] == ["--tab", tab.id]
    assert json.loads(fake.argvs[-1][-1]) == {"tab": tab.id}


def test_a_page_function_that_throws_is_a_page_error():
    def page(tab, function, arg):
        raise TimeoutError("signal timed out")

    with pytest.raises(copper.PageError) as exc:
        with copper.open_tab(ctx(FakeCopper(page)), "https://x.com/robots.txt") as tab:
            tab.run("async () => 1", None, timeout=5)
    assert exc.value.name == "TimeoutError" and exc.value.page_message == "signal timed out"


def test_a_page_function_that_never_finishes_times_out_and_the_tab_closes():
    fake = FakeCopper(lambda *a: 1, pending=10_000)
    with pytest.raises(copper.CopperError, match="did not finish within 3 s") as exc:
        with copper.open_tab(ctx(fake), "https://x.com/robots.txt") as tab:
            tab.run("async () => 1", None, timeout=3)
    assert exc.value.code == "timeout" and fake.all_closed()


def test_a_reload_under_the_page_function_fails_clearly():
    fake = FakeCopper(lambda *a: 1)
    tab = copper.Copper(ctx(fake)).open("https://x.com/robots.txt")
    key = tab.start("async () => 1", None)
    fake.results.clear()
    with pytest.raises(copper.CopperError, match="reloaded"):
        tab.poll(key)


def test_a_vanished_tab_fails_without_touching_another_and_hides_the_users_tabs():
    fake = FakeCopper(lambda *a: 1)
    tab = copper.Copper(ctx(fake)).open("https://x.com/robots.txt")
    fake.tabs[0].closed = True  # closed by hand, or Copper restarted
    with pytest.raises(copper.TabGone) as exc:
        tab.run("async () => 1", None, timeout=5)
    assert tab.id in str(exc.value) and "Inbox" not in str(exc.value)
    assert all(argv[2:4] == ["--tab", tab.id] for argv in fake.argvs[1:])
    tab.close()  # already gone: nothing left to close
    assert fake.commands()[-1] == "close"


def test_copper_errors_never_carry_the_users_tab_list():
    def runner(argv, timeout):
        return text_answer("Search.Tools.Page.Failure — ### Open tabs\n- 0: [Bank statement] (https://bank.example) {tab 1}",
                           error=True)
    with pytest.raises(copper.CopperError) as exc:
        copper.Copper(ctx(runner)).call(["--tab", "a1", "eval", "() => 1"])
    assert str(exc.value) == "Copper: Search.Tools.Page.Failure"


def test_close_must_be_confirmed():
    def runner(argv, timeout):
        if argv[2] == "open":
            return answer("open.json", ID="abc123", URL="https://x.com/robots.txt")
        return text_answer("Refused: that is the user's tab")
    tab = copper.Copper(ctx(runner)).open("https://x.com/robots.txt")
    with pytest.raises(copper.CopperError, match="did not confirm"):
        tab.close()


def test_open_tab_closes_a_tab_that_never_loads():
    fake = FakeCopper(not_arrived=10_000)
    with pytest.raises(copper.CopperError, match="did not finish loading"):
        copper.open_tab(ctx(fake), "https://www.reddit.com/", load_timeout=2)
    assert fake.all_closed() and fake.commands()[-1] == "close"
