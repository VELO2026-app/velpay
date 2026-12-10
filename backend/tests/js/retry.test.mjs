// Trying again after too_many_attempts and attempt_open (DM-284): the page
// keeps the channels on, with the Brand's text of the code above them, as it
// does after agent_unavailable; to try again is the person's press of a
// channel -- one request of the payment for one press, none without it. Every
// other refusal stays as it was. page.js itself is run against a stand-in of
// the document, the window and fetch, as tests/js/page.test.mjs does, with
// the listeners of its buttons kept so a test can press them. Every expected
// value is written out.

import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { afterEach, describe, test } from "node:test";

import { next, readPayment } from "../../app/page_static/logic.js";

const STATIC = new URL("../../app/page_static/", import.meta.url);

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "/logic.js") {
      return { url: new URL("logic.js", STATIC).href, shortCircuit: true };
    }
    return nextResolve(specifier, context);
  },
});

const HOSTS = ["pay.fake-agent.example"];
const CHANNELS = [{ id: "card", kind: "card", charge: 50750, fee: 750 }];
const INVOICE = { key: "k-1", amount: 50000, currency: "EUR", minor_unit: 2, status: "open" };

// -- the logic ---------------------------------------------------------------

describe("the logic: the two refusals give the channels again", () => {
  for (const code of ["too_many_attempts", "attempt_open"]) {
    test(`${code} is the channels again with its code`, () => {
      assert.deepEqual(readPayment(422, { code }, HOSTS), { screen: "again", code });
    });

    test(`${code}: the channels stay, on, with the notice`, () => {
      const channels = { screen: "channels", busy: false, invoice: INVOICE, channels: CHANNELS, notice: null };
      const chosen = next(channels, { type: "choose", channel: CHANNELS[0] });
      const again = next(chosen, { type: "payment", result: { screen: "again", code } });
      assert.equal(again.screen, "channels");
      assert.equal(again.busy, false);
      assert.equal(again.notice, code);
      assert.deepEqual(again.channels, CHANNELS);
    });
  }

  test("agent_unavailable is as before", () => {
    assert.deepEqual(readPayment(422, { code: "agent_unavailable" }, HOSTS), {
      screen: "again",
      code: "agent_unavailable",
    });
  });

  for (const code of ["already_paid", "expired", "declined", "bad_signature"]) {
    test(`${code} is still a refusal, no channels`, () => {
      assert.deepEqual(readPayment(422, { code }, HOSTS), { screen: "refused", code });
    });
  }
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

describe("the page: no dead end after the two refusals", () => {
  for (const [code, text] of [
    ["too_many_attempts", "Too many payments are open."],
    ["attempt_open", "This payment is opening."],
  ]) {
    test(`${code}: the channels on, its text, no request without a press`, async () => {
      const nodes = stand();
      const sent = serve([() => answer(422, { code })]);
      await page();
      press(nodes);
      await settle();
      assert.equal(nodes.get("choose").hidden, false);
      assert.equal(nodes.get("notice").textContent, text);
      assert.equal(nodes.get("notice").className, "refused");
      assert.equal(button(nodes).disabled, false);
      await new Promise((resolve) => setTimeout(resolve, 50));
      await settle();
      assert.deepEqual(sent, [...START, PAYMENT]);
    });

    test(`${code}: a press tries again -- one request of the payment`, async () => {
      const nodes = stand();
      const sent = serve([
        () => answer(422, { code }),
        () => answer(200, { payment: "p-1", action: { kind: "frame", url: "https://pay.fake-agent.example/p" } }),
      ]);
      await page();
      press(nodes);
      await settle();
      press(nodes);
      await settle();
      assert.deepEqual(sent, [...START, PAYMENT, PAYMENT]);
      assert.equal(nodes.get("wait").hidden, false);
      assert.equal(nodes.get("frame").src, "https://pay.fake-agent.example/p");
    });
  }

  test("two presses while the request is on its way: one request", async () => {
    const nodes = stand();
    let release;
    const held = new Promise((resolve) => {
      release = resolve;
    });
    const sent = serve([
      () => answer(422, { code: "too_many_attempts" }),
      async () => {
        await held;
        return answer(422, { code: "too_many_attempts" });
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
    assert.equal(button(nodes).disabled, false);
  });

  test("paid in another tab: the press gives already_paid, its text, no channels", async () => {
    const nodes = stand();
    const sent = serve([
      () => answer(422, { code: "too_many_attempts" }),
      () => answer(422, { code: "already_paid" }),
    ]);
    await page();
    press(nodes);
    await settle();
    press(nodes);
    await settle();
    assert.deepEqual(sent, [...START, PAYMENT, PAYMENT]);
    assert.equal(nodes.get("choose").hidden, true);
    assert.equal(nodes.get("notice").textContent, "Already paid.");
    assert.equal(nodes.get("notice").className, "refused");
  });
});
