// The document of an agent's embedded form (DM-372): puts the form up by the
// agent's own script, in a document whose policy lets that script in.
//
// The page (page.js) gives this document its place in the window once the
// server said the way to pay is ``embedded``, with the token in the fragment.
// The fragment is taken off the address before anything else is done: the
// agent's script runs in this document, and the invoice's token is not its
// to read. The action is asked for again -- the same live attempt answers
// with the same one, no second order -- so neither the key nor the session
// is ever in an address.
//
// The agent's names are data (``meta``, app/page_view.py); what is done with
// them is here. The form gets nothing to call back: what the browser says of
// the payment changes nothing (TZ 5.7); the agent shows its own result, the
// product closes its window by the fact.

import {
  langFrom,
  ofSources,
  readPayment,
  readTexts,
  refusalText,
  tokenFrom,
} from "/logic.js";

const element = (id) => document.getElementById(id);
const meta = (name) => document.querySelector(`meta[name="${name}"]`).content;

// The code of the one failure this document has of its own: the agent's
// script did not come, or gave no form.
const SCRIPT_FAILED = "agent_script";

const token = tokenFrom(window.location.hash);
window.history.replaceState(null, "", window.location.pathname);

let texts = null;

function say(text, kind, code = "") {
  const node = element("notice");
  node.textContent = text;
  node.className = kind;
  element("code").textContent = code;
}

// Never a blank page (DM-277): with the texts, the Brand's; without them, the
// neutral text the document holds, at once.
function fail(code = "") {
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
  const query = new URLSearchParams({ lang: langFrom(token) ?? "" });
  const response = await fetch(`/v1/page/texts?${query}`, { credentials: "omit", cache: "no-store" });
  return readTexts(response.status, await json(response));
}

async function askAction(channel) {
  const response = await fetch("/v1/page/payment", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token, channel }),
    credentials: "omit",
    cache: "no-store",
    referrerPolicy: "no-referrer",
  });
  return readPayment(response.status, await json(response), []);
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

async function putUp(action) {
  await loadScript(meta("velpay-script"), meta("velpay-scripts").split(" "));
  const agent = window[meta("velpay-start")](action.key);
  const form = await agent[meta("velpay-create")]({
    [meta("velpay-option")]: async () => action.session,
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
  if (token === null) {
    say(refusalText(texts, "bad_signature"), "refused");
    return;
  }
  if (channel === "") {
    fail(); // the channel has no embedded form: the profile changed
    return;
  }
  say(texts.wait, "");
  const action = await askAction(channel);
  const code = action.screen === "reload" ? "no_method" : action.code;
  if (code !== undefined) {
    say(refusalText(texts, code), "refused");
    return;
  }
  if (action.screen !== "embedded") {
    fail();
    return;
  }
  try {
    await putUp(action);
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
