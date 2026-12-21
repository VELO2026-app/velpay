// The page in the product's window and the agent's page in its frame
// (DM-333; the owner, 2026-12-14). In the product's window the page shows
// no title of its own, in no state. While the agent's page is open in the
// page's frame, nothing of the page's is shown -- no title, no text of
// waiting, no button -- the frame alone, the whole window (the root
// .framed, page.css). The text of waiting and the button stay where the
// agent's page is not in the frame: the external window. page.js is run
// against tests/js/stand.mjs; the layout itself is not measured here (no
// layout in node) -- the stand of DM-263 looks at it. Every expected value
// is written out.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { afterEach, describe, test } from "node:test";

import { IDS, STATIC, answer, clean, page, settle, stand } from "./stand.mjs";
import { agentInFrame, initial } from "../../app/page_static/logic.js";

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
  "code.already_paid": "Already paid.",
};
const CHANNELS = [{ id: "card", kind: "card", charge: 50750, fee: 750 }];
const INVOICE = { key: "k-1", amount: 50000, currency: "EUR", minor_unit: 2, status: "open" };
const FRAME = { payment: "p-1", action: { kind: "frame", url: "https://pay.fake-agent.example/f", params: {} } };
const EXTERNAL = { payment: "p-1", action: { kind: "external", url: "https://pay.fake-agent.example/e", params: {} } };

afterEach(clean);

// fetch: the texts, the invoice, then ``payment`` -- the answer of the one
// request of a payment, or a function of it.
function serve(payment = null, invoice = () => answer(200, { invoice: INVOICE, channels: CHANNELS })) {
  globalThis.fetch = async (path) => {
    if (path.startsWith("/v1/page/texts")) {
      return answer(200, { lang: "en", texts: TEXTS, logo: true });
    }
    if (path === "/v1/page/invoice") {
      return invoice();
    }
    assert.equal(path, "/v1/page/payment");
    assert.ok(payment !== null, "a request of a payment the test did not plan");
    return payment();
  };
}

// The product's window the page is framed in: the signals it got.
function product() {
  const got = [];
  return { got, postMessage: (data, origin) => got.push([data, origin]) };
}

async function press(nodes) {
  const [item] = nodes.get("channels").children;
  const [button] = item.children;
  for (const listener of button.clicks) {
    listener();
  }
  await settle();
}

// What of the page's own is on the screen.
function seen(nodes) {
  return {
    head: !nodes.get("head").hidden,
    notice: !nodes.get("notice").hidden,
    choose: !nodes.get("choose").hidden,
    wait: !nodes.get("wait").hidden,
    waitText: nodes.get("wait-text").hidden ? null : nodes.get("wait-text").textContent,
    close: nodes.get("close").hidden ? null : nodes.get("close").textContent,
    frame: nodes.get("frame").hidden ? null : nodes.get("frame").src,
    framed: globalThis.document.documentElement.classList.has("framed"),
  };
}

const ONLY_THE_FRAME = {
  head: false,
  notice: false,
  choose: false,
  wait: true,
  waitText: null,
  close: null,
  frame: "https://pay.fake-agent.example/f",
  framed: true,
};

describe("the logic: the agent's page in the frame", () => {
  test("a frame open is the agent's page in the frame", () => {
    assert.equal(agentInFrame({ screen: "wait", action: { screen: "frame", url: "u" } }), true);
  });
  test("an external window is not", () => {
    assert.equal(agentInFrame({ screen: "wait", action: { screen: "external", url: "u" } }), false);
  });
  test("no other screen is", () => {
    for (const screen of ["loading", "channels", "refused", "failure"]) {
      assert.equal(agentInFrame({ ...initial(), screen }), false);
    }
  });
});

describe("in the product's window: no title of the page's own", () => {
  test("the channels: no title, the channels", async () => {
    const nodes = stand({ parent: product() });
    serve();
    await page();
    assert.equal(seen(nodes).head, false);
    assert.equal(seen(nodes).choose, true);
    assert.equal(globalThis.document.title, "Payment"); // the tab's, not the page's
  });

  test("a choice on its way: no title, the channels off", async () => {
    const nodes = stand({ parent: product() });
    serve(() => new Promise(() => {}));
    await page();
    await press(nodes);
    assert.equal(seen(nodes).head, false);
    const [item] = nodes.get("channels").children;
    assert.equal(item.children[0].disabled, true);
  });

  test("the agent's page in the frame: the frame alone, the whole window", async () => {
    const parent = product();
    const nodes = stand({ parent });
    serve(() => answer(200, FRAME));
    await page();
    await press(nodes);
    assert.deepEqual(seen(nodes), ONLY_THE_FRAME);
    assert.deepEqual(parent.got, []); // no signal: the frame is the page's
  });

  test("the external window: no title, the text of waiting and the button", async () => {
    const parent = product();
    const nodes = stand({ parent });
    serve(() => answer(200, EXTERNAL));
    await page();
    await press(nodes);
    assert.deepEqual(seen(nodes), {
      head: false,
      notice: true,
      choose: false,
      wait: true,
      waitText: "Waiting",
      close: "Close",
      frame: null,
      framed: false,
    });
    assert.equal(parent.got.length, 1);
    assert.equal(parent.got[0][0].type, "velpay.open_external");
  });

  test("already paid: no title, its text", async () => {
    const nodes = stand({ parent: product() });
    serve(null, () => answer(422, { code: "already_paid" }));
    await page();
    assert.equal(seen(nodes).head, false);
    assert.equal(nodes.get("notice").textContent, "Already paid.");
    assert.equal(seen(nodes).notice, true);
  });

  test("a failure of the invoice: no title, the failure", async () => {
    const nodes = stand({ parent: product() });
    serve(null, () => {
      throw new TypeError("Failed to fetch");
    });
    await page();
    assert.equal(seen(nodes).head, false);
    assert.equal(nodes.get("notice").textContent, "Something went wrong.");
  });
});

describe("as a page of its own: the title, but never over the agent's page", () => {
  test("the channels: the title", async () => {
    const nodes = stand();
    serve();
    await page();
    assert.equal(seen(nodes).head, true);
    assert.equal(nodes.get("title").textContent, "Payment");
  });

  test("the agent's page in the frame: the frame alone", async () => {
    const nodes = stand();
    serve(() => answer(200, FRAME));
    await page();
    await press(nodes);
    assert.deepEqual(seen(nodes), ONLY_THE_FRAME);
  });

  test("already paid: the title and its text", async () => {
    const nodes = stand();
    serve(null, () => answer(422, { code: "already_paid" }));
    await page();
    assert.equal(seen(nodes).head, true);
    assert.equal(nodes.get("notice").textContent, "Already paid.");
  });
});

describe("the files: the stand is the page's, the frame takes the window", () => {
  test("the stand holds exactly the ids of index.html", () => {
    const html = readFileSync(new URL("index.html", STATIC), "utf8");
    const ids = [...html.matchAll(/\sid="([^"]+)"/g)].map((match) => match[1]);
    assert.deepEqual([...ids].sort(), [...IDS].sort());
  });

  test("page.css: the frame of .framed fills the window, the page does not scroll", () => {
    const css = readFileSync(new URL("page.css", STATIC), "utf8");
    const rule = (selector) => {
      const at = css.indexOf(`${selector} {`);
      assert.ok(at >= 0, `no rule ${selector}`);
      return css.slice(at, css.indexOf("}", at));
    };
    const frame = rule("html.framed #frame");
    for (const part of ["position: fixed;", "inset: 0;", "width: 100%;", "height: 100%;", "margin: 0;"]) {
      assert.ok(frame.includes(part), `html.framed #frame lacks ${part}`);
    }
    const root = rule("html.framed, html.framed body");
    assert.ok(root.includes("overflow: hidden;"));
    assert.ok(rule("html.framed main").includes("padding: 0;"));
  });
});
