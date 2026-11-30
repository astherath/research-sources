"""Copper, the only browser rsrc drives: background tabs of its own, run through the `copper` CLI.

Every page command names the tab rsrc opened (`--tab ID`), so the tab the user is looking at is
never read, navigated or closed. `copper open URL` opens a background tab; `copper --tab ID eval`
runs a function expression there; `copper call browser_close` closes that one tab. Copper's eval
is not relied on to await promises, so `Tab.run` starts the async page function, parks its result
on `window.__rsrc[id]` and polls for it.

`RSRC_COPPER_BIN` names another `copper` executable. Copper's own messages can list the user's
open tabs, so only the part before that list ever reaches an error message.
"""

import json
import re
import time

from rsrc import proc
from rsrc.http import HttpError

BIN_ENV = "RSRC_COPPER_BIN"
DEFAULT_BIN = "copper"
MISSING = "The copper CLI is missing. Install Copper, then run: copper setup cli"
NOT_RUNNING = "Copper is not running. Open Copper and retry."
CALL_TIMEOUT = 30
OPEN_TIMEOUT = 45  # `copper open` waits up to about 12 s for the page to arrive
HEALTH_TIMEOUT = 10
LOAD_TIMEOUT = 30
RENAVIGATE_AFTER = 15  # seconds without the page arriving before rsrc loads it again in its own tab
FIRST_POLL, MAX_POLL = 0.12, 0.6
OPENED = re.compile(r"\{tab ([0-9a-f]+)\}")
UNREACHABLE = re.compile(r"could not reach|not running|connection refused|is copper running|launch", re.I)
NOT_ARRIVED = ("has not arrived", "did not load")

_START = """() => {{ const s = window.__rsrc || (window.__rsrc = {{}});
  const id = "r" + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
  s[id] = null;
  Promise.resolve().then(() => ({source})(/*rsrc:arg*/{arg}/*rsrc:end*/)).then(
    (v) => {{ s[id] = JSON.stringify({{value: v === undefined ? null : v}}); }},
    (e) => {{ s[id] = JSON.stringify({{error: String((e && e.message) || e), name: String((e && e.name) || "")}}); }});
  return id; }}"""
_POLL = """() => {{ const s = window.__rsrc, id = {id};
  if (!s || !(id in s)) return "__gone";
  const v = s[id];
  if (v === null) return "__pending";
  delete s[id];
  return v; }}"""
_STATE = "() => JSON.stringify({href: location.href, state: document.readyState})"


class CopperError(HttpError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class TabGone(CopperError):
    """The tab rsrc opened no longer exists (closed by hand, or Copper restarted)."""

    def __init__(self, tab: str):
        super().__init__("upstream_error", f"The Copper tab rsrc opened ({tab}) is gone: it was closed or Copper "
                                           "restarted. Rerun the command.")


class NotArrived(CopperError):
    """The tab's page has not arrived yet; Copper refuses reads until it does."""


class PageError(CopperError):
    """The page function threw. `name` is the JavaScript error's name (TimeoutError, ...)."""

    def __init__(self, message: str, name: str = ""):
        super().__init__("upstream_error", f"The page script failed: {message[:200]}")
        self.page_message = message
        self.name = name


def binary(environ) -> str:
    return (environ.get(BIN_ENV) or "").strip() or DEFAULT_BIN


def clean(text: str) -> str:
    """Copper's message without the list of open tabs it appends (their titles are the user's)."""
    return text.split("###", 1)[0].strip().rstrip("—").strip()[:300]


class Copper:
    def __init__(self, ctx):
        self.runner = getattr(ctx, "runner", None) or proc.run
        self.environ = ctx.environ
        self.sleep = getattr(ctx, "sleep", None) or time.sleep

    def _run(self, args: list[str], timeout: float) -> proc.Result:
        try:
            return self.runner([binary(self.environ), "--json", *args], timeout)
        except proc.Missing:
            raise CopperError("config", MISSING) from None
        except proc.Timeout:
            raise CopperError("timeout", f"Copper did not answer within {timeout:g} s") from None

    def call(self, args: list[str], timeout: float = CALL_TIMEOUT) -> str:
        """The text of one CLI command's MCP result; raises CopperError."""
        result = self._run(args, timeout)
        try:
            doc = json.loads(result.stdout)
            text = "".join(part.get("text", "") for part in doc["content"] if isinstance(part, dict))
            failed = bool(doc.get("isError"))
        except (ValueError, KeyError, TypeError, AttributeError):
            message = (result.stderr or result.stdout or "").strip()
            if UNREACHABLE.search(message) or not message:
                raise CopperError("config", NOT_RUNNING) from None
            raise CopperError("upstream_error", f"Copper gave no readable answer (exit {result.code}): "
                                                f"{clean(message)[:200]}") from None
        if failed:
            if text.startswith("no tab "):
                raise TabGone(args[1] if args[:1] == ["--tab"] else "?")
            if any(marker in text for marker in NOT_ARRIVED):
                raise NotArrived("timeout", clean(text))
            raise CopperError("upstream_error", f"Copper: {clean(text)}")
        return text

    def health(self) -> None:
        """Raises CopperError("config") unless the CLI is installed and Copper answers."""
        result = self._run(["health"], HEALTH_TIMEOUT)
        try:
            doc = json.loads(result.stdout)
            running = doc["health"]["running"] is True
        except (ValueError, KeyError, TypeError):
            running = False
        if result.code or not running:
            raise CopperError("config", NOT_RUNNING)

    def reachable(self) -> bool:
        try:
            self.health()
        except CopperError:
            return False
        return True

    def open(self, url: str) -> "Tab":
        """A new background tab on `url`. Copper's answer names the tab first, before its list of tabs."""
        text = self.call(["open", url], OPEN_TIMEOUT)
        first = text.split("###", 1)[0]
        found = OPENED.search(first)
        if not found:
            raise CopperError("upstream_error", "Copper did not say which tab it opened.")
        return Tab(self, found[1], url)


class Tab:
    def __init__(self, copper: Copper, tab_id: str, url: str):
        self.copper = copper
        self.id = tab_id
        self.url = url
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, typ, value, tb):
        try:
            self.close()
        except CopperError as e:
            if typ is None:
                raise
            value.add_note(f"Closing the Copper tab also failed: {e}")

    def eval(self, source: str, timeout: float = CALL_TIMEOUT) -> str:
        return self.copper.call(["--tab", self.id, "eval", source], timeout)

    def _waits(self, timeout: float):
        """Pauses with backoff until `timeout` seconds have passed (counted both by the pauses and
        by the clock, so a fake sleep in tests still ends the wait)."""
        deadline, waited, pause = time.monotonic() + timeout, 0.0, FIRST_POLL
        while waited < timeout and time.monotonic() < deadline:
            yield waited
            self.copper.sleep(pause)
            waited += pause
            pause = min(pause * 1.5, MAX_POLL)

    def wait_loaded(self, timeout: float = LOAD_TIMEOUT) -> str:
        """Wait for the tab's document to finish loading; return its address."""
        renavigated = False
        for waited in self._waits(timeout):
            try:
                state = json.loads(self.eval(_STATE))
            except NotArrived:
                state = None
            except ValueError:
                raise CopperError("upstream_error", "Copper returned an unreadable page state.") from None
            if state and state.get("state") == "complete" and state.get("href") not in (None, "about:blank"):
                return state["href"]
            if state is None and not renavigated and waited >= RENAVIGATE_AFTER:
                renavigated = True
                self.copper.call(["--tab", self.id, "go", self.url], OPEN_TIMEOUT)
        raise CopperError("timeout", f"Copper did not finish loading {self.url} within {timeout:g} s.")

    def start(self, function: str, arg) -> str:
        """Start the async page `function(arg)`; return the key its result will be parked under."""
        key = self.eval(_START.format(source=function, arg=json.dumps(arg))).strip()
        if not re.fullmatch(r"r[0-9a-z]+", key):
            raise CopperError("upstream_error", "Copper did not start the page script.")
        return key

    def poll(self, key: str):
        """(True, value) once the page function finished, (False, None) while it runs.
        Raises PageError if it threw, CopperError if the page reloaded under it."""
        text = self.eval(_POLL.format(id=json.dumps(key)))
        if text == "__pending":
            return False, None
        if text == "__gone":
            raise CopperError("upstream_error", "The page reloaded while rsrc was reading it.")
        try:
            doc = json.loads(text)
        except ValueError:
            raise CopperError("upstream_error", "The page script returned unreadable output.") from None
        if not isinstance(doc, dict):
            raise CopperError("upstream_error", "The page script returned unreadable output.")
        if "error" in doc:
            raise PageError(str(doc["error"]), str(doc.get("name") or ""))
        return True, doc.get("value")

    def run(self, function: str, arg, timeout: float):
        """Run the async page `function(arg)` to completion and return its JSON value."""
        key = self.start(function, arg)
        for _ in self._waits(timeout):
            done, value = self.poll(key)
            if done:
                return value
        raise CopperError("timeout", f"The page script did not finish within {timeout:g} s.")

    def close(self) -> None:
        """Close this tab, and only this one. A tab that is already gone counts as closed."""
        if self.closed:
            return
        try:
            text = self.copper.call(["call", "browser_close", json.dumps({"tab": self.id})])
        except TabGone:
            self.closed = True
            return
        if not text.startswith("Closed") or "{tab " + self.id + "}" in text:
            raise CopperError("upstream_error", f"Copper did not confirm that tab {self.id} closed.")
        self.closed = True


def open_tab(ctx, url: str, load_timeout: float = LOAD_TIMEOUT) -> Tab:
    """Open `url` in a background tab and wait for it to load. The caller closes the tab (use `with`);
    a tab that fails to load is closed here."""
    tab = Copper(ctx).open(url)
    try:
        tab.wait_loaded(load_timeout)
    except BaseException as e:
        tab.__exit__(type(e), e, e.__traceback__)
        raise
    return tab
