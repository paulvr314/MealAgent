"use strict";

// Runs on saveonfoods.com. Reads products and clicks "Add to cart".
//
// The site's internals aren't documented, so this relies on what shoppers see:
// product links that end in -id-<code>, prices, and button labels. It never
// touches checkout, payment or bot checks: it reports those and stops.

(() => {
  const ID = /\/product\/[^?#]*-id-(\d+)/;
  const PRICE = /\$\s?\d+(?:\.\d\d)?/;
  const CHECKOUT = /check\s?out|place order|pay/i;

  const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
  const squash = (text) => (text || "").replace(/\s+/g, " ").trim();
  const label = (el) => squash(el.getAttribute("aria-label") || el.innerText || el.title);
  const visible = (el) => {
    const box = el.getBoundingClientRect();
    return box.width > 0 && box.height > 0 && getComputedStyle(el).visibility !== "hidden";
  };
  const all = (selector, root = document) => [...root.querySelectorAll(selector)].filter(visible);
  const buttons = (root) => all("button, [role=button]", root).filter((b) => !CHECKOUT.test(label(b)));

  async function until(test, ms, every = 250) {
    const deadline = Date.now() + ms;
    for (;;) {
      const value = test();
      if (value || Date.now() > deadline) return value;
      await sleep(every);
    }
  }

  const linkId = (a) => (a.pathname.match(ID) || [])[1];
  const idsIn = (el) => new Set([...el.querySelectorAll('a[href*="-id-"]')].map(linkId).filter(Boolean));

  // Products on the page: id -> the element holding that product and no other.
  function cards() {
    const found = new Map();
    for (const a of all('a[href*="/product/"]')) {
      const id = linkId(a);
      if (!id || found.has(id)) continue;
      let card = a;
      while (card.parentElement && card.parentElement !== document.body &&
             card.parentElement.tagName !== "MAIN" && idsIn(card.parentElement).size === 1) {
        card = card.parentElement;
        // The smallest box with a price and a button is the product tile.
        if (PRICE.test(card.innerText) && buttons(card).length) break;
      }
      if (PRICE.test(card.innerText)) found.set(id, card);
    }
    return found;
  }

  function currentPrice(text) {
    // Skip "$2.08/100g" and "was $22.49".
    for (const m of text.matchAll(/\$\s?(\d+(?:\.\d\d)?)/g)) {
      const after = text.slice(m.index + m[0].length, m.index + m[0].length + 8);
      const before = text.slice(Math.max(0, m.index - 14), m.index);
      if (/^\s*(\/|per\b)/i.test(after) || /(was|reg\w*|save|original\w*)\W*(price)?\W*$/i.test(before)) continue;
      return Number(m[1]);
    }
    return null;
  }

  function describeCard(id, card) {
    const text = squash(card.innerText);
    const names = [...card.querySelectorAll("a")].filter((a) => linkId(a) === id)
      .map((a) => squash(a.innerText) || squash(a.getAttribute("aria-label")));
    const image = card.querySelector("img[alt]");
    const name = names.sort((a, b) => b.length - a.length)[0] || (image && image.alt) || text.slice(0, 80);
    return { id, name, text: text.slice(0, 300), price: currentPrice(text),
             available: !/out of stock|unavailable|sold out/i.test(text) };
  }

  // ---- cart controls inside one card ----

  const addButton = (card) =>
    buttons(card).find((b) => /\badd\b.*\bcart\b/i.test(label(b))) ||
    buttons(card).find((b) => /^add\b/i.test(label(b)) && !/list|favou?rite|note|one|another|more/i.test(label(b)));

  const plusButton = (card) =>
    buttons(card).find((b) => /increase|increment|^\+$|^plus$|add (one|another|more)/i.test(label(b)));

  // How many the card says are in the cart: { n, text }, or null if unclear.
  function inCart(card) {
    if (!plusButton(card)) return addButton(card) ? { n: 0, text: "0" } : null;
    // Some shops show a counter before anything is added.
    if (buttons(card).some((b) => /\badd\b.*\bcart\b/i.test(label(b)) && !/another|more|one/i.test(label(b)))) {
      return { n: 0, text: "0" };
    }
    const field = all("input, [role=spinbutton], select", card)
      .map((el) => el.value ?? el.getAttribute("aria-valuetext") ?? el.getAttribute("aria-valuenow") ?? el.innerText)
      .find((v) => /\d/.test(v || ""));
    const text = field || (squash(card.innerText).match(/(\d+(?:\.\d+)?)\s*(?:\w+\s+)?in (?:your )?cart/i) || [])[1] ||
      all("span, div, p", card).map((el) => squash(el.innerText)).find((t) => /^\d+(\.\d+)?(\s?(kg|g|lb|ea))?$/i.test(t));
    return text ? { n: parseFloat(text), text: squash(text) } : null;
  }

  // ---- things only a person should deal with ----

  function humanNeeded() {
    if (/just a moment|attention required|verify you are human/i.test(document.title) ||
        document.querySelector("#challenge-form, #challenge-running, #challenge-stage")) {
      return "Save-On-Foods wants to check you're human. Complete the check in its window, then continue.";
    }
    return null;
  }

  function dialogText() {
    const box = all("[role=dialog], [role=alertdialog], [aria-modal=true], dialog[open]")
      .find((d) => d.getBoundingClientRect().width > 200 && !/cookie/i.test(d.innerText.slice(0, 300)));
    return box ? squash(box.innerText).slice(0, 160) : null;
  }

  // Structure only, from product tiles and the search box: not the page header,
  // which can show your name.
  function describe() {
    const links = all('a[href*="product"]').slice(0, 2);
    const tiles = [...cards().values()].slice(0, 2);
    const samples = tiles.length ? tiles
      : links.map((a) => a.closest("li, article") || a.parentElement.parentElement || a);
    return {
      path: location.pathname,
      headings: all("h1").map((e) => squash(e.innerText).slice(0, 100)),
      dialog: dialogText(),
      inputs: all("input").slice(0, 8).map((i) =>
        ({ type: i.type, name: i.name, placeholder: i.placeholder, label: i.getAttribute("aria-label") })),
      products: cards().size,
      samples: samples.map((el) => el.outerHTML.slice(0, 6000)),
    };
  }

  const stuck = (error) => {
    const dialog = dialogText();
    return dialog
      ? { needs: `Save-On-Foods is asking: “${dialog}”. Deal with it in its window, then continue.`, debug: describe() }
      : { error, debug: describe() };
  };

  const searchBox = () => all("input").find((i) =>
    i.type === "search" || /search/i.test([i.placeholder, i.getAttribute("aria-label"), i.name, i.id].join(" ")));

  const ops = {
    // Is there a chosen store and nothing in the way?
    async ready() {
      const human = humanNeeded();
      if (human) return { needs: human };
      if (!/\/rsid\/\d+/.test(location.pathname)) {
        await until(() => /\/rsid\/\d+/.test(location.pathname), 4000);
      }
      if (!/\/rsid\/\d+/.test(location.pathname)) {
        return { needs: "In the Save-On-Foods window, sign in and choose your store or delivery address, then continue." };
      }
      const signedOut = all("a, button").some((b) => /^(sign|log) ?in\b/i.test(label(b)));
      return { ok: true, signedOut, store: location.pathname.match(/\/rsid\/(\d+)/)[1] };
    },

    async type({ query }) {
      const box = await until(searchBox, 10000);
      if (!box) return stuck("Couldn't find the store's search box.");
      box.focus();
      // Frameworks watch the native setter, not plain assignment.
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(box, query);
      box.dispatchEvent(new Event("input", { bubbles: true }));
      await sleep(600);
      const before = location.href;
      const key = { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true };
      const notHandled = box.dispatchEvent(new KeyboardEvent("keydown", key));
      box.dispatchEvent(new KeyboardEvent("keypress", key));
      box.dispatchEvent(new KeyboardEvent("keyup", key));
      // Answer first: submitting the form may unload this page.
      setTimeout(() => {
        if (notHandled && box.form && location.href === before) box.form.requestSubmit();
      }, 300);
      return { ok: true };
    },

    async read() {
      let last = -1;
      // Ready when tiles exist and the number has stopped changing.
      const settled = await until(() => {
        const n = cards().size;
        const done = n > 0 && n === last;
        last = n;
        return done || humanNeeded() ||
          (n === 0 && /no (results|products|items)|0 results|couldn.t find/i.test(document.body.innerText));
      }, 15000, 700);
      const human = humanNeeded();
      if (human) return { needs: human };
      if (!settled) return stuck("Couldn't read any products on the results page.");
      return { ok: true, products: [...cards()].slice(0, 10).map(([id, card]) => describeCard(id, card)) };
    },

    // Bring the cart up to `count` of a product. Safe to repeat: it reads the
    // current number first, and clicks Add at most once per call.
    async add({ id, count }) {
      const card = () => cards().get(id);
      if (!await until(card, 15000)) {
        const human = humanNeeded();
        return human ? { needs: human } : stuck("This product wasn't on the results page.");
      }
      await until(() => inCart(card()), 5000);
      let now = inCart(card());
      if (!now) return stuck("Couldn't find this product's Add button.");
      if (now.n >= count) return { ok: true, status: "added", message: `${now.text} already in the cart` };

      if (now.n === 0) {
        const button = addButton(card());
        if (!button || button.disabled) return stuck("The Add button is missing or disabled.");
        button.scrollIntoView({ block: "center" });
        await sleep(300);
        button.click();
        now = await until(() => card() && inCart(card())?.n > 0 && inCart(card()), 10000);
        if (!now) return stuck("Clicked Add, but the store didn't show it in the cart. Check the cart before retrying.");
      }
      while (now.n < count) {
        // 0.5 kg steps and the like: the number isn't a pack count.
        if (!Number.isInteger(now.n) || /kg|g|lb/i.test(now.text)) {
          return { ok: true, status: "partial", message: `Added ${now.text}. This is sold by weight, so set the amount yourself.` };
        }
        const before = now.n;
        const plus = plusButton(card());
        if (!plus || plus.disabled) break;
        plus.click();
        now = await until(() => card() && inCart(card())?.n > before && inCart(card()), 8000) || { n: before, text: String(before), stopped: true };
        if (now.stopped) break;
        await sleep(400);
      }
      return now.n >= count
        ? { ok: true, status: "added", message: `${now.text} in the cart` }
        : { ok: true, status: "partial", message: `The store shows ${now.text} in the cart, not ${count}.` };
    },

    async cart() {
      const link = all("a, button").find((b) => {
        const text = label(b) + " " + (b.getAttribute("href") || "");
        return /\bcart\b/i.test(text) && !/add|remove|empty/i.test(text) && !CHECKOUT.test(text) && !b.closest("li, article");
      });
      if (!link) return { ok: true, opened: false };
      setTimeout(() => link.click(), 50);   // may unload this page
      return { ok: true, opened: true };
    },

    async describe() { return { ok: true, debug: describe() }; },
  };

  chrome.runtime.onMessage.addListener((msg, sender, respond) => {
    if (sender.id !== chrome.runtime.id || !Object.hasOwn(ops, msg.op)) return false;
    ops[msg.op](msg.args || {})
      .catch((e) => ({ error: `Couldn't read the store page: ${e.message}`, debug: describe() }))
      .then(respond);
    return true;
  });
})();
