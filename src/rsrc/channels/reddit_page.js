// Page functions rsrc.channels.reddit runs in a background Copper tab of its own, which rsrc
// opened on INPUT.url and waited for. `loadPage(INPUT)` reads a search or thread page;
// `previewThread(INPUT)` reads one thread of a `search --with-comments` batch, each in its own
// tab. Both copy fields out of the DOM and return JSON; all interpretation happens in Python.
// INPUT: {action: "search"|"read"|"batch", url, limit, max_scrolls, comment, attrs, ...}.

const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// Copper's eval does not wait on the page, so the waits happen here: `test()` every 100 ms until it
// returns something truthy (returned) or `timeout` ms pass (null). An exception in `test` propagates.
async function waitUntil(test, timeout) {
  const end = Date.now() + timeout;
  for (;;) {
    const value = test();
    if (value) return value;
    if (Date.now() >= end) return null;
    await pause(100);
  }
}

// WebKit reports no navigation status (undefined); Chromium does.
const navigationStatus = () => performance.getEntriesByType("navigation")[0]?.responseStatus;

function readSearch() {
  const parse = (node) => {
    try { return JSON.parse(node.getAttribute("data-faceplate-tracking-context")); } catch { return null; }
  };
  return [...document.querySelectorAll('[data-testid="sdui-post-unit"]')].map((unit) => {
    const scope = unit.closest("search-telemetry-tracker") || unit;
    const contexts = [scope, ...scope.querySelectorAll("[data-faceplate-tracking-context]")]
      .map(parse).filter(Boolean);
    const found = contexts.find((c) => c.post && c.post.id);
    // Only the post's own parts: the rest of the context carries viewer settings (safe_search).
    const context = found ? { post: found.post, profile: found.profile || null,
                              subreddit: found.subreddit || null } : null;
    const snippet = contexts.map((c) => c.search && c.search.snippet).find((s) => s) || null;
    const counters = scope.querySelector('[data-testid="search-counter-row"]');
    const counts = counters ? [...counters.querySelectorAll("faceplate-number")].map((n) =>
      [n.getAttribute("number"), (n.nextSibling && n.nextSibling.textContent || "").trim()]) : [];
    const title = scope.querySelector('a[data-testid="post-title"]');
    const time = scope.querySelector("faceplate-timeago");
    return { context, snippet, href: title ? title.getAttribute("href") : null,
             ts: time ? time.getAttribute("ts") : null, counts };
  });
}

function threadReady(comment) {
  // Runs in the page, so it carries its own helpers. A comment body has rendered once it shows
  // text or media (an image-only comment has no text).
  const hasBody = (body) => !!body && (!!body.innerText.trim() || !!body.querySelector?.("img[src], video[src], video source[src], iframe[src]"));
  const post = document.querySelector("shreddit-post");
  if (post && post.getClientRects().length) {
    if (!comment) return true;
    const node = document.querySelector('shreddit-comment[thingid="' + comment + '"]');
    const body = node && [...node.querySelectorAll('[slot="comment"]')]
      .find(slot => slot.closest("shreddit-comment") === node);
    return hasBody(body);
  }
  const status = performance.getEntriesByType("navigation")[0]?.responseStatus;
  return (status === undefined || status === 404 || (comment && status === 200)) &&
    document.querySelector("h1")?.innerText.trim().toLowerCase() === "page not found";
}

function previewReady(markers) {
  const status = performance.getEntriesByType("navigation")[0]?.responseStatus;
  if ([401, 403, 429].includes(status) || document.querySelector("guard-community-modal")) return true;
  const post = document.querySelector("shreddit-post");
  if (post) return true;
  if (/^\/login\/?$/.test(location.pathname) && document.querySelector('form[action$="/account/login"]')) return true;
  if (status === 404 && document.querySelector("h1")?.innerText.trim().toLowerCase() === "page not found") return true;
  const text = (document.title + "\n" + (document.body?.innerText || "").slice(0, 2000)).toLowerCase();
  return markers.some(marker => text.includes(marker));
}

function pageState() {
  return {
    url: location.href, title: document.title,
    page_text: (document.body?.innerText || "").slice(0, 2000),
    status: performance.getEntriesByType("navigation")[0]?.responseStatus,
    search_page: !!document.querySelector("search-results-page-tabs"),
  };
}

function readThread(attrs) {
  const hasBody = (body) => !!body && (!!body.innerText.trim() || !!body.querySelector?.("img[src], video[src], video source[src], iframe[src]"));
  const communityGate = document.querySelector('guard-community-modal [slot="title"]');
  if (communityGate) return { community_gate: communityGate.textContent.trim() };
  if (/^\/login\/?$/.test(location.pathname) && document.querySelector('form[action$="/account/login"]')) {
    return { login_wall: true };
  }
  const pick = (node, names) => Object.fromEntries(
    names.filter((n) => node.hasAttribute(n)).map((n) => [n, node.getAttribute(n)]));
  const own = (node, slot, owner) => [...node.querySelectorAll(`[slot="${slot}"]`)]
    .find((s) => s.closest(owner) === node);
  const post = document.querySelector("shreddit-post");
  const nodes = [...document.querySelectorAll("shreddit-comment")];
  const rendered = new Set();
  let pendingRoot = false;
  let skippedPinned = 0;
  const comments = [];
  for (const node of nodes) {
    if (attrs.preview) {
      const id = node.getAttribute("thingid");
      if (id && /^\d+$/.test(node.getAttribute("depth")) && node.getAttribute("postid") === post?.getAttribute("id")) {
        if (rendered.has(id)) continue;
        rendered.add(id);
      }
      if (node.getAttribute("depth") !== "0") continue;
    }
    // Replies are nested inside their parents. Only this comment's badge can pin it.
    const pinned = [...node.querySelectorAll("shreddit-comment-badges[stickied]")]
      .some(badge => badge.closest("shreddit-comment") === node);
    if (attrs.preview && pinned && rendered.has(node.getAttribute("thingid"))) {
      skippedPinned++;
      continue;
    }
    const body = own(node, "comment", "shreddit-comment");
    const text = body ? body.innerText.trim() : null;
    if (attrs.preview) {
      const hidden = node.hasAttribute("collapsed") && node.getAttribute("collapsed") !== "false";
      const tombstone = /^(?:\[(?:removed|deleted)\]|comment (?:removed by moderator|deleted by user))$/i;
      if (hidden || tombstone.test(text || "")) continue;
      if (!hasBody(body) || !node.getAttribute("thingid")) { pendingRoot = true; continue; }
    }
    // `html` keeps what innerText drops (link and image addresses, lists, code); Python renders it.
    const comment = { attrs: pick(node, attrs.comment), text, html: body ? body.innerHTML : null };
    if (pinned) comment.pinned = true;
    comments.push(comment);
  }
  if (!post) return { post: null, comments };
  const body = own(post, "text-body", "shreddit-post");
  // A gallery's slides, in order: the full-size file when the slide has one, else its preview
  // (null for a slide not rendered yet, so the count still shows), and the slide's caption, which
  // Reddit puts in the image's alt text as "r/<sub> - <caption>" (the post title when it has none).
  const prefix = (post.getAttribute("subreddit-prefixed-name") || "") + " - ";
  const gallery = [...post.querySelectorAll('gallery-carousel li[slot^="page-"]')]
    .filter((slide) => slide.closest("shreddit-post") === post)
    .map((slide) => {
      const image = slide.querySelector('img[src^="https://i.redd.it/"]') || slide.querySelector("img.media-lightbox-img");
      const alt = image?.getAttribute("alt") || "";
      const caption = alt.startsWith(prefix) ? alt.slice(prefix.length) : null;
      return { url: image?.getAttribute("src") || null,
               caption: caption && caption !== post.getAttribute("post-title") ? caption : null };
    });
  const record = { attrs: pick(post, attrs.post), text: body ? body.innerText.trim() : null,
                   html: body ? body.innerHTML : null, gallery };
  const removal = [...post.querySelectorAll('[slot="post-message-banner"]')].find((banner) =>
    banner.closest("shreddit-post") === post && /\bremoved\b/i.test(banner.innerText));
  if (removal) record.removal_notice = removal.innerText.trim();
  const result = { post: record, comments };
  if (attrs.preview) {
    result.skipped_pinned = skippedPinned;
    const count = record.attrs["comment-count"];
    // The published count includes nested replies. A missing body is not evidence
    // of removal, and an absent "load more" button is not proof of a complete tree.
    result.complete_tree = /^\d+$/.test(count) && rendered.size === Number(count) && !pendingRoot;
    result.comment_sort = document.querySelector('shreddit-sort-dropdown[sort-event="comment-sort"]')
      ?.getAttribute("button-aria-label");
  }
  return result;
}

const UNIT = '[data-testid="sdui-post-unit"]';
async function loadPage(INPUT) {
  let paginationStatus;
  const out = { loads: 1, url: null, title: null, page_text: null, search_page: false,
              posts: [], post: null, comments: [] };
  const guarded = INPUT.comment_search || INPUT.action === "comments" || INPUT.comment;
  if (guarded) out.status = navigationStatus();
  const denied = [401, 403, 429].includes(out.status);
  if (!denied && INPUT.action === "search") {
    await waitUntil(() => document.querySelector(`${UNIT}, search-results-page-tabs`), 15000);
    out.posts = readSearch();
    // Reddit renders about 7 results and loads more only as the page scrolls.
    for (let i = 0; i < INPUT.max_scrolls && out.posts.length < INPUT.limit; i++) {
      const before = out.posts.length;
      if (guarded && !before) break;
      window.scrollTo(0, document.body.scrollHeight);
      await waitUntil(() => document.querySelectorAll(UNIT).length > before, 8000);
      const next = readSearch();
      if (guarded && before && !next.length) {
        out.lost_results = true;
        out.loads += 1;
        break;
      }
      out.posts = next;
      if (guarded) {
        const status = performance.getEntriesByType("resource").find((r) =>
          r.name.startsWith(location.origin + "/svc/shreddit/search/") && [401, 403, 429].includes(r.responseStatus)
        )?.responseStatus;
        if (status) { paginationStatus = status; out.loads += 1; break; }
      }
      if (out.posts.length <= before) break;
      out.loads += 1;
    }
  } else if (!denied) {
    // A timeout here only says the linked comment is absent; any other failure propagates.
    await waitUntil(() => threadReady(INPUT.comment), 15000);
    Object.assign(out, readThread(INPUT.attrs));
    // The page of a comment that does not exist shows the post and no comment section.
    if (INPUT.comment) out.comment_tree = !!document.querySelector("shreddit-comment-tree");
  }
  Object.assign(out, pageState());
  // A failed pagination request may have a different status than the main document.
  if (paginationStatus) out.status = paginationStatus;
  return out;
}

// One thread of a batch, in its own tab: waits until the thread is readable, a wall shows, or the
// render deadline passes. `wall` tells rsrc to stop the other tabs of the batch.
async function previewThread(INPUT) {
  const markers = [...INPUT.block_markers, ...INPUT.rate_markers];
  const started = Date.now();
  let renderDeadline;
  for (;;) {
    let state = null;
    if (location.href !== "about:blank") {
      if (!previewReady(markers)) state = { waiting: true };
      else {
        state = pageState();
        if (![401, 403, 429].includes(state.status)) Object.assign(state, readThread(INPUT.attrs));
      }
    }
    if (state && !renderDeadline) renderDeadline = Date.now() + 15000;
    if (state?.post && !state.post.removal_notice) {
      if ((!state.comment_sort && state.comments.length) || (state.comments.length < 3 && !state.complete_tree)) {
        state.waiting = Date.now() < renderDeadline;
        if (!state.waiting) state.shortfall = "deadline";
      } else if (state.comments.length < 3) {
        state.shortfall = "complete";
      }
    }
    if (state && !state.waiting) {
      const text = (state.title + "\n" + state.page_text).toLowerCase();
      const wall = [401, 403, 429].includes(state.status) || state.login_wall || state.community_gate ||
        (!state.post && markers.some(marker => text.includes(marker)));
      return { page: state, wall: !!wall };
    }
    if (Date.now() >= (renderDeadline || started + 30000)) throw new Error("thread timed out");
    await pause(80);
  }
}
