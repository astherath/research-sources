import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../src/rsrc/channels/instagram_page.js", import.meta.url), "utf8");
const states = JSON.parse(readFileSync(new URL("./fixtures/instagram_fastdl.json", import.meta.url)));
const url = "https://www.instagram.com/reel/Recorded/";

// FastDL's page as `lookup` sees it in rsrc's own Copper tab. Time is fake: each pause advances
// the clock by its length at once.
async function run(state, { landingChallenge, landingError, interstitial, apiStatus, hiddenPlaceholder,
  noForm, noButton, events: expected = ["fill", "submit"] } = {}) {
  const events = [];
  let submitted = false;
  let loading = hiddenPlaceholder;
  let now = 0;
  const visible = { getClientRects: () => [{}], visibility: "visible" };
  class Input {
    constructor() { Object.assign(this, visible); this.value = ""; }
    dispatchEvent(event) {
      assert.equal(event.bubbles, true);
      if (event.type === "input") {
        assert.equal(this.value, url);
        events.push("fill");
      }
    }
  }
  Object.defineProperty(Input.prototype, "value", {
    get() { return this._value; }, set(value) { this._value = value; }, configurable: true,
  });
  const input = new Input();
  const button = { ...visible, innerText: " Download ", click() { submitted = true; events.push("submit"); } };
  input.form = { querySelectorAll: selector => selector === "button" && !noButton ? [{ ...visible, innerText: "Paste" }, button] : [] };
  const document = {
    get title() { return submitted && interstitial ? "Just a moment..." : "FastDL"; },
    querySelector(selector) {
      assert.equal(selector, 'input[placeholder="Insert instagram link here"]');
      return noForm ? null : input;
    },
    querySelectorAll(selector) {
      if (selector.startsWith("a[")) {
        if (submitted && loading) loading = false;  // the first look after submitting sees a placeholder
        return submitted && !loading ? state.links.map(href => ({ ...visible, href })) : [];
      }
      if (selector === ".error-message__text") {
        const message = submitted ? state.message : landingError;
        return message ? [{ ...visible, innerText: message }] : [];
      }
      if (selector.includes(".turnstile-component")) {
        if (landingChallenge || (submitted && state.blocked)) return [visible];
        if (loading) return [{ ...visible, visibility: "hidden" }];
      }
      return [];
    },
  };
  const context = {
    document, Event: class { constructor(type, options) { this.type = type; this.bubbles = options.bubbles; } },
    getComputedStyle: node => ({ visibility: node.visibility }),
    performance: { getEntriesByType(type) {
      if (type === "navigation") return [{ responseStatus: state.status }];
      if (submitted && apiStatus) return [{ name: "https://api-wh.fastdl.app/test", responseStatus: apiStatus }];
      return [];
    } },
    Date: { now: () => now },
    setTimeout: (resolve, ms) => { now += ms; resolve(); },
  };
  const lookup = runInNewContext(`${source}\n;lookup`, context);
  const output = await Promise.resolve(lookup({ url, block_markers: ["just a moment..."] }))
    .then(value => JSON.parse(JSON.stringify(value)));
  assert.deepEqual(events, expected);
  return { output, now };
}

test("fills the form, submits it with its Download button and returns the photo links", async () => {
  const { output } = await run(states.photo, { hiddenPlaceholder: true });
  assert.deepEqual(output, states.photo);
});

test("returns an explicit page error or a timed-out lookup", async () => {
  assert.equal((await run(states.private)).output.message, states.private.message);
  const { output, now } = await run(states.empty);
  assert.equal(output.timed_out, true);
  assert.ok(now >= 20000 && now < 20200);
});

test("does not submit after a navigation refusal or a visible error on arrival", async () => {
  const events = [];
  for (const status of [401, 403, 429]) {
    assert.equal((await run({ ...states.empty, status }, { events })).output.status, status);
  }
  assert.equal((await run(states.empty, { landingChallenge: true, events })).output.blocked, true);
  const landingError = "Too many requests";
  assert.equal((await run(states.empty, { landingError, events })).output.message, landingError);
});

test("preserves an API refusal or an interstitial after submission", async () => {
  const refusal = (await run(states.empty, { apiStatus: 403 })).output;
  assert.equal(refusal.status, 403);
  assert.equal(refusal.timed_out, undefined);
  const challenge = (await run(states.empty, { interstitial: true })).output;
  assert.equal(challenge.blocked, true);
  assert.equal(challenge.timed_out, undefined);
});

test("a form that never shows is a timed-out lookup", async () => {
  const { output, now } = await run(states.empty, { noForm: true, events: [] });
  assert.deepEqual(output, { links: [], timed_out: true });
  assert.ok(now >= 10000 && now < 10200);
});

test("a form without its Download button fails instead of reading as empty", async () => {
  await assert.rejects(run(states.empty, { noButton: true, events: ["fill"] }), /no Download button/);
});
