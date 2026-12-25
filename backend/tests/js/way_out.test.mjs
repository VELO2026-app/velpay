// No screen of the page is a dead end in the product's window (DM-419; TZ
// 5.3): a refusal and a failure -- a 429 of velpay's bound is one -- have a
// button that signals ``velpay.close`` with the invoice's key to the product's
// origin alone, by the press and never by itself. None where there is no
// window to close, no key to name, or the token itself was refused; none beside
// the channels, where to choose again is the way on. page.js is run against
// tests/js/stand.mjs. Every expected value is written out.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { afterEach, describe, test } from "node:test";

import { STATIC, answer, clean, page, settle, stand } from "./stand.mjs";

const TEXTS = {
  title: "Payment",
  item_name: "Top-up",
  choose: "Choose",
  total: "Total",
  fee: "Fee",
  pay: "Pay",
  wait: "Waiting",
  close: "Close it",
  failure: "Something went wrong.",
  "kind.card": "Card",
  "code.bad_signature": "Not valid.",
  "code.bad_invoice": "Not valid either.",
  "code.expired": "Expired.",
  "code.already_paid": "Already paid.",
  "code.key_conflict": "Start again.",
  "code.bad_currency": "Not this currency.",
  "code.no_method": "Unavailable.",
};
const CHANNELS = [{ id: "card", kind: "card", charge: 50750, fee: 750 }];
const INVOICE = { key: "topup-1", amount: 50000, currency: "EUR", minor_unit: 2, status: "open" };
// {"key":"topup-1","lang":"en"}, signed by nobody: the page does not check it.
const HASH = "#eyJrZXkiOiJ0b3B1cC0xIiwibGFuZyI6ImVuIn0.c2ln";
const SIGNAL = [[{ type: "velpay.close", key: "topup-1" }, "https://app.instance.test"]];
const TOO_MANY = () => answer(429, { code: "too_many_requests" });

afterEach(clean);

function product() {
  const got = [];
  return { got, postMessage: (data, origin) => got.push([data, origin]) };
}

function serve({ texts, invoice, payment } = {}) {
  const sent = [];
  globalThis.fetch = async (path) => {
    sent.push(path.split("?")[0]);
    if (path.startsWith("/v1/page/texts")) {
      return (texts ?? (() => answer(200, { lang: "en", texts: TEXTS, logo: false })))();
    }
    if (path === "/v1/page/invoice") {
      return (invoice ?? (() => answer(200, { invoice: INVOICE, channels: CHANNELS })))();
    }
    return payment();
  };
  return sent;
}

const shown = (nodes) => (nodes.get("close").hidden ? null : nodes.get("close").textContent);

function click(node) {
  for (const listener of node.clicks) {
    listener();
  }
}

function choose(nodes) {
  const [item] = nodes.get("channels").children;
  click(item.children[0]);
  return settle();
}

// Every code the screen of a refusal has, of the invoice and of the choice.
const CODES = [
  ["bad_invoice", "Not valid either."],
  ["expired", "Expired."],
  ["already_paid", "Already paid."],
  ["key_conflict", "Start again."],
  ["bad_currency", "Not this currency."],
  ["no_method", "Unavailable."],
  ["never_heard_of", "Something went wrong."],
];

describe("a refusal has a way out", () => {
  for (const [code, text] of CODES) {
    test(`${code} of the invoice`, async () => {
      const parent = product();
      const nodes = stand({ parent, hash: HASH });
      serve({ invoice: () => answer(422, { code }) });
      await page();
      assert.equal(nodes.get("notice").textContent, text);
      assert.equal(shown(nodes), "Close it");
      assert.deepEqual(parent.got, []); // never by itself
      click(nodes.get("close"));
      assert.deepEqual(parent.got, SIGNAL);
    });
  }

  for (const [code, text] of CODES.filter(([each]) => each !== "no_method")) {
    test(`${code} of the choice`, async () => {
      const parent = product();
      const nodes = stand({ parent, hash: HASH });
      serve({ payment: () => answer(422, { code }) });
      await page();
      assert.equal(shown(nodes), null); // the channels are the way on
      await choose(nodes);
      assert.equal(nodes.get("choose").hidden, true);
      assert.equal(nodes.get("notice").textContent, text);
      assert.equal(shown(nodes), "Close it");
      click(nodes.get("close"));
      assert.deepEqual(parent.got, SIGNAL);
    });
  }

  test("out of the product's window there is nothing to close", async () => {
    for (const [code] of CODES) {
      const nodes = stand({ hash: HASH });
      serve({ invoice: () => answer(422, { code }) });
      await page();
      assert.equal(shown(nodes), null);
    }
  });

  test("a token refused, none, or one with no key: the text alone", async () => {
    for (const [hash, code] of [[HASH, "bad_signature"], ["", null], ["#e30.c2ln", "expired"], ["#x", "expired"]]) {
      const nodes = stand({ parent: product(), hash });
      serve({ invoice: () => answer(422, { code }) });
      await page();
      assert.notEqual(nodes.get("notice").textContent, "");
      assert.equal(shown(nodes), null);
    }
  });
});

describe("a failure has a way out: 429 at each step", () => {
  test("the texts: the neutral text and the neutral name", async () => {
    const parent = product();
    const nodes = stand({ parent, hash: HASH });
    nodes.get("close").textContent = "Close (neutral)";
    const sent = serve({ texts: TOO_MANY });
    await page();
    assert.equal(nodes.get("fallback").hidden, false);
    assert.equal(shown(nodes), "Close (neutral)");
    click(nodes.get("close"));
    assert.deepEqual(parent.got, SIGNAL);
    assert.deepEqual(sent, ["/v1/page/texts"]);
  });

  test("the invoice: the Brand's, and no request by itself", async () => {
    const parent = product();
    const nodes = stand({ parent, hash: HASH });
    const sent = serve({ invoice: TOO_MANY });
    await page();
    assert.equal(nodes.get("notice").textContent, "Something went wrong.");
    assert.equal(nodes.get("notice").className, "failure");
    assert.equal(shown(nodes), "Close it");
    click(nodes.get("close"));
    assert.deepEqual(parent.got, SIGNAL);
    await new Promise((resolve) => setTimeout(resolve, 50));
    assert.deepEqual(sent, ["/v1/page/texts", "/v1/page/invoice"]);
  });

  test("the choice: the channels with the text above, a press asks again", async () => {
    const nodes = stand({ parent: product(), hash: HASH });
    const answers = [TOO_MANY(), answer(422, { code: "already_paid" })];
    const sent = serve({ payment: () => answers.shift() });
    await page();
    await choose(nodes);
    assert.equal(nodes.get("choose").hidden, false);
    assert.equal(nodes.get("notice").textContent, "Something went wrong.");
    assert.equal(shown(nodes), null);
    assert.equal(sent.filter((path) => path === "/v1/page/payment").length, 1);
    await choose(nodes);
    assert.equal(nodes.get("notice").textContent, "Already paid.");
  });

  test("out of the product's window: no button", async () => {
    for (const steps of [{ texts: TOO_MANY }, { invoice: TOO_MANY }]) {
      const nodes = stand({ hash: HASH });
      serve(steps);
      await page();
      assert.equal(shown(nodes), null);
    }
  });
});

test("index.html: the button is hidden until the script shows it, once, outside the waiting", () => {
  const html = readFileSync(new URL("index.html", STATIC), "utf8");
  assert.equal(html.match(/<button/g).length, 1);
  assert.match(html, /<\/section>\s*<button id="close" type="button" hidden>/);
});
