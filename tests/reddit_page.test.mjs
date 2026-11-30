import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../src/rsrc/channels/reddit_page.js", import.meta.url), "utf8");
const states = JSON.parse(readFileSync(new URL("./fixtures/reddit_read_states.json", import.meta.url)));
const fixture = JSON.parse(readFileSync(new URL("./fixtures/reddit_best_comments.json", import.meta.url)));
// Public attributes and text excerpts from the first four Best roots of r/ClaudeAI 1xzcsdg.
const pinnedThread = JSON.parse(readFileSync(new URL("./fixtures/reddit_pinned_comments.json", import.meta.url)));

// The page functions in a context of their own, as rsrc runs them in a Copper tab. Time is fake:
// each pause advances `clock.now` by its length and runs at once, and `onPause` sees every pause.
function load(globals, onPause = () => {}) {
  const clock = { now: 0, pauses: 0 };
  const context = {
    performance: { getEntriesByType: () => [] }, location: { href: "https://www.reddit.com/x", pathname: "/x" },
    window: { scrollTo() {} },
    ...globals,
    Date: { now: () => clock.now },
    setTimeout: (resolve, ms) => { clock.now += ms; clock.pauses++; onPause(context, clock); resolve(); },
  };
  const inner = runInNewContext(`${source}\n;({ loadPage, previewThread, threadReady, readThread })`, context);
  // Copper hands results back as JSON, so they arrive as plain values of this realm.
  const api = Object.fromEntries(Object.entries(inner).map(([name, fn]) => [name, (...args) => {
    const value = fn(...args);
    const clone = v => v === undefined ? v : JSON.parse(JSON.stringify(v));
    return value && typeof value.then === "function" ? Promise.resolve(value).then(clone) : clone(value);
  }]));
  return { api, clock, context };
}

test("a thread is ready on its post or on the rendered 404 document", () => {
  const document = {}, performance = {};
  const { api } = load({ document, performance });
  for (const [status, heading, visiblePost, expected] of [
    [200, "", false, false], // A real thread can still be loading.
    [200, states.missing.page_text, false, false],
    [404, "", false, false], // The status can precede the error document.
    [404, states.private.community_gate, false, false],
    [404, states.banned.community_gate, false, false],
    [403, "Log in to continue", false, false],
    [404, states.missing.page_text, false, true],
    [undefined, states.missing.page_text, false, true], // WebKit (Copper) reports no status
    [undefined, "", false, false],
    [200, "", true, true],
  ]) {
    document.querySelector = (selector) => selector === "h1" ? { innerText: heading } :
      visiblePost && selector === "shreddit-post" ? { getClientRects: () => [{}] } : null;
    performance.getEntriesByType = () => [{ responseStatus: status }];
    assert.equal(Boolean(api.threadReady()), expected, JSON.stringify([status, heading, visiblePost]));
  }
});

test("a visible post does not release a still-rendering focused comment", () => {
  const focused = JSON.parse(readFileSync(new URL("./fixtures/reddit_comment_read.json", import.meta.url))).focused;
  const [, comment, unrelated] = focused.comments;
  const id = comment.attrs.thingid;
  let rendered = unrelated;
  let bodyText;
  const target = {
    querySelectorAll(selector) {
      if (selector !== '[slot="comment"]') return [];
      return [{ closest: () => ({}), innerText: "A nested reply" },
              ...(bodyText === undefined ? [] : [
                { closest: () => target, innerText: bodyText },
                { closest: () => target, innerText: "Another owned body" },
              ])];
    },
  };
  const document = {
    querySelector: selector => {
      if (selector === "shreddit-post") return { getClientRects: () => [{}] };
      if (selector === `shreddit-comment[thingid="${rendered.attrs.thingid}"]`) return target;
      return null;
    },
  };
  const { api } = load({ document, performance: { getEntriesByType: () => [{ responseStatus: 200 }] } });
  const seen = [Boolean(api.threadReady(id))];
  rendered = comment;
  seen.push(Boolean(api.threadReady(id)));
  bodyText = "  ";
  seen.push(Boolean(api.threadReady(id)));
  bodyText = comment.text;
  seen.push(Boolean(api.threadReady(id)));
  assert.deepEqual(seen, [false, false, false, true]);
});

for (const tree of [true, false]) {
  test(`a focused read waits 15 s, then reports whether the comment section rendered (${tree})`, async () => {
    const document = {
      title: "", body: { innerText: "" },
      querySelector: selector => {
        if (selector === "shreddit-post") {
          return { getClientRects: () => [{}], getAttribute: () => null, hasAttribute: () => false,
                   querySelectorAll: () => [] };
        }
        return selector === "shreddit-comment-tree" && tree ? {} : null;
      },
      querySelectorAll: () => [],
    };
    const { api, clock } = load({ document, performance: { getEntriesByType: () => [{ responseStatus: 200 }] } });
    const out = await api.loadPage({ action: "read", comment: "t1_zzzzzzz", attrs: { post: ["id"], comment: [] } });
    assert.equal(out.comment_tree, tree);
    assert.ok(clock.now >= 15000 && clock.now < 15200);
  });
}

test("a focused read fails when the wait for the comment breaks for a reason other than time", async () => {
  const document = { querySelector() { throw new Error("Execution context was destroyed"); } };
  const { api } = load({ document, performance: { getEntriesByType: () => [{ responseStatus: 200 }] } });
  await assert.rejects(api.loadPage({ action: "read", comment: "t1_lq6bsnz" }), /Execution context was destroyed/);
});

test("a search scrolls for more results until the limit, then stops when none come", async () => {
  const unit = n => ({
    closest: () => null,
    querySelectorAll: () => [{ getAttribute: () => JSON.stringify({ post: { id: "t3_" + n } }) }],
    querySelector: () => null, getAttribute: () => null,
  });
  let shown = 2;
  const scrolls = [];
  const document = {
    title: "q - Reddit Search", body: { innerText: "", scrollHeight: 900 },
    querySelector: selector => selector.includes("search-results-page-tabs") ? {} : null,
    querySelectorAll: selector => selector === '[data-testid="sdui-post-unit"]'
      ? Array.from({ length: shown }, (_, i) => unit(i)) : [],
  };
  const window = { scrollTo: (x, y) => { scrolls.push(y); if (scrolls.length === 1) shown = 4; } };
  const { api } = load({ document, window });
  const out = await api.loadPage({ action: "search", limit: 10, max_scrolls: 4 });
  assert.equal(out.posts.length, 4);
  assert.equal(out.loads, 2);
  assert.deepEqual(scrolls, [900, 900]);
  assert.equal(out.search_page, true);
});

function threadDocument(count, rows) {
  const node = (attrs, text, badges = []) => {
    const el = {
      getClientRects: () => [{}],
      getAttribute: key => attrs[key] ?? null,
      hasAttribute: key => key in attrs,
      querySelectorAll(selector) {
        if (selector === "shreddit-comment-badges[stickied]") {
          return badges.filter(badge => "stickied" in badge).map(badge => ({
            closest: () => badge.nested ? {} : el,
          }));
        }
        return selector === '[slot="comment"]' && text ? [{ innerText: text, closest: () => el }] : [];
      },
    };
    return el;
  };
  const post = node({ id: rows[0]?.attrs.postid || fixture.post.attrs.id, "comment-count": String(count) });
  const comments = rows.map(row => node(row.attrs, row.text, row.badges));
  const sort = node({ "button-aria-label": fixture.comment_sort });
  return {
    title: "", body: { innerText: "" },
    querySelector: selector => selector === "shreddit-post" ? post : selector.startsWith("shreddit-sort-dropdown") ? sort : null,
    querySelectorAll: selector => selector === "shreddit-comment" ? comments : [],
  };
}

const PREVIEW = { block_markers: ["log in to continue"], rate_markers: [],
                  attrs: { preview: true, post: ["id", "comment-count"], comment: ["thingid", "postid", "depth"] } };

// One batch thread through previewThread: frame N is the document the Nth look at the page sees.
async function replayTree(count, frames, tick = 100) {
  const { api, clock } = load({
    document: threadDocument(count, frames[0]),
    location: { href: "https://www.reddit.com/comments/1y0zet7", pathname: "/comments/1y0zet7" },
    performance: { getEntriesByType: () => [{ responseStatus: 200 }] },
  }, (context, time) => {
    time.now = time.pauses * tick;
    context.document = threadDocument(count, frames[Math.min(time.pauses, frames.length - 1)]);
  });
  const result = await api.previewThread(PREVIEW);
  return { page: result.page, wall: result.wall, calls: clock.pauses + 1 };
}

test("the first readable root does not release a still-rendering thread", async () => {
  const { comments } = fixture;
  const result = await replayTree(91, [comments.slice(0, 1), comments.slice(0, 2), comments]);
  assert.equal(result.calls, 3);
  assert.deepEqual(result.page.comments.map(c => c.text), comments.map(c => c.text));
  assert.equal(result.page.shortfall, undefined);
  assert.equal(result.wall, false);
});

test("two of two finishes immediately; nested replies count only towards completeness", async () => {
  const roots = fixture.comments.slice(0, 2);
  const reply = { ...fixture.comments[2], attrs: { ...fixture.comments[2].attrs, depth: "1" } };
  for (const rows of [roots, [...roots, reply]]) {
    const { page, calls } = await replayTree(rows.length, [rows]);
    assert.equal(calls, 1);
    assert.equal(page.shortfall, "complete");
    assert.equal(page.comments.length, 2);
  }
});

test("an incomplete tree returns its readable snapshot at the deadline", async () => {
  const { page, calls } = await replayTree(91, [fixture.comments.slice(0, 2)], 15000);
  assert.equal(calls, 2);
  assert.equal(page.shortfall, "deadline");
  assert.equal(page.comments.length, 2);
});

test("tombstones and collapsed roots do not displace three later readable roots", async () => {
  const hidden = { attrs: { ...fixture.comments[0].attrs, thingid: "t1_hidden", collapsed: "true" }, text: "hidden" };
  const removed = { attrs: { ...hidden.attrs, thingid: "t1_gone", collapsed: "false" }, text: "[removed]" };
  const { page } = await replayTree(5, [[hidden, removed, ...fixture.comments]]);
  assert.deepEqual(page.comments.map(c => c.text), fixture.comments.map(c => c.text));
});

test("a rendered root with an unpopulated body is not evidence of a complete tree", async () => {
  const rows = fixture.comments.map((c, i) => i === 2 ? { ...c, text: "" } : c);
  const { page, calls } = await replayTree(3, [rows, fixture.comments]);
  assert.equal(calls, 2);
  assert.equal(page.comments.length, 3);
});

test("a pin cannot release the preview while the third unpinned root is loading", async () => {
  const rows = pinnedThread.comments;
  const { page, calls } = await replayTree(90, [rows.slice(0, 3), rows]);
  assert.equal(calls, 2);
  assert.deepEqual(page.comments.map(c => c.text), rows.slice(1).map(c => c.text));
  assert.equal(page.skipped_pinned, 1);
});

test("pins count toward completeness even when every root is pinned", async () => {
  for (const count of [1, 3]) {
    const { page, calls } = await replayTree(count, [pinnedThread.comments.slice(0, count)]);
    assert.equal(calls, 1);
    assert.equal(page.shortfall, "complete");
    assert.equal(page.comments.length, count - 1);
    assert.equal(page.skipped_pinned, 1);
  }
});

test("a human pin is omitted, an unpinned moderator and parent of a pin are eligible", async () => {
  const [mod, normal, op, last] = pinnedThread.comments;
  const rows = [{ ...op, badges: [{ stickied: "" }] }, { ...mod, badges: [{ "distinguished-as": "MODERATOR" }] },
                { ...normal, badges: [{ stickied: "", nested: true }] }, last];
  const { page } = await replayTree(4, [rows]);
  assert.deepEqual(page.comments.map(c => c.text), [mod.text, normal.text, last.text]);
  assert.equal(page.skipped_pinned, 1);
});

for (const [name, globals] of [
  ["a refusal status", { performance: { getEntriesByType: () => [{ responseStatus: 429 }] } }],
  ["a login wall in the text", { document: { title: "", body: { innerText: "Log in to continue" },
                                             querySelector: () => null, querySelectorAll: () => [] } }],
]) {
  test(`a thread behind ${name} is a wall that stops the batch`, async () => {
    const { api } = load({ document: threadDocument(0, []), ...globals });
    const result = await api.previewThread(PREVIEW);
    assert.equal(result.wall, true);
  });
}

test("a thread that never renders gives up after 30 s", async () => {
  const document = { title: "", body: { innerText: "" }, querySelector: () => null, querySelectorAll: () => [] };
  const { api, clock } = load({ document });
  await assert.rejects(api.previewThread(PREVIEW), /thread timed out/);
  assert.ok(clock.now >= 15000 && clock.now <= 30100);
});

test("thread read keeps the pinned record in place with its moderator attribute", async () => {
  const rows = pinnedThread.comments;
  const input = { action: "read", attrs: { post: ["id"], comment: ["thingid", "is-mod-distinguished"] } };
  const { api } = load({
    document: threadDocument(rows.length, rows), location: { pathname: "/comments/1xzcsdg" },
  });
  const result = await api.loadPage(input);
  assert.deepEqual(result.comments.map(c => c.text), rows.map(c => c.text));
  assert.equal(result.comments[0].pinned, true);
  assert.equal(result.comments[0].attrs["is-mod-distinguished"], "");
  assert.equal(result.comments[1].pinned, undefined);
});
