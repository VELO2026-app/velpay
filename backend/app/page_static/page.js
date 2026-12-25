// The payment page: binds logic.js to the document (DM-261). Text only --
// textContent, never HTML; no listener of messages: the page reads nothing
// a frame or a window sends.
//
// In the product's window (its parent is not itself: embedding is allowed in
// the product's origin and in the instance's extra ones the product is framed
// in, contract 3.4) the page shows no title of its own, in no state -- the
// window has the product's. A signal goes to the product's origin alone. While
// the agent's page is open in the page's frame, nothing of the page's is shown
// anywhere: the frame takes the whole window, and the agent's page scrolls in
// it (DM-333).
//
// No screen is a dead end in the product's window (DM-419; TZ 5.3): a refusal
// and a failure have a button that signals ``velpay.close``, as the document of
// an embedded form has (DM-411). A token refused, or none, leaves nothing to
// name in the signal: the text alone, the product's window has its own button.
// An answer over velpay's bound of requests (429) is a failure as any other;
// its Retry-After is not read, the page never asks again by itself (DM-284).

import {
  afterPayment,
  agentInFrame,
  closeSignal,
  embeddedAddress,
  formatAmount,
  initial,
  invoiceKeyFrom,
  langFrom,
  next,
  readInvoice,
  readPayment,
  readTexts,
  refusalText,
  targetOrigin,
  tokenFrom,
} from "/logic.js";

const element = (id) => document.getElementById(id);
const meta = (name) => document.querySelector(`meta[name="${name}"]`).content;

const productOrigin = targetOrigin(meta("velpay-product-origin"));
const hosts = meta("velpay-agent-hosts").split(" ").filter((host) => host !== "");
const token = tokenFrom(window.location.hash);
const inProduct = window.parent !== window;
const lang = langFrom(token);
const invoiceKey = invoiceKeyFrom(token);

let texts = null;
let state = initial();

async function post(path, body) {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    credentials: "omit",
    cache: "no-store",
    referrerPolicy: "no-referrer",
  });
  let found = null;
  try {
    found = await response.json();
  } catch {
    found = null; // a body not JSON: the answer is not of the page's form
  }
  return [response.status, found];
}

function show(id, visible) {
  element(id).hidden = !visible;
}

function say(text, kind) {
  const node = element("notice");
  node.textContent = text;
  node.className = kind;
}

// The way out of a screen with nothing to choose, by the Brand's name, or
// without the texts by the neutral one of the document.
function wayOut(code) {
  show("close", inProduct && invoiceKey !== null && code !== "bad_signature");
  if (texts !== null) {
    element("close").textContent = texts.close;
  }
}

function channelButton(channel) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "channel";
  const invoice = state.invoice;
  const parts = [
    ["kind", texts[`kind.${channel.kind}`]],
    ["pay", texts.pay],
    ["total", `${texts.total}: ${formatAmount(channel.charge, invoice.minor_unit, invoice.currency, lang)}`],
    ["fee", `${texts.fee}: ${formatAmount(channel.fee, invoice.minor_unit, invoice.currency, lang)}`],
  ];
  for (const [name, text] of parts) {
    const span = document.createElement("span");
    span.className = name;
    span.textContent = text;
    button.append(span);
  }
  button.disabled = state.busy;
  button.addEventListener("click", () => choose(channel));
  return button;
}

function render() {
  const framed = agentInFrame(state);
  show("head", !inProduct && !framed);
  show("notice", !framed);
  document.documentElement.classList.toggle("framed", framed);
  show("choose", state.screen === "channels");
  show("wait", state.screen === "wait");
  show("close", false);
  if (state.screen === "loading") {
    say("", "");
  } else if (state.screen === "channels") {
    if (state.failed) {
      say(texts.failure, "failure");
    } else {
      say(state.notice ? refusalText(texts, state.notice) : "", state.notice ? "refused" : "");
    }
    element("choose-title").textContent = texts.choose;
    element("channels").replaceChildren(
      ...state.channels.map((channel) => {
        const item = document.createElement("li");
        item.append(channelButton(channel));
        return item;
      }),
    );
  } else if (state.screen === "wait") {
    say("", "");
    show("wait-text", !framed);
    show("close", !framed);
    element("wait-text").textContent = framed ? "" : texts.wait;
    element("close").textContent = framed ? "" : texts.close;
  } else if (state.screen === "refused") {
    say(refusalText(texts, state.code), "refused");
    wayOut(state.code);
  } else {
    say(texts.failure, "failure");
    wayOut();
  }
}

function signal(data) {
  window.parent.postMessage(data, productOrigin);
}

function act() {
  if (state.action.screen === "embedded") {
    // The form of this agent is in a document of its own, under a policy of
    // its own (DM-372), in this same window: nothing to come back to here. The
    // token is off this address first: the browser tells the next document
    // where its window came from (navigation.activation.from), and the agent's
    // script runs there (DM-411).
    window.history.replaceState(null, "", window.location.pathname);
    window.location.replace(embeddedAddress(state.chosen.id, state.action.attempt));
    return;
  }
  const step = afterPayment(state, inProduct);
  for (const data of step.signals) {
    signal(data);
  }
  if (step.frame !== null) {
    const frame = element("frame");
    frame.title = texts[`kind.${state.chosen.kind}`];
    frame.src = step.frame;
    frame.hidden = false;
  }
  if (step.navigate !== null) {
    window.location.assign(step.navigate);
  }
}

async function loadInvoice() {
  const [status, body] = await post("/v1/page/invoice", { token });
  state = next(state, { type: "invoice", result: readInvoice(status, body, texts) });
  render();
}

async function choose(channel) {
  const chosen = next(state, { type: "choose", channel });
  if (chosen === state) {
    return; // a choice on its way: no second request
  }
  state = chosen;
  render();
  let result;
  try {
    const [status, body] = await post("/v1/page/payment", { token, channel: channel.id });
    result = readPayment(status, body, hosts);
  } catch {
    result = { screen: "failure" }; // the network: the channels again, its text
  }
  state = next(state, { type: "payment", result });
  render();
  if (state.screen === "wait") {
    act();
  } else if (state.reload) {
    await start();
  }
}

async function start() {
  if (token === null) {
    state = next(state, { type: "invoice", result: { screen: "refused", code: "bad_signature" } });
    render();
    return;
  }
  try {
    await loadInvoice();
  } catch {
    state = next(state, { type: "invoice", result: { screen: "failure" } });
    render();
  }
}

// Never a blank page (DM-277): with the texts, their failure in the
// notice; without them, the neutral text index.html holds, at once.
function fail() {
  show("choose", false);
  show("wait", false);
  if (texts !== null) {
    say(texts.failure, "failure");
  } else {
    const fallback = element("fallback");
    fallback.hidden = false;
    fallback.classList.add("now");
  }
  wayOut();
}

async function loadTexts() {
  const query = new URLSearchParams({ lang: lang ?? "" });
  const response = await fetch(`/v1/page/texts?${query}`, { credentials: "omit", cache: "no-store" });
  let body = null;
  try {
    body = await response.json();
  } catch {
    body = null; // a body not JSON: not the page's form
  }
  return readTexts(response.status, body);
}

// The script runs: the neutral text of a failure is its to show (fail()),
// not the delay of page.css -- hidden first, before anything is awaited, so
// a page that loads slowly never shows a failure it has not had (DM-281).
async function run() {
  element("fallback").hidden = true;
  element("close").addEventListener("click", () => {
    signal(closeSignal(state.invoice?.key ?? invoiceKey));
  });
  show("head", !inProduct);
  const found = await loadTexts();
  if (found === null) {
    fail();
    return;
  }
  texts = found.texts;
  document.documentElement.lang = found.lang;
  document.title = texts.title;
  element("title").textContent = texts.title;
  if (found.logo === true) {
    const logo = element("logo");
    logo.src = "/brand/logo.svg";
    logo.hidden = false;
  }
  await start();
}

async function main() {
  try {
    await run();
  } catch {
    fail(); // the network, or any step of the page
  }
}

main();
