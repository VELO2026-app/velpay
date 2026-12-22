// Puts the agent's embedded page into the measurement page (DM-368).
//
// docs.stripe.com/js/embedded_checkout/create: createEmbeddedCheckoutPage
// with fetchClientSecret and onComplete; docs.stripe.com/security/guide: the
// default policy of Trusted Types for the scripts this script loads itself.
// ``world`` is the window. ``mount`` ends when the agent was told where to
// put its form, and throws ``script`` if its script did not load.

const SCRIPT = "https://js.stripe.com/endive/stripe.js";
const OWN = /^https:\/\/([a-z0-9-]+\.)?js\.stripe\.com$/;

// Only an address of the agent's own scripts becomes a script; anything else
// -- and any HTML -- stays refused by the browser.
export function scriptUrl(input) {
  try {
    return OWN.test(new URL(input).origin) ? input : null;
  } catch {
    return null; // no address at all
  }
}

function load(world) {
  if (world.trustedTypes) {
    world.trustedTypes.createPolicy("default", { createScriptURL: scriptUrl });
  }
  return new Promise((resolve, reject) => {
    const script = world.document.createElement("script");
    script.addEventListener("load", () => resolve());
    script.addEventListener("error", () => reject(new Error("script")));
    script.src = SCRIPT;
    world.document.head.append(script);
  });
}

export async function mount(world, selector, page, complete) {
  await load(world);
  if (typeof world.Stripe !== "function") {
    throw new Error("script");
  }
  const form = await world.Stripe(page.key).createEmbeddedCheckoutPage({
    fetchClientSecret: async () => page.session,
    onComplete: complete,
  });
  form.mount(selector);
}
