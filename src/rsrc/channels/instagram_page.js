// Page functions rsrc.channels.instagram runs in a background Copper tab of its own, which rsrc
// opened on https://fastdl.app/en and waited for. `lookup(INPUT)` submits INPUT.url to FastDL
// through the page's own form and returns the media links it shows, or the reason it shows none.

function readState({ markers, wait }) {
  const visible = selector => [...document.querySelectorAll(selector)].filter(node =>
    node.getClientRects().length && getComputedStyle(node).visibility === "visible");
  const links = visible('a[href^="https://media.fastdl.app/get?"]').map(node => node.href);
  const message = visible(".error-message__text").map(node => node.innerText).join(" ").slice(0, 500);
  const blocked = visible(".captcha-component, .turnstile-component").length > 0 ||
    markers.some(marker => document.title.toLowerCase().includes(marker));
  const refusals = [401, 403, 429];
  const apiRefusal = performance.getEntriesByType("resource")
    .find(entry => entry.name.startsWith("https://api-wh.fastdl.app/") && refusals.includes(entry.responseStatus));
  const status = apiRefusal?.responseStatus || performance.getEntriesByType("navigation")[0]?.responseStatus;
  if (wait && !links.length && !message && !blocked && !refusals.includes(status)) return null;
  return { links, message, blocked, status };
}

const pause = ms => new Promise(resolve => setTimeout(resolve, ms));

// `test()` every 100 ms until it returns something truthy, or null after `timeout` ms.
async function waitUntil(test, timeout) {
  const end = Date.now() + timeout;
  for (;;) {
    const value = test();
    if (value) return value;
    if (Date.now() >= end) return null;
    await pause(100);
  }
}

const shown = node => node && node.getClientRects().length && getComputedStyle(node).visibility === "visible";

async function lookup(INPUT) {
  const args = { markers: INPUT.block_markers };
  let state = readState(args);
  if (state.message || state.blocked || [401, 403, 429].includes(state.status)) return state;
  const input = await waitUntil(() => {
    const node = document.querySelector('input[placeholder="Insert instagram link here"]');
    return shown(node) ? node : null;
  }, 10000);
  if (!input) return { links: [], timed_out: true };
  // The form listens for input events: set the value as typing would, then submit with its button.
  Object.getOwnPropertyDescriptor(Object.getPrototypeOf(input), "value").set.call(input, INPUT.url);
  input.dispatchEvent(new Event("input", { bubbles: true }));
  input.dispatchEvent(new Event("change", { bubbles: true }));
  const button = [...(input.form || document).querySelectorAll("button")]
    .find(node => shown(node) && node.innerText.trim().toLowerCase() === "download");
  if (!button) throw new Error("FastDL shows no Download button");
  button.click();
  const done = await waitUntil(() => readState({ ...args, wait: true }), 20000);
  state = readState(args);
  if (!done) state.timed_out = true;
  return state;
}
