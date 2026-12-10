// A choice that failed is no dead end (DM-286): the network, an answer not
// 200 nor 422, an answer not of the page's form, a 422 with no code of its
// form -- the channels stay on with the Brand's text of a failure above them,
// and to try again is the person's press of the same channel: one request
// for one press, none without it. A 422 with a code the page does not know
// stays a refusal; a failure before the channels are shown stays a failure.
// The stand-in of the document, the window and fetch is the one of
// tests/js/retry.test.mjs. Every expected value is written out.

import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { afterEach, describe, test } from "node:test";

import { next } from "../../app/page_static/logic.js";

const STATIC = new URL("../../app/page_static/", import.meta.url);

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "/logic.js") {
      return { url: new URL("logic.js", STATIC).href, shortCircuit: true };
    }
    return nextResolve(specifier, context);
  },
});

const CHANNELS = [{ id: "card", kind: "card", charge: 50750, fee: 750 }];
const INVOICE = { key: "k-1", amount: 50000, currency: "EUR", minor_unit: 2, status: "open" };

describe("the logic: a failed choice gives the channels again", () => {
  test("the channels stay, on, with the failure and no code", () => {
    const channels = { screen: "channels", busy: false, invoice: INVOICE, channels: CHANNELS, notice: null, failed: false };
    const chosen = next(channels, { type: "choose", channel: CHANNELS[0] });
    const failed = next(chosen, { type: "payment", result: { screen: "failure" } });
    assert.equal(failed.screen, "channels");
    assert.equal(failed.busy, false);
    assert.equal(failed.failed, true);
    assert.equal(failed.notice, null);
    assert.deepEqual(failed.channels, CHANNELS);
  });

  test("a refusal after it takes the failure's place", () => {
    const failed = { screen: "channels", busy: true, invoice: INVOICE, channels: CHANNELS, notice: null, failed: true };
    const again = next(failed, { type: "payment", result: { screen: "again", code: "attempt_open" } });
    assert.equal(again.failed, false);
    assert.equal(again.notice, "attempt_open");
  });

  test("a failure of the invoice is still a failure: no channels", () => {
    const found = next({ screen: "loading", busy: false }, { type: "invoice", result: { screen: "failure" } });
    assert.equal(found.screen, "failure");
  });
});

// -- the page ----------------------------------------------------------------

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
  "code.too_many_attempts": "Too many payments are open.",
  "code.attempt_open": "This payment is opening.",
  "code.already_paid": "Already paid.",
};
const IDS = [
  "logo", "title", "notice", "fallback", "choose", "choose-title", "channels",
  "wait", "wait-text", "frame", "close",
];
const HIDDEN = new Set(["logo", "choose", "wait", "frame"]);

// The stand-in of tests/js/page.test.mjs, its nodes keeping their listeners
// of "click" and ``disabled``.
function stand() {
  const nodes = new Map();
  const make = (id) => ({
    id,
    hidden: HIDDEN.has(id),
    disabled: false,
    textContent: "",
    className: "",
    classList: { add() {}, has: () => false },
    children: [],
    clicks: [],
    append(...items) { this.children.push(...items); },
    replaceChildren(...items) { this.children = items; },
    addEventListener(type, listener) {
      if (type === "click") {
        this.clicks.push(listener);
      }
    },
  });
  for (const id of IDS) {
    nodes.set(id, make(id));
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
  return { status, json: async () => body };
}

// fetch by path, every request kept: ``payments`` answers the requests of a
// payment in turn; a request the test did not plan fails it.
function serve(payments) {
  const sent = [];
  const left = [...payments];
  globalThis.fetch = async (path) => {
    sent.push(path.split("?")[0]);
    if (path.startsWith("/v1/page/texts")) {
      return answer(200, { lang: "en", texts: TEXTS, logo: false });
    }
    if (path === "/v1/page/invoice") {
      return answer(200, { invoice: INVOICE, channels: CHANNELS });
    }
    assert.equal(path, "/v1/page/payment");
    assert.ok(left.length > 0, "a request of a payment the test did not plan");
    return left.shift()();
  };
  return sent;
}

let runs = 0;

async function settle() {
  for (let turn = 0; turn < 20; turn += 1) {
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
}

async function page() {
  runs += 1;
  await import(new URL(`page.js?run=${runs}`, STATIC).href);
  await settle();
}

// The button of the one channel as it is now on the screen.
function button(nodes) {
  const [item] = nodes.get("channels").children;
  const [found] = item.children;
  return found;
}

function press(nodes) {
  const found = button(nodes);
  for (const listener of found.clicks) {
    listener();
  }
}

afterEach(() => {
  delete globalThis.document;
  delete globalThis.window;
  delete globalThis.fetch;
});

const PAYMENT = "/v1/page/payment";
const START = ["/v1/page/texts", "/v1/page/invoice"];

const FRAME = { payment: "p-1", action: { kind: "frame", url: "https://pay.fake-agent.example/p" } };

describe("the page: a failed choice is no dead end", () => {
  const failures = [
    ["the network", () => { throw new TypeError("Failed to fetch"); }],
    ["a 502", () => answer(502, null)],
    ["a 404", () => answer(404, { detail: "Not Found" })],
    ["a 200 not of the form", () => answer(200, { payment: "p-1" })],
    ["an action on a host not the agent's", () => answer(200, { payment: "p-1", action: { kind: "frame", url: "https://evil.example/p" } })],
    ["a 422 with no code of the form", () => answer(422, { code: "Not A Code" })],
  ];
  for (const [name, failing] of failures) {
    test(`${name}: the channels on, the failure's text, no request without a press`, async () => {
      const nodes = stand();
      const sent = serve([failing]);
      await page();
      press(nodes);
      await settle();
      assert.equal(nodes.get("choose").hidden, false);
      assert.equal(nodes.get("notice").textContent, "Something went wrong.");
      assert.equal(nodes.get("notice").className, "failure");
      assert.equal(button(nodes).disabled, false);
      await new Promise((resolve) => setTimeout(resolve, 50));
      await settle();
      assert.deepEqual(sent, [...START, PAYMENT]);
    });
  }

  test("the network fell, a press: one request, the agent's page", async () => {
    const nodes = stand();
    const sent = serve([() => { throw new TypeError("Failed to fetch"); }, () => answer(200, FRAME)]);
    await page();
    press(nodes);
    await settle();
    press(nodes);
    await settle();
    assert.deepEqual(sent, [...START, PAYMENT, PAYMENT]);
    assert.equal(nodes.get("wait").hidden, false);
    assert.equal(nodes.get("frame").src, "https://pay.fake-agent.example/p");
  });

  test("the network fell, the attempt is still opening: its text, the channels on", async () => {
    const nodes = stand();
    serve([() => { throw new TypeError("Failed to fetch"); }, () => answer(422, { code: "attempt_open" })]);
    await page();
    press(nodes);
    await settle();
    press(nodes);
    await settle();
    assert.equal(nodes.get("choose").hidden, false);
    assert.equal(nodes.get("notice").textContent, "This payment is opening.");
    assert.equal(nodes.get("notice").className, "refused");
  });

  test("two presses after a failure, the request on its way: one request", async () => {
    const nodes = stand();
    let release;
    const held = new Promise((resolve) => {
      release = resolve;
    });
    const sent = serve([
      () => answer(502, null),
      async () => {
        await held;
        return answer(200, FRAME);
      },
    ]);
    await page();
    press(nodes);
    await settle();
    press(nodes);
    press(nodes);
    await settle();
    assert.deepEqual(sent, [...START, PAYMENT, PAYMENT]);
    release();
    await settle();
    assert.equal(nodes.get("wait").hidden, false);
  });

  test("a 422 with a code the page does not know: a refusal, no channels", async () => {
    const nodes = stand();
    serve([() => answer(422, { code: "something_new" })]);
    await page();
    press(nodes);
    await settle();
    assert.equal(nodes.get("choose").hidden, true);
    assert.equal(nodes.get("notice").textContent, "Something went wrong.");
    assert.equal(nodes.get("notice").className, "refused");
  });
});

describe("the page: a failure before the channels shows none", () => {
  test("the invoice's request fell: the failure, no channels, no payment", async () => {
    const nodes = stand();
    const sent = [];
    globalThis.fetch = async (path) => {
      sent.push(path.split("?")[0]);
      if (path.startsWith("/v1/page/texts")) {
        return answer(200, { lang: "en", texts: TEXTS, logo: false });
      }
      throw new TypeError("Failed to fetch");
    };
    await page();
    assert.equal(nodes.get("choose").hidden, true);
    assert.equal(nodes.get("notice").textContent, "Something went wrong.");
    assert.equal(nodes.get("channels").children.length, 0);
    assert.deepEqual(sent, START);
  });
});
