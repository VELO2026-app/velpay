// The logic of the payment page: pure functions, no DOM (DM-261).
// page.js binds them to the document; backend/tests/js/ tests them with
// the runner built into Node (node --test), no package.
//
// The page shows what velpay's server says and nothing else: the status of
// a payment never comes from the browser; a signal of the window only says
// "open this" or "you may close" -- never anything about money.

export const SIGNAL_CLOSE = "velpay.close";
export const SIGNAL_OPEN_EXTERNAL = "velpay.open_external";

// The form of a language tag and its longest length: LANG and LANG_MAX of
// app/invoices.py, the one place of them -- tests/test_lang.py compares the
// text (DM-278).
const TAG = /^[A-Za-z]{2,3}(-[A-Za-z0-9]{1,8})*$/;
const TAG_MAX = 35;
const KEY = /^[A-Za-z0-9_-]{1,64}$/;
const CURRENCY = /^[A-Z]{3}$/;
const CODE = /^[a-z_]{1,32}$/;
const UNSAFE = /[\s\u0000-\u001f\u007f\\]/;

// -- the token -------------------------------------------------------------

// The token of the fragment of the page's address (contract 3.1), or null
// when there is none: the token is never read from the query.
export function tokenFrom(hash) {
  if (typeof hash !== "string" || hash.length < 2 || hash[0] !== "#") {
    return null;
  }
  return hash.slice(1);
}

function base64url(text) {
  if (!/^[A-Za-z0-9_-]*$/.test(text)) {
    return null;
  }
  const padded = text.replace(/-/g, "+").replace(/_/g, "/");
  const binary = atob(padded + "=".repeat((4 - (padded.length % 4)) % 4));
  return Uint8Array.from(binary, (char) => char.charCodeAt(0));
}

// The payload of a signed text, not checked here -- the server checks the
// signature --, or null when it cannot be read.
function payloadOf(signed) {
  if (typeof signed !== "string") {
    return null;
  }
  try {
    const bytes = base64url(signed.split(".")[0]);
    if (bytes === null) {
      return null;
    }
    const found = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
    return found !== null && typeof found === "object" ? found : null;
  } catch {
    return null; // not base64url of JSON in UTF-8
  }
}

// The language of the page, read from the payload of the token or of an
// attempt's key only to choose the texts. null when it cannot be read: the
// neutral language.
export function langFrom(token) {
  const lang = payloadOf(token)?.lang;
  return typeof lang === "string" && lang.length <= TAG_MAX && TAG.test(lang) ? lang : null;
}

// The invoice's key in the payload of an attempt's key (app/attempt.py): only
// for the signal "you may close", which says nothing about money -- so it is
// there when the server does not answer too. null when it cannot be read.
export function invoiceKeyFrom(attempt) {
  const key = payloadOf(attempt)?.key;
  return typeof key === "string" && KEY.test(key) ? key : null;
}

// -- amounts -----------------------------------------------------------------

function numberFormat(lang, options) {
  try {
    return new Intl.NumberFormat(lang || "en", options);
  } catch {
    return new Intl.NumberFormat("en", options); // a tag Intl does not take
  }
}

// An amount in minor units shown exactly: the whole part and the fraction
// cut from the digits of the integer, never divided; the language gives
// only the separators (Intl, on BigInt). ``minorUnit`` -- the decimals of
// the currency by ISO 4217, from the server.
export function formatAmount(minor, minorUnit, currency, lang) {
  if (!Number.isSafeInteger(minor) || minor < 0) {
    throw new RangeError("an amount is a whole number of minor units");
  }
  if (!Number.isInteger(minorUnit) || minorUnit < 0 || minorUnit > 4) {
    throw new RangeError("minor_unit is 0 to 4");
  }
  const digits = String(minor).padStart(minorUnit + 1, "0");
  const whole = digits.slice(0, digits.length - minorUnit);
  const fraction = digits.slice(digits.length - minorUnit);
  let text = numberFormat(lang, { useGrouping: true }).format(BigInt(whole));
  if (minorUnit > 0) {
    const parts = numberFormat(lang, { minimumFractionDigits: 1 }).formatToParts(1n);
    const decimal = parts.find((part) => part.type === "decimal");
    text += (decimal ? decimal.value : ".") + fraction;
  }
  return `${text} ${currency}`;
}

// -- the answers of the server ---------------------------------------------

function isText(value) {
  return typeof value === "string" && value.length > 0;
}

function isCount(value) {
  return Number.isSafeInteger(value) && value >= 0;
}

// The texts page.js writes whatever the screen: each must be there, a
// string not empty. The texts of a kind and of a code are checked where
// they are used (readInvoice, refusalText).
const TEXTS = ["title", "choose", "total", "fee", "pay", "wait", "close", "failure"];

// The answer of GET /v1/page/texts: {lang, texts, logo}, or null when it
// is not of that form -- a status not 200, a body not JSON or not the
// page's. Null means no text of the Brand: the page shows the neutral
// text of a failure index.html holds (DM-277).
export function readTexts(status, body) {
  if (status !== 200 || body === null || typeof body !== "object") {
    return null;
  }
  const texts = body.texts;
  const sound =
    isText(body.lang) &&
    typeof body.logo === "boolean" &&
    texts !== null &&
    typeof texts === "object" &&
    TEXTS.every((name) => isText(texts[name]));
  return sound ? { lang: body.lang, texts, logo: body.logo } : null;
}

function refusal(body) {
  if (body !== null && typeof body === "object" && typeof body.code === "string" && CODE.test(body.code)) {
    return { screen: "refused", code: body.code };
  }
  return { screen: "failure" };
}

// The answer of POST /v1/page/invoice as a screen: the channels of an open
// invoice, a refusal with its code, or a failure -- an answer not of the
// page's form is a failure, never a guess.
export function readInvoice(status, body, texts) {
  if (status === 422) {
    return refusal(body);
  }
  if (status !== 200 || body === null || typeof body !== "object") {
    return { screen: "failure" };
  }
  const invoice = body.invoice;
  const channels = body.channels;
  const sound =
    invoice !== null &&
    typeof invoice === "object" &&
    isText(invoice.key) &&
    isCount(invoice.amount) &&
    invoice.amount > 0 &&
    typeof invoice.currency === "string" &&
    CURRENCY.test(invoice.currency) &&
    Number.isInteger(invoice.minor_unit) &&
    invoice.minor_unit >= 0 &&
    invoice.minor_unit <= 4 &&
    Array.isArray(channels) &&
    channels.length > 0 &&
    channels.every(
      (channel) =>
        channel !== null &&
        typeof channel === "object" &&
        isText(channel.id) &&
        isText(texts[`kind.${channel.kind}`]) &&
        isCount(channel.charge) &&
        isCount(channel.fee),
    );
  if (!sound) {
    return { screen: "failure" };
  }
  return { screen: "channels", invoice, channels };
}

// An address of an agent's page: https, its netloc exactly one of the
// hosts the server named -- the form the boundary checks (DM-261).
export function agentAddress(url, hosts) {
  if (typeof url !== "string" || UNSAFE.test(url)) {
    return false;
  }
  const found = /^https:\/\/([^/?#]*)/.exec(url);
  return found !== null && hosts.includes(found[1]);
}

function noParams(params) {
  return (
    params === null ||
    params === undefined ||
    (typeof params === "object" && !Array.isArray(params) && Object.keys(params).length === 0)
  );
}

// The refusals of a choice after which the same channels stay on, with the
// text of the code above them: the way to pay is down (agent_unavailable),
// the invoice has as many live attempts as velpay allows
// (too_many_attempts), the attempt of this way is being opened
// (attempt_open). To try again is the person's press of a channel -- the
// server checks everything anew on it (DM-284); the page never asks by
// itself.
const AGAIN = ["agent_unavailable", "too_many_attempts", "attempt_open"];

// The answer of POST /v1/page/payment as the next step: open the agent's
// page outside (external) or here (frame); ask for the invoice again
// (no_method: the channels changed); the channels again with a text
// (AGAIN); a refusal; a failure. ``embedded`` -- the agent's form put up by
// a script, in a document of its own (DM-372, embedded.js): the page only
// goes there, with the key of the attempt (DM-411).
export function readPayment(status, body, hosts) {
  if (status === 422) {
    const found = refusal(body);
    if (found.screen === "refused" && found.code === "no_method") {
      return { screen: "reload" };
    }
    if (found.screen === "refused" && AGAIN.includes(found.code)) {
      return { screen: "again", code: found.code };
    }
    return found;
  }
  if (status !== 200 || body === null || typeof body !== "object") {
    return { screen: "failure" };
  }
  const action = body.action;
  if (!isText(body.payment) || action === null || typeof action !== "object") {
    return { screen: "failure" };
  }
  if (action.kind === "embedded") {
    const params = action.params;
    const sound =
      params !== null &&
      typeof params === "object" &&
      isText(params.attempt) &&
      (action.url === null || action.url === undefined);
    return sound ? { screen: "embedded", attempt: params.attempt } : { screen: "failure" };
  }
  if (
    !(action.kind === "external" || action.kind === "frame") ||
    !agentAddress(action.url, hosts) ||
    !noParams(action.params)
  ) {
    return { screen: "failure" };
  }
  return { screen: action.kind, url: action.url };
}

// The answer of POST /v1/page/attempt: what opens the agent's form, a refusal
// with its code, or a failure.
export function readForm(status, body) {
  if (status === 422) {
    return refusal(body);
  }
  const params = status === 200 && body !== null && typeof body === "object" ? body.params : null;
  const sound =
    params !== null && typeof params === "object" && isText(params.key) && isText(params.session);
  return sound
    ? { screen: "form", key: params.key, session: params.session }
    : { screen: "failure" };
}

// The text of a refusal: the Brand's text of its code, or the text of a
// failure for a code with none.
export function refusalText(texts, code) {
  const text = texts[`code.${code}`];
  return isText(text) ? text : texts.failure;
}

// -- the screens -------------------------------------------------------------

export function initial() {
  return { screen: "loading", busy: false };
}

// The next state of the page. A choice while a choice is on its way changes
// nothing: the channels are off until the server answers (no second
// request); the caller sends a request only when ``busy`` turned on.
//
// A choice that failed -- the network, an answer not 200 nor 422, an answer
// not of the page's form, a 422 with no code of its form -- keeps the
// channels on with the text of a failure above them (``failed``): the page
// does not know what happened, the server does, and the person's press of
// the same channel asks it again -- the live attempt answers with its own
// action or attempt_open, never a second order but for the ceiling named at
// page_payment (DM-286). A failure before the channels are shown stays a
// failure: there are no channels to show.
export function next(state, event) {
  switch (event.type) {
    case "invoice":
      if (event.result.screen === "channels") {
        return {
          screen: "channels",
          busy: false,
          invoice: event.result.invoice,
          channels: event.result.channels,
          notice: null,
          failed: false,
        };
      }
      return { screen: event.result.screen, busy: false, code: event.result.code };
    case "choose":
      if (state.screen !== "channels" || state.busy) {
        return state;
      }
      return { ...state, busy: true, chosen: event.channel };
    case "payment": {
      const result = event.result;
      if (["external", "frame", "embedded"].includes(result.screen)) {
        return {
          screen: "wait",
          busy: false,
          invoice: state.invoice,
          chosen: state.chosen,
          action: result,
        };
      }
      if (result.screen === "reload") {
        return { screen: "loading", busy: false, reload: true };
      }
      if (result.screen === "again") {
        return { ...state, busy: false, notice: result.code, failed: false };
      }
      if (result.screen === "failure") {
        return { ...state, busy: false, notice: null, failed: true };
      }
      return { screen: result.screen, busy: false, code: result.code };
    }
    default:
      return state;
  }
}

// -- the signals of the window (contract 3.5) ------------------------------

// Where a signal goes: only the origin of the product's frontend.
export function targetOrigin(productOrigin) {
  if (typeof productOrigin !== "string" || !/^https:\/\/[^/?#]+$/.test(productOrigin)) {
    throw new RangeError("the origin of the product is https://<host>");
  }
  return productOrigin;
}

export function closeSignal(key) {
  return { type: SIGNAL_CLOSE, key };
}

export function openExternalSignal(key, url) {
  return { type: SIGNAL_OPEN_EXTERNAL, key, url };
}

// Whether the agent's page is open in the page's own frame: then nothing of
// velpay's is shown -- no title, no text of waiting, no button (the owner,
// 2026-12-14; DM-333) -- the frame alone, the whole window. The page has
// no signal that the person left the agent's page (no address to come back
// to is given to the agent, the page asks no status): the agent shows its
// own result in the frame, the product closes its window by the fact.
export function agentInFrame(state) {
  return state.screen === "wait" && state.action.screen === "frame";
}

// What the page does once the server gave an action: a frame shows the
// agent's page here; an external page is opened by the product (a signal
// to the parent) or, with no parent (the page opened as a page), by going
// to it. Never ``velpay.close``: that is the person's press of "close".
export function afterPayment(state, hasParent) {
  const action = state.action;
  if (action.screen === "frame") {
    return { frame: action.url, navigate: null, signals: [] };
  }
  if (!hasParent) {
    return { frame: null, navigate: action.url, signals: [] };
  }
  return {
    frame: null,
    navigate: null,
    signals: [openExternalSignal(state.invoice.key, action.url)],
  };
}

// The document of an embedded form of a channel (app/page_view.py), the key
// of the attempt in the fragment: no log of a server has it.
export function embeddedAddress(channel, attempt) {
  return `/v1/page/embedded/${encodeURIComponent(channel)}#${attempt}`;
}

// Whether an address is of the sources of scripts the server named --
// https://host, https://*.host --: the only ones that become a script.
export function ofSources(address, sources) {
  let found;
  try {
    found = new URL(address);
  } catch {
    return false; // no address at all
  }
  return sources.some((source) => {
    if (source.startsWith("https://*.")) {
      return found.protocol === "https:" && found.port === "" &&
        found.hostname.endsWith(source.slice("https://*".length));
    }
    return found.origin === source;
  });
}
