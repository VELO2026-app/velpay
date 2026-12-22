// The measurement page (DM-368): app/stand_static/stand.js against a fake
// document, with the agent's module replaced; then that module itself --
// found by its file, no name of an agent is written here (par0 10) --
// against a fake window. Every expected value is written out.

import assert from "node:assert/strict";
import { readdirSync, existsSync } from "node:fs";
import { registerHooks } from "node:module";
import { afterEach, describe, test } from "node:test";

import { answer, settle } from "./stand.mjs";

const PAGE = new URL("../../app/stand_static/stand.js", import.meta.url);
const AGENTS = new URL("../../app/agents/", import.meta.url);

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "/v1/page/stand/mount.js") {
      const source = "export const mount = (...given) => globalThis.mounting(...given);";
      return { url: `data:text/javascript,${encodeURIComponent(source)}`, shortCircuit: true };
    }
    return nextResolve(specifier, context);
  },
});

function node() {
  const listeners = {};
  return {
    hidden: false,
    textContent: "",
    value: "",
    children: [],
    append(...items) { this.children.push(...items); },
    replaceChildren(...items) { this.children = items; },
    addEventListener: (type, listener) => { listeners[type] = listener; },
    fire: (type) => listeners[type](),
  };
}

let runs = 0;

// The page evaluated in a window two frames deep; what it asked for, by path.
async function page({ search = "", session = null, events = 204, mounting } = {}) {
  const nodes = Object.fromEntries(
    ["run", "size", "again", "notice", "start", "country", "variants", "usual", "form"]
      .map((id) => [id, node()]),
  );
  nodes.start.hidden = true;
  nodes.again.hidden = true;
  const metas = { "stand-run": "ABCDE", "stand-variants": "stay,leave", "stand-countries": ",AA" };
  const went = [];
  const top = {};
  top.parent = top;
  globalThis.window = {
    parent: { parent: top },
    location: {
      hash: "#e30.c2ln",
      search,
      assign: (url) => went.push(url),
      reload: () => went.push("reload"),
    },
    innerWidth: 320,
    innerHeight: 568,
    crossOriginIsolated: false,
    addEventListener() {},
  };
  globalThis.document = {
    getElementById: (id) => nodes[id],
    querySelector: (selector) => ({ content: metas[/name="([^"]+)"/.exec(selector)[1]] }),
    createElement: node,
    featurePolicy: { allowsFeature: (name) => name !== "payment" },
  };
  const asked = [];
  globalThis.fetch = async (path, options) => {
    asked.push([path, JSON.parse(options.body)]);
    if (path === "/v1/page/stand/event") {
      return answer(events);
    }
    assert.equal(path, "/v1/page/stand/session");
    if (session === null) {
      throw new TypeError("the network");
    }
    return session;
  };
  globalThis.mounting = mounting ?? (async () => {});
  runs += 1;
  await import(new URL(`${PAGE.href}?run=${runs}`));
  await settle();
  return { nodes, asked, went };
}

afterEach(() => {
  for (const name of ["window", "document", "fetch", "mounting"]) {
    delete globalThis[name];
  }
});

const event = (name) => ["/v1/page/stand/event", {
  run: "ABCDE", event: name, width: 320, height: 568, depth: 2, payment: false, isolated: false,
}];

describe("the measurement page", () => {
  test("starts with its choices and says it opened", async () => {
    const { nodes, asked } = await page();
    assert.equal(nodes.start.hidden, false);
    assert.equal(nodes.notice.textContent, "");
    assert.equal(nodes.size.textContent, "320 x 568");
    assert.deepEqual(nodes.country.children.map((o) => [o.value, o.textContent]), [["", "не указана"], ["AA", "AA"]]);
    assert.deepEqual(nodes.variants.children.map((b) => b.textContent), ["Открыть форму: stay", "Открыть форму: leave"]);
    assert.deepEqual(asked, [event("opened")]);
  });

  test("opens the form with the token, the variant and the country chosen", async () => {
    const mounted = [];
    const { nodes, asked } = await page({
      session: answer(200, { page: { key: "k", session: "s" } }),
      mounting: async (world, selector, given, complete) => { mounted.push([selector, given, complete]); },
    });
    nodes.country.value = "AA";
    nodes.variants.children[1].fire("click");
    await settle();
    assert.equal(nodes.start.hidden, true);
    assert.equal(nodes.again.hidden, false);
    assert.deepEqual(asked.slice(1), [
      ["/v1/page/stand/session", { token: "e30.c2ln", run: "ABCDE", variant: "leave", country: "AA" }],
      event("mounted"),
    ]);
    assert.deepEqual(mounted.map(([selector, given]) => [selector, given]), [["#form", { key: "k", session: "s" }]]);
    mounted[0][2]();
    await settle();
    assert.deepEqual(asked.at(-1), event("complete"));
  });

  for (const [name, session, text] of [
    ["a refusal", answer(422, { code: "stand_limit" }), "Форма не создана: stand_limit"],
    ["no answer", null, "Форма не создана: velpay не ответил"],
  ]) {
    test(`${name} is on the screen, the form is not tried`, async () => {
      const { nodes } = await page({ session, mounting: () => assert.fail("not planned") });
      nodes.variants.children[0].fire("click");
      await settle();
      assert.equal(nodes.notice.textContent, text);
      assert.equal(nodes.again.hidden, false);
    });
  }

  for (const [message, kind] of [["script", "script"], ["anything", "form"]]) {
    test(`a form that did not open is a code: ${kind}`, async () => {
      const { nodes, asked } = await page({
        session: answer(200, { page: {} }),
        mounting: async () => { throw new Error(message); },
      });
      nodes.variants.children[0].fire("click");
      await settle();
      assert.equal(nodes.notice.textContent, `Форма не открылась: ${kind}`);
      assert.deepEqual(asked.at(-1), event(`failed_${kind}`));
    });
  }

  test("goes to the payment page with the token, and starts again", async () => {
    const { nodes, went } = await page();
    nodes.usual.fire("click");
    nodes.again.fire("click");
    assert.deepEqual(went, ["/?usual#e30.c2ln", "reload"]);
  });

  test("a return from another site is told, no form is offered", async () => {
    const { nodes, asked } = await page({ search: "?returned" });
    assert.equal(nodes.start.hidden, true);
    assert.equal(nodes.notice.textContent, "Возврат с другого сайта");
    assert.deepEqual(asked, [event("returned")]);
  });

  test("a log that does not take an event is told on the screen", async () => {
    const { nodes } = await page({ events: 422 });
    assert.equal(nodes.notice.textContent, "Журнал не принял событие opened: 422");
  });
});

// -- the agent's module -------------------------------------------------------

const found = readdirSync(AGENTS)
  .map((name) => new URL(`${name}/mount.js`, AGENTS))
  .filter((url) => existsSync(url));

// A window whose document loads a script at once (or fails to), and which
// has every global of the agent's -- the names it reads are its own.
function world({ loads = true, has = true, trusted = true } = {}) {
  const seen = { policies: [], scripts: [], opened: [], put: [] };
  const agent = (key) => new Proxy({}, {
    get: (_, method) => async (options) => {
      seen.opened.push([key, method, options]);
      return { mount: (selector) => seen.put.push(selector) };
    },
  });
  const known = {
    trustedTypes: trusted
      ? { createPolicy: (name, rules) => seen.policies.push([name, rules]) }
      : undefined,
    document: {
      createElement: (tag) => ({ tag, on: {}, addEventListener(type, listener) { this.on[type] = listener; } }),
      head: {
        append(script) {
          seen.scripts.push([script.tag, script.src, seen.policies.length]);
          script.on[loads ? "load" : "error"]();
        },
      },
    },
  };
  const window = new Proxy(known, {
    get: (target, name) => (name in target ? target[name] : has ? agent : undefined),
  });
  return { window, seen };
}

describe("the module of the agent measured", () => {
  test("there is one", () => {
    assert.equal(found.length, 1);
  });

  test("loads the agent's script under its policy and puts the form in", async () => {
    const { mount } = await import(found[0]);
    const { window, seen } = world();
    let completed = 0;
    await mount(window, "#form", { key: "public", session: "one" }, () => { completed += 1; });
    assert.deepEqual(seen.policies.map(([name, rules]) => [name, Object.keys(rules)]), [["default", ["createScriptURL"]]]);
    assert.equal(seen.scripts.length, 1);
    const [tag, src, policies] = seen.scripts[0];
    assert.equal(tag, "script");
    assert.equal(policies, 1, "the policy is there before the script");
    assert.equal(seen.policies[0][1].createScriptURL(src), src);
    assert.equal(seen.opened.length, 1);
    const [key, , options] = seen.opened[0];
    assert.equal(key, "public");
    const [ask, done] = Object.values(options);
    assert.equal(await ask(), "one");
    done();
    assert.equal(completed, 1);
    assert.deepEqual(seen.put, ["#form"]);
  });

  test("the policy takes the agent's own https scripts alone", async () => {
    const { scriptUrl } = await import(found[0]);
    const { window, seen } = world();
    const { mount } = await import(found[0]);
    await mount(window, "#form", {}, () => {});
    const own = new URL(seen.scripts[0][1]);
    assert.equal(scriptUrl(own.href), own.href);
    assert.equal(scriptUrl(`https://b.${own.host}/x.js`), `https://b.${own.host}/x.js`);
    for (const other of [
      `http://${own.host}/x.js`,
      `https://${own.host}.evil.example/x.js`,
      `https://evil.example/${own.host}`,
      `https://${own.host}:8443/x.js`,
      "data:text/javascript,1",
      "x.js",
      "",
    ]) {
      assert.equal(scriptUrl(other), null, other);
    }
  });

  test("a script that did not load, or left nothing, is the code script", async () => {
    const { mount } = await import(found[0]);
    for (const given of [{ loads: false }, { has: false }]) {
      const { window, seen } = world(given);
      await assert.rejects(mount(window, "#form", {}, () => {}), { message: "script" });
      assert.deepEqual(seen.put, []);
    }
  });

  test("a browser with no Trusted Types opens the form all the same", async () => {
    const { mount } = await import(found[0]);
    const { window, seen } = world({ trusted: false });
    await mount(window, "#form", {}, () => {});
    assert.deepEqual(seen.put, ["#form"]);
  });
});
