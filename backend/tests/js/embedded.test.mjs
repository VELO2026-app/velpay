// The document of an agent's embedded form (DM-372, embedded.js), and the
// page's way to it (page.js). embedded.js itself is run against a stand-in of
// its document, its window and the agent's script -- names of an agent that is
// none, no package of npm. Every expected value is written out.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { afterEach, describe, test } from "node:test";

import { STATIC, answer, clean, page, settle, stand } from "./stand.mjs";
import { embeddedAddress, ofSources, readPayment } from "../../app/page_static/logic.js";

const TEXTS = {
  title: "Payment", item_name: "Top-up", choose: "Choose", total: "Total", fee: "Fee",
  pay: "Pay", wait: "Waiting", close: "Close", failure: "Something went wrong.",
  "kind.card": "Card", "code.bad_signature": "Not signed.", "code.already_paid": "Already paid.",
  "code.attempt_open": "Being opened.", "code.no_method": "No such way.",
};
const TEXTS_BODY = { lang: "en", texts: TEXTS, logo: false };
const ACTION = {
  payment: "p-1",
  action: { kind: "embedded", url: null, params: { key: "zz-key", session: "zz-session" } },
};
const METAS = {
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
  metas = METAS, hash = `#${TOKEN}`, script = "load", agent, texts = () => answer(200, TEXTS_BODY),
  payment = () => answer(200, ACTION), trusted = true,
} = {}) {
  const seen = { log: [], asked: [], mounted: [], options: null, key: null, policy: null };
  const ids = {};
  const node = () => {
    const classes = new Set();
    return {
      hidden: false, textContent: "", className: "", listeners: {},
      classList: { add: (name) => classes.add(name), has: (name) => classes.has(name) },
      addEventListener(type, listener) { this.listeners[type] = listener; },
    };
  };
  for (const id of ["notice", "code", "fallback", "form"]) {
    ids[id] = node();
  }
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
  window.parent = window;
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
    assert.equal(path, "/v1/page/payment");
    seen.asked.push(JSON.parse(init.body));
    return payment();
  };
  runs += 1;
  await import(new URL(`embedded.js?run=${runs}`, STATIC).href);
  await settle();
  return {
    ...seen, window, root,
    notice: ids.notice.hidden ? null : ids.notice.textContent,
    code: ids.code.textContent,
    neutral: !ids.fallback.hidden && ids.fallback.classList.has("now"),
  };
}

test("the form is put up by the agent's script, by the names of the data", async () => {
  const seen = await open();
  assert.equal(seen.key, "zz-key");
  assert.deepEqual(Object.keys(seen.options), ["session"]); // nothing to call back
  assert.equal(await seen.options.session(), "zz-session");
  assert.deepEqual(seen.mounted, ["#form"]);
  assert.deepEqual(seen.asked, [{ token: TOKEN, channel: "card" }]);
  assert.equal(seen.notice, null);
  assert.equal(seen.code, "");
  assert.equal(seen.neutral, false);
  assert.equal(seen.root.classList.has("embedded"), true);
});

test("the token is off the address before anything else, the script last", async () => {
  const seen = await open();
  assert.deepEqual(seen.log, [
    "address /v1/page/embedded/card",
    "fetch /v1/page/texts?lang=",
    "fetch /v1/page/payment",
    "script https://js.zz.example/v1.js at no fragment",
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
      assert.equal(seen.root.classList.has("embedded"), false);
    });
  }
});

describe("no action of this kind: a text, and the agent's script never asked for", () => {
  const cases = [
    ["a refusal", { payment: () => answer(422, { code: "already_paid" }) }, "Already paid."],
    ["being opened", { payment: () => answer(422, { code: "attempt_open" }) }, "Being opened."],
    ["the channel gone", { payment: () => answer(422, { code: "no_method" }) }, "No such way."],
    ["5xx", { payment: () => answer(500, null) }, "Something went wrong."],
    ["the network", { payment: () => { throw new TypeError("no"); } }, "Something went wrong."],
    ["a page of the agent", {
      payment: () => answer(200, { payment: "p-1", action: { kind: "frame", url: "https://js.zz.example/x", params: {} } }),
    }, "Something went wrong."],
    ["no token", { hash: "" }, "Not signed."],
    ["no agent in the document", { metas: {} }, "Something went wrong."],
  ];
  for (const [name, given, text] of cases) {
    test(name, async () => {
      const seen = await open(given);
      assert.equal(seen.notice, text);
      assert.equal(seen.code, "");
      assert.deepEqual(seen.log.filter((line) => line.startsWith("script")), []);
    });
  }
});

test("no texts: the neutral text of the document, at once", async () => {
  const seen = await open({ texts: () => answer(503, null) });
  assert.equal(seen.neutral, true);
  assert.deepEqual(seen.asked, []);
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
  test("embedded: what opens the form", () => {
    assert.deepEqual(readPayment(200, ACTION, []), { screen: "embedded", key: "zz-key", session: "zz-session" });
  });
  const params = { key: "zz-key", session: "zz-session" };
  const cases = [
    ["no key", { kind: "embedded", url: null, params: { session: "s" } }],
    ["no session", { kind: "embedded", url: null, params: { key: "k" } }],
    ["an empty session", { kind: "embedded", url: null, params: { key: "k", session: "" } }],
    ["no params", { kind: "embedded", url: null, params: null }],
    ["an address", { kind: "embedded", url: "https://js.zz.example/", params }],
  ];
  for (const [name, action] of cases) {
    test(`${name}: a failure`, () => {
      assert.deepEqual(readPayment(200, { payment: "p-1", action }, []), { screen: "failure" });
    });
  }
});

// The page itself: a press of the channel, and the same window goes to the
// document of the form -- replaced, so "back" is not a page that chose.
test("the page goes to the document of the form, the token in the fragment", async () => {
  const nodes = stand();
  const went = [];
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
  assert.deepEqual(went, ["/v1/page/embedded/card#e30.c2ln"]);
  assert.equal(nodes.get("frame").hidden, true);
  assert.equal(embeddedAddress("a/b", "t"), "/v1/page/embedded/a%2Fb#t");
});

test("the document holds the nodes embedded.js binds, and no script of its own", () => {
  const text = readFileSync(new URL("embedded.html", STATIC), "utf8");
  for (const id of ["notice", "code", "fallback", "form"]) {
    assert.equal(text.split(`id="${id}"`).length, 2, id);
  }
  assert.deepEqual(text.match(/<script[^>]*>/g), ['<script type="module" src="/v1/page/embedded.js">']);
  assert.doesNotMatch(text, / on[a-z]+=| style=/);
});
