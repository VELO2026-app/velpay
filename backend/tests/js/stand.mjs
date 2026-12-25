// The stand-in of the payment page's world, one for every node test of
// page.js (DM-335): the document of app/page_static/index.html -- its nodes
// by id, each keeping its classes, ``disabled`` and its listeners of "click"
// --, the window and the page's run. Before, tests/js/page.test.mjs,
// retry.test.mjs and failure_again.test.mjs each held a copy of it. No
// package of npm: page.js's import "/logic.js" (an absolute path of the
// page's own domain) is resolved to the file by a hook of Node's loader.

import { registerHooks } from "node:module";

export const STATIC = new URL("../../app/page_static/", import.meta.url);

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "/logic.js") {
      return { url: new URL("logic.js", STATIC).href, shortCircuit: true };
    }
    return nextResolve(specifier, context);
  },
});

// The ids of index.html, and those hidden in it.
export const IDS = [
  "head", "logo", "title", "notice", "fallback", "choose", "choose-title",
  "channels", "wait", "wait-text", "frame", "close",
];
export const HIDDEN = new Set(["logo", "choose", "wait", "frame", "close"]);

export const PRODUCT_ORIGIN = "https://app.instance.test";
export const AGENT_HOSTS = "pay.fake-agent.example";

function node(id) {
  const classes = new Set();
  return {
    id,
    hidden: HIDDEN.has(id),
    disabled: false,
    textContent: "",
    className: "",
    classList: {
      add: (name) => classes.add(name),
      remove: (name) => classes.delete(name),
      toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)),
      has: (name) => classes.has(name),
    },
    children: [],
    clicks: [],
    append(...items) { this.children.push(...items); },
    replaceChildren(...items) { this.children = items; },
    addEventListener(type, listener) {
      if (type === "click") {
        this.clicks.push(listener);
      }
    },
  };
}

// The document, the window and their nodes by id. ``missing`` -- ids the
// document does not hold (a step of the page then throws); ``parent`` -- the
// window of the product the page is framed in (none: the page is a page of
// its own, its parent itself); ``hash`` -- the fragment of its address, by
// default a token of no invoice's key. The root keeps its classes: page.js
// marks the screen on it.
export function stand({ missing = [], parent = null, hash = "#e30.c2ln" } = {}) {
  const nodes = new Map();
  for (const id of IDS) {
    if (!missing.includes(id)) {
      nodes.set(id, node(id));
    }
  }
  const metas = {
    "velpay-product-origin": PRODUCT_ORIGIN,
    "velpay-agent-hosts": AGENT_HOSTS,
  };
  const root = node("");
  root.lang = "en";
  globalThis.document = {
    title: "",
    documentElement: root,
    getElementById: (id) => nodes.get(id) ?? null,
    querySelector: (selector) => ({ content: metas[/name="([^"]+)"/.exec(selector)[1]] }),
    createElement: () => node(""),
  };
  const window = { location: { hash, assign() {} }, postMessage() {} };
  window.parent = parent ?? window;
  globalThis.window = window;
  return nodes;
}

// An answer of fetch: ``body`` undefined is a body not JSON.
export function answer(status, body) {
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

// The turns page.js needs: every stand-in answers at once.
export async function settle() {
  for (let turn = 0; turn < 20; turn += 1) {
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
}

let runs = 0;

// page.js evaluated afresh -- a query makes it a new module -- and its
// main() given its turns.
export async function page() {
  runs += 1;
  await import(new URL(`page.js?run=${runs}`, STATIC).href);
  await settle();
}

// What a test leaves behind: nothing.
export function clean() {
  delete globalThis.document;
  delete globalThis.window;
  delete globalThis.fetch;
}
