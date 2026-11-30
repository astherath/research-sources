"""X search and timeline as the X account signed in to Copper (`x-copper`).

Each command opens one background Copper tab on https://x.com/robots.txt, a light same-origin
page, and runs X's own GraphQL requests from it (`*_page.js`): the page supplies the ct0 CSRF
header and Copper sends the session cookie, which never leaves the browser. The tab is closed
when the command ends. One browser X command runs at a time.
"""
import json
import time
from pathlib import Path

from rsrc import copper
from rsrc.channels.x import search
from rsrc.channels.x.auth import COPPER_BACKEND, CookieError
from rsrc.channels.x.timeline import profile_record
from rsrc.http import CapReached, HttpError

HERE = Path(__file__).parent
ORIGIN_PAGE = "https://x.com/robots.txt"
PAGE_TIMEOUT = 25  # each page function's requests time out after 10 s
TIMELINE_TIMEOUT = 70
LOCK_WAIT = 120  # seconds a command waits its turn behind another browser X command
LOCK_POLL = 0.25
MESSAGES = {
    "auth_failed": "Copper has no usable X login. Open x.com in Copper and sign in.",
    "blocked": "X blocked the request in Copper. Stop here.",
    "challenge": "X asked for verification. Open x.com in Copper, complete the check there, then rerun.",
    "rate_limited": "X rate limited this account. Stop here.",
    "upstream_error": "X returned an unrecognized SearchTimeline response.",
    "timeout": "Copper timed out. The request may have reached X.",
}


class BrowserError(HttpError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def page_program(name):
    source = (HERE / f"{name}_page.js").read_text(encoding="utf-8")
    return source.replace("/* PROJECT_TWEET */", (HERE / "project_tweet.js").read_text(encoding="utf-8"))


def _lock(file):
    """An exclusive, non-blocking lock held until `file` closes. BlockingIOError (fcntl) or
    PermissionError (msvcrt) if another holder has it."""
    try:
        import fcntl
    except ImportError:  # Windows
        import msvcrt
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)


class Searcher(search.Searcher):
    backend = COPPER_BACKEND
    messages = MESSAGES
    page_size = search.PAGE_SIZE

    def __init__(self, client, ctx):
        super().__init__(client, None, search.query_id_cache(ctx.environ))
        self.ctx = ctx
        self.tab = None
        self.first = True
        self.lock = None

    def __enter__(self):
        lock_path = Path.home() / ".cache/rsrc/x-copper.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = lock_path.open("a")
        # Browser X commands run one at a time: a second one queues behind the first.
        sleep = getattr(self.ctx, "sleep", None) or time.sleep
        waited = 0.0
        while True:
            try:
                _lock(self.lock)
                break
            except (BlockingIOError, PermissionError):  # fcntl, msvcrt
                if waited >= LOCK_WAIT:
                    self.lock.close()
                    raise BrowserError("timeout", f"another X browser command held the X session for over "
                                                  f"{LOCK_WAIT} s; rerun when it finishes") from None
                sleep(LOCK_POLL)
                waited += LOCK_POLL
        return self

    def __exit__(self, typ, value, tb):
        try:
            if self.tab is not None:
                self.tab.__exit__(typ, value, tb)
        finally:
            self.lock.close()

    def _fetch(self, query, product, cursor, query_id, count):
        cost = 2 if self.first else 1
        if self.client.requests_made + cost > self.client.max_requests:
            if self.first:
                raise CookieError(f"{self.backend} needs --max-requests 2 or higher for navigation and search")
            raise CapReached()
        variables = dict(rawQuery=query, product=product, querySource="typed_query", count=count)
        if cursor:
            variables["cursor"] = cursor
        config = dict(path=f"/i/api/graphql/{query_id}/SearchTimeline", variables=variables,
                      features=search.FEATURES, application=search.BEARER, id=query_id)
        self.client.requests_made += cost
        try:
            data = self.evaluate("browser", config, PAGE_TIMEOUT)
        except CookieError:
            self.client.requests_made -= cost
            raise
        self.first = False
        if data.get("dispatched") is False:
            self.client.requests_made -= 1
        if data.get("challenge"):
            raise BrowserError("blocked", MESSAGES["challenge"])
        if code := data.get("error"):
            if code == "query_id_rejected":
                raise search.SearchError(f"SearchTimeline ID {query_id} rejected", query_id_rejected=True)
            raise BrowserError(code, self.messages.get(code, MESSAGES["upstream_error"]))
        records = [search.to_record(tweet) for tweet in data["tweets"]]
        for record in records:
            record["source"] = self.backend
        return records, data["cursor"]

    def evaluate(self, name, config, timeout):
        """Run `<name>_page.js` with `config` in this command's x.com tab, opening the tab first.
        Copper setup failures (no CLI, not running) raise CookieError: no request reached X."""
        try:
            if self.tab is None:
                self.tab = copper.open_tab(self.ctx, ORIGIN_PAGE)
            data = self.tab.run(page_program(name), config, timeout)
        except copper.CopperError as e:
            if e.code == "config":
                raise CookieError(str(e)) from None
            raise BrowserError(e.code, str(e)) from None
        if not isinstance(data, dict):
            raise BrowserError("upstream_error", "The X page script returned no result.")
        return data


def timeline(session, handle, limit):
    client = session.client
    if client.max_requests < 3:
        raise CookieError(f"{session.backend} needs --max-requests 3 or higher for navigation, lookup and timeline")
    with session:
        config = dict(handle=handle, limit=limit, maxRequests=client.max_requests, application=search.BEARER,
                      ops=json.loads((HERE / "timeline_ops.json").read_text(encoding="utf-8")))
        client.requests_made = client.max_requests
        try:
            data = session.evaluate("timeline", config, TIMELINE_TIMEOUT)
        except CookieError:
            client.requests_made = 0
            raise
        client.requests_made = data["requests"]
        if data.get("challenge"):
            raise BrowserError("blocked", MESSAGES["challenge"])
        if code := data.get("error"):
            raise BrowserError(code, "X returned an unrecognized account timeline" if code == "upstream_error"
                               else session.messages.get(code, MESSAGES["upstream_error"]))
        rows = []
        for entry in data["tweets"]:
            record = search.to_record(entry["tweet"])
            record["source"] = session.backend
            if entry.get("reposted_by"):
                record["reposted_by"] = entry["reposted_by"]
            rows.append(record)
        account = profile_record(data["account"])
        return account, rows, data.get("capped", False)
