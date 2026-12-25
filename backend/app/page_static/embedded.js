// The document of an agent's embedded form (DM-372): puts the form up by the
// agent's own script, in a document whose policy lets that script in.
//
// The page (page.js) gives this document its place in the window once the
// server said the way to pay is ``embedded``, with the key of the attempt in
// the fragment (app/attempt.py, DM-411). The key stays in the address: the
// document loaded again -- its frame reloaded, "back", a tab restored --
// shows the same form of the same attempt, no second order.
//
// The agent's script runs in this document and can read all of it: the
// address, its history, the browser's timings, the storage. So the invoice's
// token never comes here -- not to be taken away, but not given: this
// document gets no token, stores nothing, and the page takes the token off
// its own address before it goes here, for a browser tells a document where
// its window came from. A second window of payment in the same tab is a
// neighbour of this origin: its token is kept from here by a header of the
// page, where the browser knows it, and by contract 3.1, where it does not
// (ISOLATION in app/page_view.py, the ceiling named there). The key gives the
// script the form it has already, while the attempt lives, and the invoice's
// key, which proves nothing.
//
// With no form to show there is a text and, in the product's window, a button
// that signals ``velpay.close`` (contract 3.5) to the product's origin alone:
// the person is never stuck here. Without a key there is nothing to name in
// the signal: the text alone, the product's window has its own button.
//
// The agent's names are data (``meta``, app/page_view.py); what is done with
// them is here. The form gets nothing to call back: what the browser says of
// the payment changes nothing (TZ 5.7); the agent shows its own result, the
// product closes its window by the fact.

import {
  closeSignal,
  invoiceKeyFrom,
  langFrom,
  ofSources,
  readForm,
  readTexts,
  refusalText,
  targetOrigin,
  tokenFrom,
} from "/logic.js";

const element = (id) => document.getElementById(id);
const meta = (name) => document.querySelector(`meta[name="${name}"]`).content;

// The code of the one failure this document has of its own: the agent's
// script did not come, or gave no form.
const SCRIPT_FAILED = "agent_script";

const attempt = tokenFrom(window.location.hash);
const invoice = invoiceKeyFrom(attempt);

let texts = null;

function say(text, kind, code = "") {
  const node = element("notice");
  node.textContent = text;
  node.className = kind;
  element("code").textContent = code;
}

// The way out of a dead end: in the product's window, with a key to name. Its
// name is the Brand's, or without the texts the neutral one of the document.
function wayOut() {
  if (window.parent === window || invoice === null) {
    return;
  }
  const button = element("close");
  if (texts !== null) {
    button.textContent = texts.close;
  }
  button.addEventListener("click", () => {
    window.parent.postMessage(closeSignal(invoice), targetOrigin(meta("velpay-product-origin")));
  });
  button.hidden = false;
}

// A code of the server: the key itself refused leaves nothing to name.
function refuse(code) {
  say(refusalText(texts, code), "refused");
  if (code !== "bad_signature") {
    wayOut();
  }
}

// Never a blank page (DM-277): with the texts, the Brand's; without them, the
// neutral text the document holds, at once.
function fail(code = "") {
  wayOut();
  if (texts !== null) {
    say(texts.failure, "failure", code);
    return;
  }
  const fallback = element("fallback");
  fallback.hidden = false;
  fallback.classList.add("now");
}

async function json(response) {
  try {
    return await response.json();
  } catch {
    return null; // a body not JSON: the answer is not of the page's form
  }
}

async function loadTexts() {
  const query = new URLSearchParams({ lang: langFrom(attempt) ?? "" });
  const response = await fetch(`/v1/page/texts?${query}`, { credentials: "omit", cache: "no-store" });
  return readTexts(response.status, await json(response));
}

async function askForm(channel) {
  const response = await fetch("/v1/page/attempt", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ attempt, channel }),
    credentials: "omit",
    cache: "no-store",
    referrerPolicy: "no-referrer",
  });
  return readForm(response.status, await json(response));
}

// The agent's script. Trusted Types are required here as on the page: only an
// address of the agent's own scripts -- the first and those it loads itself
// -- becomes one, and no text ever becomes HTML.
function loadScript(address, sources) {
  if (window.trustedTypes) {
    window.trustedTypes.createPolicy("default", {
      createScriptURL: (input) => (ofSources(input, sources) ? input : null),
    });
  }
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.addEventListener("load", () => resolve());
    script.addEventListener("error", () => reject(new Error("script")));
    script.src = address;
    document.head.append(script);
  });
}

async function putUp(found) {
  await loadScript(meta("velpay-script"), meta("velpay-scripts").split(" "));
  const agent = window[meta("velpay-start")](found.key);
  const form = await agent[meta("velpay-create")]({
    [meta("velpay-option")]: async () => found.session,
  });
  form.mount("#form");
}

async function run() {
  element("fallback").hidden = true;
  const found = await loadTexts();
  if (found === null) {
    fail();
    return;
  }
  texts = found.texts;
  document.documentElement.lang = found.lang;
  document.title = texts.title;
  const channel = meta("velpay-channel");
  if (attempt === null) {
    refuse("bad_signature");
    return;
  }
  if (channel === "") {
    fail(); // the channel has no embedded form: the profile changed
    return;
  }
  say(texts.wait, "");
  const form = await askForm(channel);
  if (form.screen === "refused") {
    refuse(form.code);
    return;
  }
  if (form.screen !== "form") {
    fail();
    return;
  }
  try {
    await putUp(form);
  } catch {
    fail(SCRIPT_FAILED);
    return;
  }
  document.documentElement.classList.add("embedded");
  element("notice").hidden = true;
}

async function main() {
  try {
    await run();
  } catch {
    fail(); // the network, or any step of the page
  }
}

main();
