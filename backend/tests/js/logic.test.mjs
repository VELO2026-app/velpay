// The logic of the payment page (app/page_static/logic.js, DM-261), by the
// runner built into Node: node --test tests/js/ -- no package of npm.
// Every expected value is written out.

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  SIGNAL_CLOSE,
  afterPayment,
  agentAddress,
  closeSignal,
  formatAmount,
  initial,
  langFrom,
  next,
  openExternalSignal,
  readInvoice,
  readPayment,
  readTexts,
  refusalText,
  targetOrigin,
  tokenFrom,
} from "../../app/page_static/logic.js";

const HOSTS = ["pay.fake-agent.example", "qr.fake-agent.example"];
const TEXTS = {
  failure: "Something went wrong.",
  "kind.card": "Card",
  "kind.qr": "QR code",
  "code.no_method": "Payments are temporarily unavailable.",
  "code.already_paid": "This invoice is already paid.",
};
const INVOICE = { key: "k-1", amount: 50000, currency: "EUR", minor_unit: 2, status: "open" };
const CHANNELS = [
  { id: "card", kind: "card", charge: 50750, fee: 750 },
  { id: "qr", kind: "qr", charge: 50250, fee: 250 },
];
const OPEN = { invoice: INVOICE, channels: CHANNELS };

function b64url(text) {
  return Buffer.from(text, "utf-8").toString("base64url");
}

function tokenOf(document) {
  return `${b64url(JSON.stringify(document))}.c2lnbmF0dXJl`;
}

describe("the token", () => {
  test("comes from the fragment", () => {
    assert.equal(tokenFrom("#abc.def"), "abc.def");
  });

  test("never from the query", () => {
    assert.equal(tokenFrom("?abc.def"), null);
    assert.equal(tokenFrom("?token=abc.def"), null);
  });

  test("an empty or missing fragment is no token", () => {
    assert.equal(tokenFrom(""), null);
    assert.equal(tokenFrom("#"), null);
    assert.equal(tokenFrom(undefined), null);
  });
});

describe("the language of the texts", () => {
  test("is the invoice's lang", () => {
    assert.equal(langFrom(tokenOf({ v: 1, key: "k", lang: "uk-UA" })), "uk-UA");
  });

  test("a payload in UTF-8 of any letters is read", () => {
    assert.equal(langFrom(tokenOf({ key: "ключ", lang: "uk" })), "uk");
  });

  // DM-278: the form of the invoice's lang (app/invoices.py LANG, LANG_MAX)
  for (const lang of ["uk-a-bcd", "uk-UA-x-a-b-c", "uk-U", "uk-" + "a".repeat(8) + "-b".repeat(12)]) {
    test(`the tag ${lang} of the invoice's form is read`, () => {
      assert.equal(langFrom(tokenOf({ lang })), lang);
    });
  }

  test("a tag longer than 35 is not read", () => {
    assert.equal(langFrom(tokenOf({ lang: "uk-" + "a".repeat(8) + "-b".repeat(13) })), null);
  });

  for (const [name, token] of [
    ["no token", null],
    ["no lang", tokenOf({ v: 1 })],
    ["a lang of another form", tokenOf({ lang: "<script>" })],
    ["a lang not a string", tokenOf({ lang: 7 })],
    ["not base64url", "%%%.sig"],
    ["not JSON", `${b64url("not json")}.sig`],
    ["JSON not an object", `${b64url("null")}.sig`],
    ["not UTF-8", `${Buffer.from([0xff, 0xfe]).toString("base64url")}.sig`],
  ]) {
    test(`${name}: none -- the server's neutral language`, () => {
      assert.equal(langFrom(token), null);
    });
  }
});

describe("an amount", () => {
  test("is cut from the digits, never divided", () => {
    assert.equal(formatAmount(50750, 2, "EUR", "en"), "507.50 EUR");
    assert.equal(formatAmount(5, 2, "EUR", "en"), "0.05 EUR");
    assert.equal(formatAmount(0, 2, "EUR", "en"), "0.00 EUR");
  });

  test("is exact where a division in floating point is not", () => {
    assert.equal(
      formatAmount(9007199254740991, 3, "BHD", "en"),
      "9,007,199,254,740.991 BHD",
    );
  });

  test("takes the decimals of the currency from the server", () => {
    assert.equal(formatAmount(1234567, 0, "JPY", "en"), "1,234,567 JPY");
    assert.equal(formatAmount(1234567, 3, "BHD", "en"), "1,234.567 BHD");
  });

  test("the language gives only the separators", () => {
    assert.equal(formatAmount(123456789, 2, "EUR", "de"), "1.234.567,89 EUR");
    assert.equal(formatAmount(123456789, 2, "EUR", "uk"), "1 234 567,89 EUR");
  });

  test("a tag Intl does not take is English", () => {
    assert.equal(formatAmount(50750, 2, "EUR", null), "507.50 EUR");
  });

  test("an amount not whole is refused, never shown", () => {
    assert.throws(() => formatAmount(10.5, 2, "EUR", "en"), RangeError);
    assert.throws(() => formatAmount(-1, 2, "EUR", "en"), RangeError);
    assert.throws(() => formatAmount(2 ** 53, 2, "EUR", "en"), RangeError);
    assert.throws(() => formatAmount(100, 5, "EUR", "en"), RangeError);
  });
});

describe("the answer of the invoice", () => {
  test("an open invoice is its channels", () => {
    assert.deepEqual(readInvoice(200, OPEN, TEXTS), {
      screen: "channels",
      invoice: INVOICE,
      channels: CHANNELS,
    });
  });

  for (const code of ["no_method", "already_paid", "bad_signature", "expired"]) {
    test(`${code} is a refusal with no channel`, () => {
      assert.deepEqual(readInvoice(422, { code }, TEXTS), { screen: "refused", code });
    });
  }

  for (const [name, status, body] of [
    ["a 5xx", 503, null],
    ["a 200 with no body", 200, null],
    ["no channel", 200, { invoice: INVOICE, channels: [] }],
    ["a kind with no text", 200, { invoice: INVOICE, channels: [{ ...CHANNELS[0], kind: "planted" }] }],
    ["an amount not whole", 200, { invoice: { ...INVOICE, amount: 1.5 }, channels: CHANNELS }],
    ["a charge as a string", 200, { invoice: INVOICE, channels: [{ ...CHANNELS[0], charge: "1" }] }],
    ["no minor_unit", 200, { invoice: { ...INVOICE, minor_unit: undefined }, channels: CHANNELS }],
    ["a 422 with no code", 422, {}],
    ["a 422 with a code of another form", 422, { code: "<b>" }],
  ]) {
    test(`${name} is a failure`, () => {
      assert.deepEqual(readInvoice(status, body, TEXTS), { screen: "failure" });
    });
  }

  test("a refusal's text is the Brand's for its code, else the failure's", () => {
    assert.equal(refusalText(TEXTS, "no_method"), "Payments are temporarily unavailable.");
    assert.equal(refusalText(TEXTS, "planted"), "Something went wrong.");
  });
});

describe("an address of an agent", () => {
  test("is https on a host the server named, exactly", () => {
    assert.equal(agentAddress("https://pay.fake-agent.example/pay/1", HOSTS), true);
    assert.equal(agentAddress("https://qr.fake-agent.example", HOSTS), true);
  });

  for (const url of [
    "https://pay.other-agent.example/pay/1",
    "https://evil.example/pay.fake-agent.example",
    "https://pay.fake-agent.example.evil.example/",
    "https://pay.fake-agent.example:443/",
    "https://user@pay.fake-agent.example/",
    "https://evil.example\\@pay.fake-agent.example/",
    "https://pay.fake-agent.exa\tmple/",
    "http://pay.fake-agent.example/",
    "javascript:alert(1)",
    "",
    null,
  ]) {
    test(`${JSON.stringify(url)} is not`, () => {
      assert.equal(agentAddress(url, HOSTS), false);
    });
  }
});

describe("the answer of the payment", () => {
  const external = { payment: "p-1", action: { kind: "external", params: {}, url: "https://pay.fake-agent.example/pay/1" } };
  const frame = { payment: "p-1", action: { kind: "frame", params: {}, url: "https://pay.fake-agent.example/f" } };

  test("external opens outside, frame here", () => {
    assert.deepEqual(readPayment(200, external, HOSTS), {
      screen: "external",
      url: "https://pay.fake-agent.example/pay/1",
    });
    assert.deepEqual(readPayment(200, frame, HOSTS), {
      screen: "frame",
      url: "https://pay.fake-agent.example/f",
    });
  });

  test("no_method asks for the invoice again, never the old channels", () => {
    assert.deepEqual(readPayment(422, { code: "no_method" }, HOSTS), { screen: "reload" });
  });

  test("agent_unavailable gives the channels again with its text", () => {
    assert.deepEqual(readPayment(422, { code: "agent_unavailable" }, HOSTS), {
      screen: "again",
      code: "agent_unavailable",
    });
  });

  test("any other code is a refusal", () => {
    assert.deepEqual(readPayment(422, { code: "already_paid" }, HOSTS), {
      screen: "refused",
      code: "already_paid",
    });
  });

  for (const [name, body] of [
    ["an embedded widget (DM-262)", { payment: "p-1", action: { kind: "embedded", params: { w: 1 }, url: null } }],
    ["a kind unknown", { payment: "p-1", action: { kind: "popup", params: {}, url: external.action.url } }],
    ["a host not named", { payment: "p-1", action: { kind: "external", params: {}, url: "https://evil.example/" } }],
    ["a frame on a host not named", { payment: "p-1", action: { kind: "frame", params: {}, url: "https://evil.example/" } }],
    ["parameters with an address", { payment: "p-1", action: { ...external.action, params: { a: 1 } } }],
    ["no payment", { action: external.action }],
    ["no action", { payment: "p-1" }],
  ]) {
    test(`${name} is a failure`, () => {
      assert.deepEqual(readPayment(200, body, HOSTS), { screen: "failure" });
    });
  }

  test("a 5xx is a failure", () => {
    assert.deepEqual(readPayment(502, null, HOSTS), { screen: "failure" });
  });
});

describe("the screens", () => {
  const channels = next(initial(), { type: "invoice", result: readInvoice(200, OPEN, TEXTS) });

  test("a choice turns the channels off until the server answers", () => {
    const chosen = next(channels, { type: "choose", channel: CHANNELS[0] });
    assert.equal(chosen.busy, true);
    assert.equal(next(chosen, { type: "choose", channel: CHANNELS[1] }), chosen);
  });

  test("a choice off the screen of the channels changes nothing", () => {
    const refused = next(initial(), { type: "invoice", result: { screen: "refused", code: "expired" } });
    assert.equal(next(refused, { type: "choose", channel: CHANNELS[0] }), refused);
  });

  test("agent_unavailable gives the channels back, on, with its text", () => {
    const chosen = next(channels, { type: "choose", channel: CHANNELS[0] });
    const again = next(chosen, { type: "payment", result: { screen: "again", code: "agent_unavailable" } });
    assert.equal(again.screen, "channels");
    assert.equal(again.busy, false);
    assert.equal(again.notice, "agent_unavailable");
  });

  test("no_method loads the invoice again", () => {
    const chosen = next(channels, { type: "choose", channel: CHANNELS[0] });
    assert.deepEqual(next(chosen, { type: "payment", result: { screen: "reload" } }), {
      screen: "loading",
      busy: false,
      reload: true,
    });
  });

  test("an action waits, the invoice and the channel kept", () => {
    const chosen = next(channels, { type: "choose", channel: CHANNELS[0] });
    const action = { screen: "frame", url: "https://pay.fake-agent.example/f" };
    assert.deepEqual(next(chosen, { type: "payment", result: action }), {
      screen: "wait",
      busy: false,
      invoice: INVOICE,
      chosen: CHANNELS[0],
      action,
    });
  });
});

describe("after the action", () => {
  const wait = (action) => ({ screen: "wait", invoice: INVOICE, chosen: CHANNELS[0], action });
  const external = { screen: "external", url: "https://pay.fake-agent.example/pay/1" };

  test("external with a parent: the signal to open, and nothing else", () => {
    assert.deepEqual(afterPayment(wait(external), true), {
      frame: null,
      navigate: null,
      signals: [
        { type: "velpay.open_external", key: "k-1", url: "https://pay.fake-agent.example/pay/1" },
      ],
    });
  });

  test("external with no parent: the page goes there", () => {
    assert.deepEqual(afterPayment(wait(external), false), {
      frame: null,
      navigate: "https://pay.fake-agent.example/pay/1",
      signals: [],
    });
  });

  test("frame: the agent's page here, no signal", () => {
    const frame = { screen: "frame", url: "https://pay.fake-agent.example/f" };
    assert.deepEqual(afterPayment(wait(frame), true), {
      frame: "https://pay.fake-agent.example/f",
      navigate: null,
      signals: [],
    });
  });

  test("velpay.close is never sent by the page itself", () => {
    for (const action of [external, { screen: "frame", url: external.url }]) {
      for (const parent of [true, false]) {
        const step = afterPayment(wait(action), parent);
        assert.equal(step.signals.some((s) => s.type === SIGNAL_CLOSE), false);
      }
    }
  });
});

describe("the signals of the window", () => {
  test("go only to the product's origin", () => {
    assert.equal(targetOrigin("https://instance.test"), "https://instance.test");
  });

  for (const origin of ["*", "https://instance.test/", "http://instance.test", "", null]) {
    test(`${JSON.stringify(origin)} is no target`, () => {
      assert.throws(() => targetOrigin(origin), RangeError);
    });
  }

  test("say nothing of money", () => {
    assert.deepEqual(closeSignal("k-1"), { type: "velpay.close", key: "k-1" });
    assert.deepEqual(openExternalSignal("k-1", "https://pay.fake-agent.example/p"), {
      type: "velpay.open_external",
      key: "k-1",
      url: "https://pay.fake-agent.example/p",
    });
  });
});

// -- the texts (DM-277) --------------------------------------------------------

describe("readTexts", () => {
  const texts = {
    title: "Payment",
    choose: "Choose",
    total: "Total",
    fee: "Fee",
    pay: "Pay",
    wait: "Waiting",
    close: "Close",
    failure: "Something went wrong.",
  };

  test("the answer of the page's form is taken as it is", () => {
    assert.deepEqual(readTexts(200, { lang: "uk", texts, logo: true }), {
      lang: "uk",
      texts,
      logo: true,
    });
  });

  const wrong = {
    "a status not 200": [503, { lang: "en", texts, logo: false }],
    "a status of 2xx other than 200": [204, { lang: "en", texts, logo: false }],
    "no body (not JSON)": [200, null],
    "a body not an object": [200, "texts"],
    "no lang": [200, { texts, logo: false }],
    "an empty lang": [200, { lang: "", texts, logo: false }],
    "a logo not a boolean": [200, { lang: "en", texts, logo: "no" }],
    "no texts": [200, { lang: "en", logo: false }],
    "texts not an object": [200, { lang: "en", texts: "x", logo: false }],
  };
  for (const [name, [status, body]] of Object.entries(wrong)) {
    test(`${name} is null`, () => {
      assert.equal(readTexts(status, body), null);
    });
  }

  for (const name of Object.keys(texts)) {
    test(`a text "${name}" missing or empty is null`, () => {
      const { [name]: _, ...lacking } = texts;
      assert.equal(readTexts(200, { lang: "en", texts: lacking, logo: false }), null);
      assert.equal(readTexts(200, { lang: "en", texts: { ...texts, [name]: "" }, logo: false }), null);
    });
  }
});
