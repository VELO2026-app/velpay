// The measurement page (DM-368): opens the agent's embedded form where the
// payment page lives -- in the product's window -- and tells velpay's log
// what happened. It holds no word of the agent: the form is put in by the
// module the agent's package declares.
//
// The token of the invoice stays what it is on the payment page: the proof
// that the product opened the window. It is sent with a request of a form
// and is never charged here.

import { mount } from "/v1/page/stand/mount.js";

const element = (id) => document.getElementById(id);
const meta = (name) => document.querySelector(`meta[name="${name}"]`).content;

const run = meta("stand-run");
const token = window.location.hash.slice(1);

async function post(path, body) {
  return fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    credentials: "omit",
    cache: "no-store",
    referrerPolicy: "no-referrer",
  });
}

// How many windows the page is inside of: 0 -- a page of its own.
function depth() {
  let found = 0;
  let at = window;
  while (at.parent !== at) {
    at = at.parent;
    found += 1;
  }
  return found;
}

// Whether the windows around let the page ask for a payment of the device;
// null where the browser does not say.
function paymentAllowed() {
  const policy = document.featurePolicy;
  return policy ? policy.allowsFeature("payment") : null;
}

// A line of the log. A failure of the log is told on the screen: a run with
// no line is not a measurement.
async function tell(event) {
  try {
    const response = await post("/v1/page/stand/event", {
      run,
      event,
      width: window.innerWidth,
      height: window.innerHeight,
      depth: depth(),
      payment: paymentAllowed(),
      isolated: window.crossOriginIsolated === true,
    });
    if (response.status !== 204) {
      say(`Журнал не принял событие ${event}: ${response.status}`);
    }
  } catch {
    say(`Журнал не ответил на событие ${event}`);
  }
}

function say(text) {
  element("notice").textContent = text;
}

function size() {
  element("size").textContent = `${window.innerWidth} x ${window.innerHeight}`;
}

async function open(variant) {
  element("start").hidden = true;
  element("again").hidden = false;
  say("");
  let page;
  try {
    const response = await post("/v1/page/stand/session", {
      token,
      run,
      variant,
      country: element("country").value,
    });
    const body = await response.json();
    if (response.status !== 200) {
      say(`Форма не создана: ${body.code}`);
      return;
    }
    page = body.page;
  } catch {
    say("Форма не создана: velpay не ответил");
    return;
  }
  try {
    await mount(window, "#form", page, () => tell("complete"));
  } catch (error) {
    const kind = error instanceof Error && error.message === "script" ? "script" : "form";
    say(`Форма не открылась: ${kind}`);
    await tell(`failed_${kind}`);
    return;
  }
  await tell("mounted");
}

function option(value) {
  const node = document.createElement("option");
  node.value = value;
  node.textContent = value === "" ? "не указана" : value;
  return node;
}

function variantButton(variant) {
  const node = document.createElement("button");
  node.type = "button";
  node.textContent = `Открыть форму: ${variant}`;
  node.addEventListener("click", () => open(variant));
  return node;
}

async function main() {
  size();
  window.addEventListener("resize", size);
  element("country").replaceChildren(...meta("stand-countries").split(",").map(option));
  element("variants").replaceChildren(...meta("stand-variants").split(",").map(variantButton));
  element("again").addEventListener("click", () => window.location.reload());
  element("usual").addEventListener("click", () => {
    window.location.assign(`/?usual${window.location.hash}`);
  });
  say("");
  if (new URLSearchParams(window.location.search).has("returned")) {
    say("Возврат с другого сайта");
    await tell("returned");
    return;
  }
  element("start").hidden = false;
  await tell("opened");
}

main();
