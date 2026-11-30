"""A stand-in for the `copper` CLI, built on answers recorded from `copper --json` (fixtures/copper/).

It keeps the tabs a test's commands open, answers `open`, `--tab ID eval`, `--tab ID go`,
`call browser_close` and `health` the way Copper does, and records every argv. A page function
started with `Tab.start` is answered by `page(tab, function, arg)`; its result is returned to the
`Tab.poll` that follows `pending` polls later. Any other eval is answered by `evaluate(tab, source)`.
"""

import json
import re
from pathlib import Path

from rsrc import copper, proc

FIXTURES = Path(__file__).parent / "fixtures" / "copper"
USER_TABS = ("c829d6df", "0f9a9413", "6fc2543f")  # in every recorded tab list; never ours


def recorded(name: str, **values) -> str:
    text = (FIXTURES / name).read_text(encoding="utf-8")
    for key, value in values.items():
        text = text.replace("{" + key + "}", value)
    return text


def answer(name: str, code: int = 0, **values) -> proc.Result:
    return proc.Result(code, recorded(name, **values), "")


def text_answer(text: str, error: bool = False) -> proc.Result:
    return proc.Result(1 if error else 0, json.dumps({"content": [{"type": "text", "text": text}], "isError": error}), "")


class Later:
    """A page function's result that arrives after `polls` more polls (None: never)."""

    def __init__(self, value, polls):
        self.value = value
        self.polls = polls


class FakeTab:
    def __init__(self, tab_id: str, url: str):
        self.id = tab_id
        self.url = url
        self.closed = False
        self.started: list[tuple[str, object]] = []  # (function source, arg) per started page function


class FakeCopper:
    def __init__(self, page=None, *, evaluate=None, health=True, pending=0, not_arrived=0, missing=False):
        self.page = page
        self.evaluate = evaluate
        self.health = health
        self.pending = pending
        self.not_arrived = not_arrived
        self.missing = missing
        self.argvs: list[list[str]] = []
        self.tabs: list[FakeTab] = []
        self.results: dict[str, list] = {}  # key -> [polls left, JSON text]

    # --- what tests read ---

    @property
    def opened(self) -> list[FakeTab]:
        return self.tabs

    def inputs(self) -> list:
        """The arg of every page function started, in order."""
        return [arg for tab in self.tabs for _, arg in tab.started]

    def input(self, n: int = 0):
        return self.inputs()[n]

    def all_closed(self) -> bool:
        return all(tab.closed for tab in self.tabs)

    def commands(self) -> list[str]:
        """Each call's command word: open, eval, go, close or health."""
        words = []
        for argv in self.argvs:
            rest = argv[2:]
            if rest[:1] == ["--tab"]:
                rest = rest[2:]
            words.append("close" if rest[:2] == ["call", "browser_close"] else rest[0])
        return words

    # --- the CLI ---

    def __call__(self, argv, timeout, **kwargs):
        assert argv[0] == copper.DEFAULT_BIN and argv[1] == "--json", argv
        assert "--focus" not in argv and "use" not in argv[2:3] and "show" not in argv[2:3]
        self.argvs.append(list(argv))
        if self.missing:
            raise proc.Missing("copper not found")
        rest = argv[2:]
        if rest == ["health"]:
            if self.health is True:
                return answer("health.json")
            if isinstance(self.health, Exception):
                raise self.health
            return proc.Result(1, "", "error: could not reach Copper at 127.0.0.1:4123 (is Copper running?)")
        if rest[0] == "open":
            tab = FakeTab(f"a{len(self.tabs) + 1:07x}", rest[1])
            self.tabs.append(tab)
            return answer("open.json", ID=tab.id, URL=tab.url)
        if rest[:2] == ["call", "browser_close"]:
            tab_id = json.loads(rest[2])["tab"]
            tab = self._tab(tab_id)
            if tab is None:
                return answer("no_tab.json", 1, ID=tab_id)
            tab.closed = True
            return answer("closed.json")
        assert rest[0] == "--tab", f"every page command names its tab: {argv}"
        tab = self._tab(rest[1])
        assert tab is not None or rest[1] not in USER_TABS, "touched a tab rsrc did not open"
        if tab is None:
            return answer("no_tab.json", 1, ID=rest[1])
        command, source = rest[2], rest[3] if len(rest) > 3 else None
        if command == "go":
            return text_answer(f"### Page\n- URL: {source}\n- Tab: {tab.id} (background — not on the user's screen)")
        assert command == "eval", argv
        return self._eval(tab, source)

    def _tab(self, tab_id):
        return next((t for t in self.tabs if t.id == tab_id and not t.closed), None)

    def _eval(self, tab, source):
        if source == copper._STATE:
            if self.not_arrived:
                self.not_arrived -= 1
                return answer("not_arrived.json", 1, URL=tab.url)
            return text_answer(json.dumps({"href": tab.url, "state": "complete"}))
        if "/*rsrc:arg*/" in source:
            head, _, rest = source.partition(")(/*rsrc:arg*/")
            arg = json.loads(rest.rpartition("/*rsrc:end*/")[0])
            function = head.split("Promise.resolve().then(() => (", 1)[1]
            tab.started.append((function, arg))
            key = f"r{len(self.results) + 1}"
            polls = self.pending
            try:
                value = self.page(tab, function, arg)
                if isinstance(value, Later):
                    value, polls = value.value, value.polls
                value = {"value": value}
            except Exception as e:  # the page function threw: Copper parks the error
                value = {"error": str(e), "name": type(e).__name__}
            self.results[key] = [polls, json.dumps(value)]
            return text_answer(key)
        if 'return "__gone"' in source:
            key = re.search(r'id = "(r\d+)"', source)[1]
            if key not in self.results:
                return text_answer("__gone")
            left, text = self.results[key]
            if left is None or left:
                if left:
                    self.results[key][0] -= 1
                return text_answer("__pending")
            del self.results[key]
            return text_answer(text)
        assert self.evaluate is not None, f"unexpected eval: {source[:200]}"
        result = self.evaluate(tab, source)
        return result if isinstance(result, proc.Result) else text_answer(result)
