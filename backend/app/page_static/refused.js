// The document of a refusal (DM-419): its address asked too often, so a window
// is not opened -- a text and a way out, in this one answer: another request
// would be refused too, so nothing is imported. The Brand's text in the
// language of the token (or of an attempt's key) in the address; without one
// the neutral text the document holds. In the product's window, with an
// invoice's key to name, a button that signals ``velpay.close`` (contract 3.5)
// to the product's origin alone. The forms are those of logic.js.
"use strict";
{
  const meta = (name) => document.querySelector(`meta[name="${name}"]`).content;
  let found = null;
  try {
    const payload = window.location.hash.slice(1).split(".")[0];
    const binary = atob(payload.replace(/-/g, "+").replace(/_/g, "/"));
    const bytes = Uint8Array.from(binary, (char) => char.charCodeAt(0));
    found = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
  } catch {
    found = null; // no token, or one that cannot be read
  }
  const texts = JSON.parse(meta("velpay-texts"));
  const tag = typeof found?.lang === "string" ? found.lang.toLowerCase() : "";
  const lang = [tag, tag.split("-")[0]].find((name) => Object.hasOwn(texts, name));
  const button = document.getElementById("close");
  if (lang !== undefined) {
    document.documentElement.lang = lang;
    document.getElementById("failure").textContent = texts[lang].failure;
    button.textContent = texts[lang].close;
  }
  const key = found?.key;
  if (window.parent !== window && typeof key === "string" && /^[A-Za-z0-9_-]{1,64}$/.test(key)) {
    button.addEventListener("click", () => {
      window.parent.postMessage({ type: "velpay.close", key }, meta("velpay-product-origin"));
    });
    button.hidden = false;
  }
}
