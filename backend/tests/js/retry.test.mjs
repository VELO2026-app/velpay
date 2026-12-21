// Trying again after too_many_attempts and attempt_open (DM-284): the page
// keeps the channels on, with the Brand's text of the code above them, as it
// does after agent_unavailable; to try again is the person's press of a
// channel -- one request of the payment for one press, none without it. Every
// other refusal stays as it was. page.js itself is run against the stand-in of
// the document and the window of tests/js/stand.mjs (DM-335), the listeners
// of its buttons kept so a test can press them; fetch is this file's. Every expected
// value is written out.

import assert from "node:assert/strict";
import { afterEach, describe, test } from "node:test";

import { answer, clean, page, settle, stand } from "./stand.mjs";
import { next, readPayment } from "../../app/page_static/logic.js";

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

afterEach(clean);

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
