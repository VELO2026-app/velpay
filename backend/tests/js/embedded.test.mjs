// The document of an agent's embedded form (DM-372, embedded.js), and the
// page's way to it (page.js). embedded.js itself is run against a stand-in of
// its document, its window and the agent's script -- names of an agent that is
// none, no package of npm. Every expected value is written out.
//
// Changed by DM-411: the document has the key of the attempt in its address,
// not the invoice's token, asks for the form by it and keeps it there; a dead
// end has a way out in the product's window.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { afterEach, describe, test } from "node:test";

import { STATIC, answer, clean, page, settle, stand } from "./stand.mjs";
import {
  embeddedAddress, invoiceKeyFrom, langFrom, ofSources, readForm, readPayment,
} from "../../app/page_static/logic.js";

const TEXTS = {
  title: "Payment", item_name: "Top-up", choose: "Choose", total: "Total", fee: "Fee",
  pay: "Pay", wait: "Waiting", close: "Close", failure: "Something went wrong.",
  "kind.card": "Card", "code.bad_signature": "Not signed.", "code.already_paid": "Already paid.",
  "code.attempt_expired": "Ran out.", "code.declined": "Declined.", "code.cancelled": "Cancelled.",
  "code.agent_unavailable": "Unavailable.",
};
const TEXTS_BODY = { lang: "en", texts: TEXTS, logo: false };
// The payload is {"payment": "p-1", "lang": "uk", "key": "topup-1"}.
const KEY = "eyJwYXltZW50IjogInAtMSIsICJsYW5nIjogInVrIiwgImtleSI6ICJ0b3B1cC0xIn0.c2ln";
const ACTION = {
  payment: "p-1",
  action: { kind: "embedded", url: null, params: { attempt: KEY } },
};
const FORM = { params: { key: "zz-key", session: "zz-session" } };
const PRODUCT = "https://app.instance.test";
const METAS = {
  "velpay-product-origin": PRODUCT,
  "velpay-channel": "card",
  "velpay-script": "https://js.zz.example/v1.js",
  "velpay-scripts": "https://js.zz.example https://*.js.zz.example",
  "velpay-start": "ZzPay",
  "velpay-create": "form",
  "velpay-option": "session",
};
const TOKEN = "e30.c2ln";

afterEach(clean);

let runs = 0;

// embedded.js in its document. ``script`` -- what the agent's script does once
// asked for: "load", "error", or nothing ever. Gives what happened, in order.
async function open({
  metas = METAS, hash = `#${KEY}`, framed = true, script = "load", agent, texts = () => answer(200, TEXTS_BODY),
  form = () => answer(200, FORM), trusted = true,
} = {}) {
  const seen = { log: [], asked: [], mounted: [], options: null, key: null, policy: null, signals: [] };
  const ids = {};
  const node = () => {
    const classes = new Set();
    return {
      hidden: false, textContent: "", className: "", listeners: {},
      classList: { add: (name) => classes.add(name), has: (name) => classes.has(name) },
      addEventListener(type, listener) { this.listeners[type] = listener; },
    };
  };
  for (const id of ["notice", "code", "fallback", "form", "close"]) {
    ids[id] = node();
  }
  ids.close.hidden = true;
  ids.close.textContent = "Close (neutral)";
  const root = node();
  globalThis.document = {
    title: "", documentElement: root, getElementById: (id) => ids[id] ?? null,
    querySelector: (selector) => ({ content: metas[/name="([^"]+)"/.exec(selector)[1]] ?? "" }),
    createElement: node,
    head: {
      append(added) {
        seen.log.push(`script ${added.src} at ${window.location.hash || "no fragment"}`);
        if (script !== "never") {
          setTimeout(() => added.listeners[script](), 0);
        }
      },
    },
  };
  const window = {
    location: { hash, pathname: "/v1/page/embedded/card" },
    history: {
      replaceState(_state, _title, address) {
        seen.log.push(`address ${address}`);
        window.location.hash = "";
      },
    },
  };
  window.parent = framed ? { postMessage: (...given) => seen.signals.push(given) } : window;
  if (trusted) {
    window.trustedTypes = { createPolicy: (name, rules) => { seen.policy = [name, rules]; } };
  }
  window.ZzPay = agent ?? ((key) => {
    seen.key = key;
    return {
      form: async (options) => {
        seen.options = options;
        return { mount: (selector) => seen.mounted.push(selector) };
      },
    };
  });
  globalThis.window = window;
  globalThis.fetch = async (path, init) => {
    seen.log.push(`fetch ${path}`);
    if (path.startsWith("/v1/page/texts")) {
      return texts();
    }
    assert.equal(path, "/v1/page/attempt");
    seen.asked.push(JSON.parse(init.body));
    return form();
  };
  runs += 1;
  await import(new URL(`embedded.js?run=${runs}`, STATIC).href);
  await settle();
  return {
    ...seen, window, root,
    notice: ids.notice.hidden ? null : ids.notice.textContent,
    code: ids.code.textContent,
    button: ids.close.hidden ? null : ids.close.textContent,
    press: () => ids.close.listeners.click(),
    neutral: !ids.fallback.hidden && ids.fallback.classList.has("now"),
  };
}

test("the form is put up by the agent's script, by the names of the data", async () => {
  const seen = await open();
  assert.equal(seen.key, "zz-key");
  assert.deepEqual(Object.keys(seen.options), ["session"]); // nothing to call back
  assert.equal(await seen.options.session(), "zz-session");
  assert.deepEqual(seen.mounted, ["#form"]);
  assert.deepEqual(seen.asked, [{ attempt: KEY, channel: "card" }]);
  assert.equal(seen.notice, null);
  assert.equal(seen.code, "");
  assert.equal(seen.button, null); // nothing of velpay's beside the form
  assert.deepEqual(seen.signals, []);
  assert.equal(seen.neutral, false);
  assert.equal(seen.root.classList.has("embedded"), true);
});

// Loaded again, the document has nothing but its address.
test("the key stays in the address, the script last", async () => {
  const seen = await open();
  assert.deepEqual(seen.log, [
    "fetch /v1/page/texts?lang=uk",
    "fetch /v1/page/attempt",
    `script https://js.zz.example/v1.js at #${KEY}`,
  ]);
});

test("until the script is there, the text of waiting", async () => {
  const seen = await open({ script: "never" });
  assert.equal(seen.notice, "Waiting");
  assert.equal(seen.code, "");
  assert.deepEqual(seen.mounted, []);
});

describe("the agent's script gave no form: the failure and its code, never blank", () => {
  const cases = {
    "it did not load": { script: "error" },
    "it has no such function": { metas: { ...METAS, "velpay-start": "Other" } },
    "it throws": { agent: () => { throw new Error("no"); } },
    "it has no such method": { agent: () => ({}) },
    "its form fails": { agent: () => ({ form: async () => { throw new Error("no"); } }) },
    "its form cannot be shown": { agent: () => ({ form: async () => ({}) }) },
  };
  for (const [name, given] of Object.entries(cases)) {
    test(name, async () => {
      const seen = await open(given);
      assert.equal(seen.notice, "Something went wrong.");
      assert.equal(seen.code, "agent_script");
      assert.equal(seen.button, "Close");
      assert.equal(seen.root.classList.has("embedded"), false);
    });
  }
});

describe("no form to show: a text, a way out, and the agent's script never asked for", () => {
  const code = (value) => ({ form: () => answer(422, { code: value }) });
  const cases = [
    ["paid", code("already_paid"), "Already paid.", "Close"],
    ["the term is over", code("attempt_expired"), "Ran out.", "Close"],
    ["declined", code("declined"), "Declined.", "Close"],
    ["cancelled", code("cancelled"), "Cancelled.", "Close"],
    ["failed", code("agent_unavailable"), "Unavailable.", "Close"],
    ["5xx", { form: () => answer(500, null) }, "Something went wrong.", "Close"],
    ["the network", { form: () => { throw new TypeError("no"); } }, "Something went wrong.", "Close"],
    ["an answer of another form", { form: () => answer(200, { params: { key: "zz-key" } }) }, "Something went wrong.", "Close"],
    ["no agent in the document", { metas: { "velpay-product-origin": PRODUCT } }, "Something went wrong.", "Close"],
    // nothing to name in the signal: the window of the product has its own
    ["the key refused", code("bad_signature"), "Not signed.", null],
    ["no key", { hash: "" }, "Not signed.", null],
    ["an empty key", { hash: "#" }, "Not signed.", null],
    ["a key that cannot be read, no answer", { hash: "#x", form: () => answer(500, null) }, "Something went wrong.", null],
  ];
  for (const [name, given, text, button] of cases) {
    test(name, async () => {
      const seen = await open(given);
      assert.equal(seen.notice, text);
      assert.equal(seen.code, "");
      assert.equal(seen.button, button);
      const alone = await open({ ...given, framed: false });
      assert.deepEqual([alone.notice, alone.button], [text, null]); // no window to close
      assert.deepEqual(seen.log.filter((line) => line.startsWith("script")), []);
    });
  }
});

test("the button signals the invoice's key to the product's origin alone", async () => {
  const seen = await open({ form: () => answer(422, { code: "attempt_expired" }) });
  assert.deepEqual(seen.signals, []); // the person's press, never by itself
  seen.press();
  assert.deepEqual(seen.signals, [[{ type: "velpay.close", key: "topup-1" }, PRODUCT]]);
});

test("the invoice's token in the address is no key: refused, no order asked for", async () => {
  const seen = await open({ hash: `#${TOKEN}`, form: () => answer(422, { code: "bad_signature" }) });
  assert.deepEqual(seen.asked, [{ attempt: TOKEN, channel: "card" }]);
  assert.deepEqual(seen.log.slice(1), ["fetch /v1/page/attempt"]);
});

describe("no texts: the neutral text of the document, at once, and the neutral button", () => {
  const failures = {
    "not of the form": () => answer(503, null),
    "the network": () => { throw new TypeError("no"); },
  };
  for (const [name, texts] of Object.entries(failures)) {
    test(name, async () => {
      const seen = await open({ texts });
      assert.equal(seen.neutral, true);
      assert.deepEqual(seen.asked, []);
      assert.equal(seen.button, "Close (neutral)");
      seen.press();
      assert.deepEqual(seen.signals, [[{ type: "velpay.close", key: "topup-1" }, PRODUCT]]);
      assert.equal((await open({ texts, framed: false })).button, null);
      assert.equal((await open({ texts, hash: "" })).button, null);
    });
  }
});

test("Trusted Types: the agent's own scripts alone, and no HTML", async () => {
  const [name, rules] = (await open()).policy;
  assert.equal(name, "default");
  assert.deepEqual(Object.keys(rules), ["createScriptURL"]);
  assert.equal(rules.createScriptURL("https://js.zz.example/a.js"), "https://js.zz.example/a.js");
  assert.equal(rules.createScriptURL("https://x.js.zz.example/a.js"), "https://x.js.zz.example/a.js");
  assert.equal(rules.createScriptURL("https://evil.example/a.js"), null);
});

test("a browser with no Trusted Types puts the form up too", async () => {
  assert.deepEqual((await open({ trusted: false })).mounted, ["#form"]);
});

test("an address is of the sources", () => {
  const sources = METAS["velpay-scripts"].split(" ");
  const cases = [
    ["https://js.zz.example/a.js", true],
    ["https://a.b.js.zz.example/a.js", true],
    ["http://js.zz.example/a.js", false],
    ["http://a.js.zz.example/a.js", false],
    ["https://js.zz.example:444/a.js", false],
    ["https://a.js.zz.example:444/a.js", false],
    ["https://evil-js.zz.example/a.js", false],
    ["https://js.zz.example.evil/a.js", false],
    ["https://evil.example/?https://js.zz.example", false],
    ["/a.js", false],
    ["data:text/javascript,1", false],
    ["", false],
  ];
  for (const [address, taken] of cases) {
    assert.equal(ofSources(address, sources), taken, address);
  }
});

describe("the answer of a payment", () => {
  test("embedded: the key of the attempt", () => {
    assert.deepEqual(readPayment(200, ACTION, []), { screen: "embedded", attempt: KEY });
  });
  const params = { attempt: KEY };
  const cases = [
    ["what opens the form is not the page's", { kind: "embedded", url: null, params: FORM.params }],
    ["an empty key", { kind: "embedded", url: null, params: { attempt: "" } }],
    ["no params", { kind: "embedded", url: null, params: null }],
    ["an address", { kind: "embedded", url: "https://js.zz.example/", params }],
  ];
  for (const [name, action] of cases) {
    test(`${name}: a failure`, () => {
      assert.deepEqual(readPayment(200, { payment: "p-1", action }, []), { screen: "failure" });
    });
  }
});

describe("the answer of an attempt", () => {
  test("what opens the form", () => {
    assert.deepEqual(readForm(200, FORM), { screen: "form", key: "zz-key", session: "zz-session" });
  });
  test("a refusal has its code", () => {
    assert.deepEqual(readForm(422, { code: "declined" }), { screen: "refused", code: "declined" });
  });
  const { params } = FORM;
  const cases = [
    ["no key", 200, { params: { session: "s" } }], ["no session", 200, { params: { key: "k" } }],
    ["an empty session", 200, { params: { key: "k", session: "" } }], ["no params", 200, {}],
    ["params null", 200, { params: null }], ["no body", 200, null], ["a list", 200, []],
    ["another status", 500, { params }], ["a refusal with no code", 422, {}],
  ];
  for (const [name, status, body] of cases) {
    test(`${name}: a failure`, () => {
      assert.deepEqual(readForm(status, body), { screen: "failure" });
    });
  }
});

test("the payload of a key: the language and the invoice's key, or nothing", () => {
  const signed = (value) => `${Buffer.from(JSON.stringify(value)).toString("base64url")}.c2ln`;
  assert.deepEqual([langFrom(KEY), invoiceKeyFrom(KEY)], ["uk", "topup-1"]);
  const none = [null, undefined, "", "x", "!.c2ln", signed(null), signed("a"), signed({}),
    signed({ key: 5 }), signed({ key: "" }), signed({ key: "a b" }), signed({ key: "k".repeat(65) })];
  for (const given of none) {
    assert.equal(invoiceKeyFrom(given), null, String(given));
  }
  assert.equal(invoiceKeyFrom(signed({ key: "k".repeat(64) })), "k".repeat(64));
});

// The page itself: a press of the channel, and the same window goes to the
// document of the form -- replaced, so "back" is not a page that chose. The
// token is off its address before that (DM-411): a browser tells the next
// document where its window came from.
test("the page goes to the document of the form, its token off its address first", async () => {
  const nodes = stand();
  const went = [];
  globalThis.window.location.pathname = "/";
  globalThis.window.history = { replaceState: (...given) => went.push(given) };
  globalThis.window.location.replace = (address) => went.push(address);
  globalThis.window.location.assign = () => assert.fail("not a page of the agent");
  globalThis.fetch = async (path) => {
    if (path.startsWith("/v1/page/texts")) {
      return answer(200, TEXTS_BODY);
    }
    if (path === "/v1/page/invoice") {
      return answer(200, {
        invoice: { key: "k-1", amount: 1000, currency: "USD", minor_unit: 2, status: "open" },
        channels: [{ id: "card", kind: "card", charge: 1000, fee: 0 }],
      });
    }
    return answer(200, ACTION);
  };
  await page();
  const [item] = nodes.get("channels").children;
  item.children[0].clicks[0]();
  await settle();
  assert.deepEqual(went, [[null, "", "/"], `/v1/page/embedded/card#${KEY}`]);
  assert.equal(nodes.get("frame").hidden, true);
  assert.equal(embeddedAddress("a/b", "t"), "/v1/page/embedded/a%2Fb#t");
});

test("the document holds the nodes embedded.js binds, and no script of its own", () => {
  const text = readFileSync(new URL("embedded.html", STATIC), "utf8");
  for (const id of ["notice", "code", "fallback", "form", "close"]) {
    assert.equal(text.split(`id="${id}"`).length, 2, id);
  }
  assert.deepEqual(text.match(/<script[^>]*>/g), ['<script type="module" src="/v1/page/embedded.js">']);
  assert.doesNotMatch(text, / on[a-z]+=| style=/);
  assert.match(text, /<button id="close" type="button" hidden>/); // no script -- no button
});
