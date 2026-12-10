// The binding of the payment page (app/page_static/page.js) when a step
// fails (DM-277): the page is never blank. page.js itself is run, its main()
// and all, against a small stand-in of the document, the window and fetch --
// no package of npm. Its import "/logic.js" (an absolute path of the
// page's own domain) is resolved to the file by a hook of Node's loader.
// Every expected value is written out.

import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { afterEach, describe, test } from "node:test";

const STATIC = new URL("../../app/page_static/", import.meta.url);

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "/logic.js") {
      return { url: new URL("logic.js", STATIC).href, shortCircuit: true };
    }
    return nextResolve(specifier, context);
  },
});

const TEXTS = {
  title: "Payment",
  item_name: "Top-up",
  choose: "Choose",
  total: "Total",
  fee: "Fee",
  pay: "Pay",
  wait: "Waiting",
  close: "Close",
  failure: "Something went wrong.",
  "kind.card": "Card",
  "kind.apple_pay": "Apple Pay",
  "kind.google_pay": "Google Pay",
  "kind.qr": "QR code",
};
const TEXTS_BODY = { lang: "en", texts: TEXTS, logo: false };
const INVOICE_BODY = {
  invoice: { key: "k-1", amount: 50000, currency: "EUR", minor_unit: 2, status: "open" },
  channels: [{ id: "card", kind: "card", charge: 50750, fee: 750 }],
};
const IDS = [
  "logo", "title", "notice", "fallback", "choose", "choose-title", "channels",
  "wait", "wait-text", "frame", "close",
];
const HIDDEN = new Set(["logo", "choose", "wait", "frame"]);

function stand(missing = []) {
  const nodes = new Map();
  const make = (id) => {
    const classes = new Set();
    return {
      id,
      hidden: HIDDEN.has(id),
      textContent: "",
      className: "",
      classList: { add: (name) => classes.add(name), has: (name) => classes.has(name) },
      children: [],
      append(...items) { this.children.push(...items); },
      replaceChildren(...items) { this.children = items; },
      addEventListener() {},
    };
  };
  for (const id of IDS) {
    if (!missing.includes(id)) {
      nodes.set(id, make(id));
    }
  }
  const metas = {
    "velpay-product-origin": "https://app.instance.test",
    "velpay-agent-hosts": "pay.fake-agent.example",
  };
  globalThis.document = {
    title: "",
    documentElement: { lang: "en" },
    getElementById: (id) => nodes.get(id) ?? null,
    querySelector: (selector) => ({ content: metas[/name="([^"]+)"/.exec(selector)[1]] }),
    createElement: () => make(""),
  };
  const window = { location: { hash: "#e30.c2ln", assign() {} }, postMessage() {} };
  window.parent = window;
  globalThis.window = window;
  return nodes;
}

function answer(status, body) {
  return {
    status,
    json: async () => {
      if (body === undefined) {
        throw new SyntaxError("not JSON");
      }
      return body;
    },
  };
}

// fetch by path: a function of the path gives the answer, or throws.
function serve(routes) {
  globalThis.fetch = async (path) => {
    const route = Object.keys(routes).find((prefix) => path.startsWith(prefix));
    assert.ok(route, `no route for ${path}`);
    return routes[route]();
  };
}

let runs = 0;

// page.js evaluated afresh -- a query makes it a new module -- and its
// main() given the turns it needs: every stand-in answers at once.
async function page() {
  runs += 1;
  await import(new URL(`page.js?run=${runs}`, STATIC).href);
  for (let turn = 0; turn < 20; turn += 1) {
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
}

afterEach(() => {
  delete globalThis.document;
  delete globalThis.window;
  delete globalThis.fetch;
});

function shownAtOnce(nodes) {
  const fallback = nodes.get("fallback");
  return fallback.hidden === false && fallback.classList.has("now");
}

describe("the texts never came: the neutral text of index.html, at once", () => {
  const cases = {
    "a status of 5xx": () => answer(503, TEXTS_BODY),
    "a body not JSON": () => answer(200, undefined),
    "a body not of the page's form": () => answer(200, { lang: "en", texts: { title: "x" }, logo: false }),
    "the network": () => {
      throw new TypeError("Failed to fetch");
    },
  };
  for (const [name, texts] of Object.entries(cases)) {
    test(name, async () => {
      const nodes = stand();
      serve({ "/v1/page/texts": texts });
      await page();
      assert.equal(shownAtOnce(nodes), true);
      assert.equal(nodes.get("notice").textContent, "");
      assert.equal(nodes.get("choose").hidden, true);
    });
  }
});

describe("the texts came, a later step failed: the Brand's failure", () => {
  test("a step of main() throws", async () => {
    const nodes = stand(["close"]); // element("close") is null: a TypeError
    serve({ "/v1/page/texts": () => answer(200, TEXTS_BODY) });
    await page();
    assert.equal(nodes.get("notice").textContent, "Something went wrong.");
    assert.equal(nodes.get("notice").className, "failure");
    assert.equal(nodes.get("fallback").hidden, true);
    assert.equal(nodes.get("fallback").classList.has("now"), false);
  });

  test("the invoice cannot be asked for", async () => {
    const nodes = stand();
    serve({
      "/v1/page/texts": () => answer(200, TEXTS_BODY),
      "/v1/page/invoice": () => {
        throw new TypeError("Failed to fetch");
      },
    });
    await page();
    assert.equal(nodes.get("notice").textContent, "Something went wrong.");
    assert.equal(nodes.get("fallback").hidden, true);
  });
});

// DM-281: the script hides the neutral text as it starts -- a page that
// loads slowly (longer than the delay of page.css) never shows a failure it
// has not had.
test("a slow load: the neutral text is hidden while the page waits", async () => {
  const nodes = stand();
  serve({ "/v1/page/texts": () => new Promise(() => {}) });
  await page();
  assert.equal(nodes.get("fallback").hidden, true);
  assert.equal(nodes.get("fallback").classList.has("now"), false);
  assert.equal(nodes.get("notice").textContent, "");
});

test("all in order: the channels, no failure anywhere", async () => {
  const nodes = stand();
  serve({
    "/v1/page/texts": () => answer(200, TEXTS_BODY),
    "/v1/page/invoice": () => answer(200, INVOICE_BODY),
  });
  await page();
  assert.equal(nodes.get("fallback").hidden, true);
  assert.equal(nodes.get("fallback").classList.has("now"), false);
  assert.equal(nodes.get("notice").textContent, "");
  assert.equal(nodes.get("choose").hidden, false);
  assert.equal(nodes.get("title").textContent, "Payment");
  assert.equal(nodes.get("channels").children.length, 1);
});
