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

  // A product shows up as a link ending in -id-<code> or a picture named <code>.
  const PRODUCT = 'a[href*="/product/"], img[src*="/detail/"], img[data-src*="/detail/"]';
  const productId = (el) => el.tagName === "A"
    ? (el.pathname.match(ID) || [])[1]
    : ((el.getAttribute("src") || el.dataset.src || "").match(/\/detail\/(\d{8,14})\b/) || [])[1];
  const idsIn = (el) => new Set([...el.querySelectorAll(PRODUCT)].map(productId).filter(Boolean));
  const isEdge = (el) => !el || el === document.body || el.tagName === "MAIN";

  // Products on the page: id -> the element holding that product and no other.
  function cards() {
    const found = new Map();
    for (const el of document.querySelectorAll(PRODUCT)) {
      const id = productId(el);
      if (!id || found.has(id) || !(visible(el) || visible(el.parentElement))) continue;
      let tile = null;
      for (let box = el; !isEdge(box) && idsIn(box).size <= 1; box = box.parentElement) {
        if (!PRICE.test(box.innerText)) continue;
        // Prefer the box with the cart controls. Every card also has an "Add to
        // List" button, which can sit in a smaller box without them.
        if (addButton(box) || plusButton(box)) { tile = box; break; }
        if (!tile && buttons(box).length) tile = box;
      }
      if (tile) found.set(id, tile);
    }
    return found;
  }

  // ---- telling search results from promotions ----

  // Sideways-scrolling strips are promotions; results are a grid or a list.
  function inCarousel(list) {
    for (let el = list, i = 0; !isEdge(el) && i < 5; el = el.parentElement, i++) {
      const marks = [el.className, el.id, el.dataset.testid, el.getAttribute("aria-label"),
                     el.getAttribute("aria-roledescription")].join(" ");
      if (/carousel|swiper|slick|slider|sponsor/i.test(marks)) return true;
      if (el.scrollWidth > el.clientWidth * 1.2 && /auto|scroll|hidden/.test(getComputedStyle(el).overflowX)) return true;
    }
    return false;
  }

  const stem = (word) => word.replace(/(oes|ies|es|s)$/, "");
  const words = (text) => (text.toLowerCase().match(/[a-z]{3,}/g) || []).map(stem);

  // Cards grouped by the list they sit in, with how well each list fits the search.
  function groups(query) {
    const wanted = new Set(words(query));
    const byList = new Map();
    for (const [id, card] of cards()) {
      let list = card.parentElement;
      while (!isEdge(list) && idsIn(list).size < 2) list = list.parentElement;
      if (!byList.has(list)) byList.set(list, []);
      byList.get(list).push([id, card]);
    }
    return [...byList].map(([list, items]) => {
      const hits = items.filter(([, card]) => words(card.innerText).some((w) => wanted.has(w))).length;
      return { items, share: hits / items.length, promo: inCarousel(list) };
    });
  }

  // Wait for a list that fits the search. The banner loads before the results,
  // so "some products appeared" proves nothing.
  async function findResults(query) {
    const start = Date.now();
    let last = "";
    for (;;) {
      if (humanNeeded()) return null;
      const all = groups(query);
      const good = all.filter((g) => g.share >= 0.5 && !g.promo);
      const seen = good.map((g) => g.items.length).join();
      if (good.length && seen === last) return { good, all };
      last = seen;

      const waited = Date.now() - start;
      const none = /no (results|products|items)|\b0 results|couldn.t find/i.test(document.body.innerText);
      if (waited > 15000 || (none && waited > 6000)) {
        // Settle for a list only partly on topic, best first; never a promotion
        // that has nothing to do with the search.
        const rest = all.filter((g) => g.share > 0 || !g.promo).sort((a, b) => a.promo - b.promo || b.share - a.share);
        return { good: rest, all, none };
      }
      // Results may only render once scrolled to.
      if (waited > 3000) window.scrollBy(0, window.innerHeight * 0.7);
      await sleep(700);
    }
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
    const text = squash(card.innerText).replace(/\s*add to (list|cart)\b/gi, "");
    const link = [...card.querySelectorAll("a")].find((a) => productId(a) === id);
    const image = card.querySelector("img[alt]");
    const name = (link && (squash(link.getAttribute("aria-label")) || squash(link.innerText))) ||
      squash(image && image.alt) || text;
    // Save-On's link labels read "Name, $8.99".
    const short = name.split(/,?\s*\$\s?\d/)[0].slice(0, 150) || text.slice(0, 80);
    return { id, name: short, text: text.slice(0, 300), price: currentPrice(text),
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
    // One tile from each list, so both results and promotions are shown.
    const lists = groups(new URLSearchParams(location.search).get("q") || "");
    const tiles = lists.map((g) => g.items[0][1]).slice(0, 4);
    const samples = tiles.length ? tiles
      : links.map((a) => a.closest("li, article") || a.parentElement.parentElement || a);
    return {
      path: location.pathname,
      headings: all("h1").map((e) => squash(e.innerText).slice(0, 100)),
      dialog: dialogText(),
      inputs: all("input").slice(0, 8).map((i) =>
        ({ type: i.type, name: i.name, placeholder: i.placeholder, label: i.getAttribute("aria-label") })),
      lists: lists.map((g) => ({ products: g.items.length, share: g.share, promo: g.promo,
        first: squash(g.items[0][1].innerText).slice(0, 80), buttons: buttons(g.items[0][1]).map(label) })),
      // Links that might be results in a form cards() doesn't recognise.
      otherLinks: all("main a").filter((a) => !productId(a)).slice(0, 15).map((a) => a.getAttribute("href")),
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

    // `relevant` is false if nothing on the page fits the search words.
    async read({ query }) {
      const found = await findResults(query);
      window.scrollTo(0, 0);
      if (!found) return { needs: humanNeeded() || "Check the Save-On-Foods window, then continue." };
      if (!found.all.length && !found.none) return stuck("Couldn't read any products on the results page.");
      const items = found.good.flatMap((g) => g.items).slice(0, 10);
      return { ok: true, relevant: found.good.some((g) => g.share > 0), nothing: Boolean(found.none),
               products: items.map(([id, card]) => describeCard(id, card)), debug: describe() };
    },

    // Bring the cart up to `count` of a product. Safe to repeat: it reads the
    // current number first, and clicks Add at most once per call.
    async add({ id, count }) {
      const card = () => cards().get(id);
      const start = Date.now();
      const appear = () => {
        const found = card();
        // Long lists may only render as they're scrolled.
        if (!found && Date.now() - start > 3000) window.scrollBy(0, window.innerHeight * 0.7);
        return found;
      };
      if (!await until(appear, 20000, 500)) {
        const human = humanNeeded();
        return human ? { needs: human } : stuck("This product wasn't on the results page.");
      }
      await until(() => inCart(card()), 5000);
      let now = inCart(card());
      if (!now) {
        return buttons(card()).some((b) => /add to list/i.test(label(b)))
          ? { needs: "Save-On-Foods only offers “Add to List” here, not “Add to Cart”. In its window, choose pickup or delivery (and a time if it asks), then continue.",
              debug: describe() }
          : stuck("Couldn't find this product's Add button.");
      }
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
