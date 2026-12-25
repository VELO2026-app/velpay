// The document of a refusal by address (DM-419, refused.js): the Brand's text
// in the language of the token of its address, or the neutral one the document
// holds; in the product's window, with a key to name, a button that signals
// ``velpay.close`` to the product's origin alone, by the press. It asks for
// nothing: the stand-in of its world has no fetch. Every expected value is
// written out.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, test } from "node:test";
import vm from "node:vm";

import { STATIC } from "./stand.mjs";

const SCRIPT = readFileSync(new URL("refused.js", STATIC), "utf8");
const TEXTS = {
  "pt-br": { failure: "Algo deu errado.", close: "Fechar" },
  uk: { failure: "Щось пішло не так.", close: "Закрити" },
};
const PRODUCT = "https://app.instance.test";

const hashOf = (payload) =>
  `#${Buffer.from(typeof payload === "string" ? payload : JSON.stringify(payload)).toString("base64url")}.c2ln`;

function run(hash, { framed = true, texts = TEXTS } = {}) {
  const signals = [];
  const clicks = [];
  const failure = { textContent: "neutral" };
  const button = { textContent: "Close (neutral)", hidden: true, addEventListener: (_, each) => clicks.push(each) };
  const root = { lang: "en" };
  const metas = { "velpay-texts": JSON.stringify(texts), "velpay-product-origin": PRODUCT };
  const window = { location: { hash } };
  window.parent = framed ? { postMessage: (...sent) => signals.push(structuredClone(sent)) } : window;
  const document = {
    documentElement: root,
    getElementById: (id) => ({ failure, close: button })[id],
    querySelector: (selector) => ({ content: metas[/name="([^"]+)"/.exec(selector)[1]] }),
  };
  vm.runInNewContext(SCRIPT, { window, document, atob, TextDecoder, Uint8Array });
  return {
    text: failure.textContent,
    lang: root.lang,
    button: button.hidden ? null : button.textContent,
    signals,
    press: () => clicks.forEach((each) => each()),
  };
}

describe("the language is the token's", () => {
  for (const [lang, text, shown, close] of [
    ["uk", "Щось пішло не так.", "uk", "Закрити"],
    ["UK-ua", "Щось пішло не так.", "uk", "Закрити"],
    ["pt-BR", "Algo deu errado.", "pt-br", "Fechar"],
    ["pt", "neutral", "en", "Close (neutral)"],
    ["de", "neutral", "en", "Close (neutral)"],
    ["constructor", "neutral", "en", "Close (neutral)"],
    [7, "neutral", "en", "Close (neutral)"],
  ]) {
    test(`${lang}`, () => {
      const seen = run(hashOf({ key: "topup-1", lang }));
      assert.deepEqual([seen.text, seen.lang, seen.button], [text, shown, close]);
    });
  }

  test("a Brand of no language: the neutral one", () => {
    assert.equal(run(hashOf({ key: "k", lang: "uk" }), { texts: {} }).text, "neutral");
  });
});

describe("the way out", () => {
  test("a press signals the product's origin, nothing before it", () => {
    const seen = run(hashOf({ key: "topup-1", lang: "uk" }));
    assert.deepEqual(seen.signals, []);
    seen.press();
    assert.deepEqual(seen.signals, [[{ type: "velpay.close", key: "topup-1" }, PRODUCT]]);
  });

  test("an attempt's key names the invoice too", () => {
    const seen = run(hashOf({ payment: "p-1", lang: "uk", key: "topup-1" }));
    seen.press();
    assert.deepEqual(seen.signals, [[{ type: "velpay.close", key: "topup-1" }, PRODUCT]]);
  });

  test("out of the product's window: the text, no button", () => {
    const seen = run(hashOf({ key: "topup-1", lang: "uk" }), { framed: false });
    assert.deepEqual([seen.text, seen.button], ["Щось пішло не так.", null]);
  });

  for (const [name, hash] of [
    ["no token", ""],
    ["not base64", "#%%%"],
    ["not JSON", hashOf("x")],
    ["null", hashOf("null")],
    ["no key", hashOf({ lang: "en" })],
    ["a key not of the form", hashOf({ key: "a b", lang: "en" })],
    ["a key too long", hashOf({ key: "k".repeat(65), lang: "en" })],
  ]) {
    test(`${name}: the text, no button`, () => {
      const seen = run(hash);
      assert.deepEqual([seen.text, seen.button], ["neutral", null]);
    });
  }
});
