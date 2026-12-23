"use strict";

// Runs on saveonfoods.com. Reads products and clicks "Add to cart".
//
// The site's internals aren't documented, so this relies on what shoppers see:
// product links that end in -id-<code>, prices, and button labels. It never
// touches checkout, payment or bot checks: it reports those and stops.

(() => {
  const ID = /\/product\/[^?#]*-id-(\d+)/;
  const PRICE = /\$\s?\d+(?:\.\d\d)?/;
  const CHECKOUT = /check\s?out|place order|\bpay\b/i;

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
  const PRODUCT = 'a[href*="/product/"], img[src*="/detail/"], img[src*="/cell/"], img[data-src*="/detail/"]';
  const productId = (el) => el.tagName === "A"
    ? (el.pathname.match(ID) || [])[1]
    : ((el.getAttribute("src") || el.dataset.src || "").match(/\/(?:detail|cell)\/(\d{3,14})\b/) || [])[1];
  const idsIn = (el) => new Set([...el.querySelectorAll(PRODUCT)].map(productId).filter(Boolean));
  const isEdge = (el) => !el || el === document.body || el.tagName === "MAIN";

  // Products on the page: id -> the element holding that product and no other.
  function cards() {
    const found = new Map();
    // Save-On's own result cards, as seen in December 2026. This leaves out the
    // sponsored strip and the panel showing what's already on your list.
    for (const el of all('[data-testid^="ProductCardWrapper-"]')) {
      const id = el.dataset.testid.slice("ProductCardWrapper-".length);
      if (/^\d+$/.test(id) && !found.has(id)) found.set(id, el);
    }
    if (found.size) return found;
    // Otherwise work it out from product links, pictures and prices.
    for (const el of document.querySelectorAll(PRODUCT)) {
      const id = productId(el);
      if (!id || found.has(id) || !(visible(el) || visible(el.parentElement))) continue;
      let tile = null;
      for (let box = el; !isEdge(box) && idsIn(box).size <= 1; box = box.parentElement) {
        if (!PRICE.test(box.innerText)) continue;
        // Prefer the box with the cart controls: a separate "Add to List" button
        // could sit in a smaller box without them.
        if (cartButton(box) || plusButton(box)) { tile = box; break; }
        if (!tile && buttons(box).length) tile = box;
      }
      // The open list's rows have pictures and prices too, but aren't results.
      if (tile && !tile.querySelector('input[name^="checkbox_"]')) found.set(id, tile);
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

  // ---- cart controls ----
  //
  // Until you book a pickup or delivery time, Save-On calls the cart your "list"
  // and labels the same button "Add to List". Both work the same way here.

  const cartButton = (card) =>
    buttons(card).find((b) => /^addToCart/i.test(b.dataset.testid || "")) ||
    buttons(card).find((b) => /\badd\b.*\bcart\b/i.test(label(b)));

  const addButton = (card) =>
    cartButton(card) || buttons(card).find((b) => /^add\b/i.test(label(b)) && !/favou?rite|note|one|another|more/i.test(label(b).slice(0, 20)));

  // The names a developer gives an element, which is all an icon may have.
  const ownNames = (el) => [el.getAttribute("class"), el.id, el.dataset.testid, el.getAttribute("title"),
    el.getAttribute("href"), el.getAttribute("xlink:href"), el.getAttribute("src")].join(" ");

  // A + or - control: by its label, or by the icon in it (Save-On's icons are
  // called things like #Plusa, and its controls aren't always real buttons).
  // Icons only count right around the amount box, and never inside a link.
  const stepper = (labelled, named) => (root) => {
    const button = buttons(root).find((b) => labelled.test(label(b)));
    if (button) return button;
    const field = root.querySelector(NUMBER);
    for (let el = field && field.parentElement, i = 0; el && root.contains(el) && el !== root && i < 5; el = el.parentElement, i++) {
      const found = all("button, [role=button], [aria-label], [data-testid], svg", el).find((c) =>
        !c.closest("a[href]") && !c.querySelector("input") && !CHECKOUT.test(label(c)) && !/favou?rite/i.test(label(c) + ownNames(c)) &&
        (labelled.test(label(c)) || [c, ...c.querySelectorAll("*")].some((part) => named.test(ownNames(part)))));
      if (found) return found;
    }
    return undefined;
  };
  const plusButton = stepper(/^(increase|increment|add (one|another|more))\b|increase quantity|^\+$|^plus$/i, /increase|increment|\bplus/i);

  const NUMBER = 'input[type=number], [role=spinbutton], input[aria-label*="quantity" i]';

  const minusButton = stepper(/^(decrease|decrement|minus)\b|decrease quantity|^[-\u2212\u2013]$/i, /decrease|decrement|\bminus/i);

  const TRASH = /trash|garbage|remove|delete|[-_ ]bin\b/i;

  const hasTrash = (el) => [el, ...el.querySelectorAll("*")].some((part) => TRASH.test(ownNames(part)));

  // The garbage can: a button labelled Remove, or one holding a trash icon, or
  // the icon itself. Never the favourites heart, or anything for the whole list.
  function removeButton(root) {
    const skip = (el) => /favou?rite/i.test(label(el) + ownNames(el)) || el.closest('[data-testid*="avorite"]') ||
      /\b(all|empty|clear)\b/i.test(label(el));
    const able = buttons(root).filter((b) => !skip(b));
    return able.find((b) => /^(remove|delete|trash)\b/i.test(label(b))) ||
      able.find(hasTrash) ||
      all("svg, img, i, span, a", root).filter((el) => !skip(el) && hasTrash(el)).pop();
  }

  // The garbage can for a row of the list. It can sit just outside the part of
  // the row that holds the amount, and might be an icon with no name at all.
  function rowRemoveButton(row) {
    for (let el = row, i = 0; i < 4 && !isEdge(el); el = el.parentElement, i++) {
      if (el.querySelectorAll('input[name^="checkbox_"]').length > 1) break;
      const named = removeButton(el);
      if (named) return named;
      const icons = buttons(el).filter((b) => !label(b) && b.querySelector("svg"));
      if (icons.length === 1) return icons[0];
    }
    return null;
  }

  const press = (el) => el.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, view: window }));

  // Everything already on the list: id -> its row. Save-On's rows have a
  // checkbox named checkbox_<id>; failing that, any product with an amount box
  // or a remove button that isn't a search result or a promotion.
  function listRows() {
    const rows = new Map();
    const controls = (el) => el.querySelector(NUMBER) || removeButton(el);
    for (const box of document.querySelectorAll('input[name^="checkbox_"]')) {
      const id = box.name.slice("checkbox_".length);
      let row = box;
      while (!isEdge(row) && row.querySelectorAll('input[name^="checkbox_"]').length <= 1) {
        // A closed dropdown can leave its rows in the page, hidden.
        if (controls(row)) { if (visible(row)) rows.set(id, row); break; }
        row = row.parentElement;
      }
    }
    if (rows.size) return rows;
    for (const el of document.querySelectorAll(PRODUCT)) {
      const id = productId(el);
      if (!id || rows.has(id) || el.closest('[data-testid^="ProductCardWrapper-"], .pfg-fpc-card')) continue;
      for (let row = el; !isEdge(row) && idsIn(row).size <= 1; row = row.parentElement) {
        if (cartButton(row)) break;
        if (controls(row) && visible(row)) { if (!inCarousel(row)) rows.set(id, row); break; }
      }
    }
    return rows;
  }
  const listRow = (id) => listRows().get(id) || null;

  function rowName(row) {
    const link = [...row.querySelectorAll("a")].map((a) => squash(a.innerText)).sort((a, b) => b.length - a.length)[0];
    const image = row.querySelector("img[alt]");
    return link || squash(image && image.alt) || squash(row.innerText).slice(0, 80);
  }

  // Some shops show a counter beside "Add to Cart" before anything is added.
  const counterOnly = (card) => /\badd to cart\b/i.test(buttons(card).map(label).join(" | "));

  // Is any of this product on the list, whatever its amount box says? Judged by
  // the amount controls: a card can have other "Add..." buttons at any time.
  function onList(id) {
    const card = cards().get(id);
    return Boolean(listRow(id) || (card && !counterOnly(card) &&
      (card.querySelector(NUMBER) || minusButton(card) || plusButton(card))));
  }

  // Take a product off the list. Each way is tried only if the last did nothing.
  async function takeOff(id) {
    const root = () => listRow(id) || cards().get(id);
    const gone = (ms) => until(() => !onList(id), ms);
    const agree = async () => {
      // Only answers a "remove this?" question that our own click brought up.
      await sleep(400);
      const box = all("[role=dialog], [role=alertdialog], [aria-modal=true], dialog[open]")
        .find((d) => /\b(remove|delete)\b/i.test(d.innerText));
      const yes = box && buttons(box).find((b) => /^(yes|ok|confirm|remove|delete)\b/i.test(label(b)) && !/all|list$/i.test(label(b)));
      if (yes) yes.click();
    };
    if (!onList(id)) return true;
    const remove = listRow(id) ? rowRemoveButton(listRow(id)) : removeButton(root());
    if (remove) {
      press(remove);
      await agree();
      if (await gone(6000) && (await sleep(800), !onList(id))) return true;
    }
    const countDown = async () => {
      for (let i = 0; i < 40 && root(); i++) {
        const minus = minusButton(root());
        const before = added(id)?.n;
        if (!minus || minus.disabled) return;
        press(minus);
        await agree();
        if (!await until(() => !onList(id) || added(id)?.n !== before, 5000) || !onList(id)) return;
      }
    };
    const few = added(id)?.n <= 5;
    if (few) await countDown();
    const field = onList(id) && root().querySelector(NUMBER);
    if (field) {
      await typeInto(field, 0);
      await agree();
      if (await gone(5000) && (await sleep(800), !onList(id))) return true;
    }
    if (!few && onList(id)) await countDown();
    await sleep(800);             // it can come back if the store refuses
    return !onList(id);
  }

  // The store prices some things by weight and counts them in grams.
  function pricedByWeight(card) {
    const first = squash(card.innerText).match(/\$\s?\d+(?:\.\d\d)?\s*(\/\s*(?:lb|kg|100\s?g)\b)?/i);
    return Boolean(first && first[1]);
  }

  // What the page says you have of a product: { n, text, root, field }, or null
  // if it's unclear. n is 0 if there's only an Add button.
  function added(id) {
    const card = cards().get(id);
    for (const root of [card, listRow(id)]) {
      if (!root) continue;
      const field = root.querySelector(NUMBER) || (plusButton(root) && root.querySelector("input, select"));
      const value = field && (field.value ?? field.getAttribute("aria-valuenow") ?? field.innerText);
      const before = root === card && counterOnly(card);
      if (/\d/.test(value || "") && !before) return { n: parseFloat(value), text: squash(value), root, field };
      const said = squash(root.innerText).match(/(\d+(?:\.\d+)?)\s*(?:\w+\s+)?in (?:your )?(?:cart|list)\b/i);
      if (said) return { n: Number(said[1]), text: said[1], root, field: null };
    }
    return card && addButton(card) ? { n: 0, text: "0", root: card, field: null } : null;
  }

  // The unit an amount is in, if it's a weight. Save-On shows a "g" beside the box.
  function unitOf(now) {
    const inText = now.text.match(/\d\s*(kg|g|lb)s?\b/i);
    if (inText) return inText[1].toLowerCase();
    for (let el = now.field && now.field.parentElement, i = 0; el && i < 4 && !isEdge(el); el = el.parentElement, i++) {
      const beside = el.innerText.replace(/[\d.+\s\u2212\u2013-]/g, "");
      if (beside) return (beside.match(/^(kg|g|lb)s?$/i) || [])[1]?.toLowerCase() || null;
    }
    return null;
  }

  // Type an amount, for when there's no + button or it does nothing. Save-On's
  // box says to "enter the quantity desired and press Enter". The page needs a
  // moment to take in the number, or Enter confirms the old one.
  async function typeInto(field, value) {
    field.focus();
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(field, String(value));
    field.dispatchEvent(new Event("input", { bubbles: true }));
    field.dispatchEvent(new Event("change", { bubbles: true }));
    await sleep(200);
    const key = { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true };
    for (const type of ["keydown", "keypress", "keyup"]) field.dispatchEvent(new KeyboardEvent(type, key));
    await sleep(300);
    field.blur();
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
    // Rows already added, so their controls can be checked too.
    const rows = listRows();
    tiles.push(...[...rows.values()].slice(0, 2));
    const samples = tiles.length ? tiles
      : links.map((a) => a.closest("li, article") || a.parentElement.parentElement || a);
    return {
      path: location.pathname,
      headings: all("h1").map((e) => squash(e.innerText).slice(0, 100)),
      dialog: dialogText(),
      inputs: all("input").slice(0, 8).map((i) =>
        ({ type: i.type, name: i.name, placeholder: i.placeholder, label: i.getAttribute("aria-label") })),
      onYourList: rows.size,
      // What might open the list, in the order it would be tried.
      openers: listOpeners().slice(0, 4).map((b) => b.outerHTML.slice(0, 1200)),
      rowButtons: [...rows.values()].slice(0, 2).map((row) => (row.parentElement || row).outerHTML.slice(0, 5000)),
      lists: lists.map((g) => ({ products: g.items.length, share: g.share, promo: g.promo,
        first: squash(g.items[0][1].innerText).slice(0, 80), have: added(g.items[0][0])?.text, buttons: buttons(g.items[0][1]).map(label) })),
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

  // What might open the list, best guess first. On Save-On-Foods it's a dropdown
  // in the top right corner.
  function listOpeners() {
    const score = (b) => {
      const text = label(b) + " " + (b.getAttribute("href") || "");
      if (CHECKOUT.test(text + ownNames(b)) || /\b(add|remove|empty|delete|sign|log)\b|favou?rite/i.test(label(b))) return 0;
      if (b.closest('article, [data-testid^="ProductCardWrapper-"]')) return 0;
      const inside = [b, ...b.querySelectorAll("*")].map(ownNames).join(" ");
      const named = /\b(cart|list)\b/i.test(text) ? 4 : /cart|basket|shopping-?list|list-?(button|toggle|icon)/i.test(inside) ? 3 : 0;
      if (!named) return 0;
      const box = b.getBoundingClientRect();
      const corner = box.top + window.scrollY < 220 && box.left + box.width / 2 > window.innerWidth / 2;
      const opens = b.hasAttribute("aria-expanded") || b.hasAttribute("aria-haspopup") || b.tagName !== "A";
      return named + (corner ? 4 : 0) + (opens ? 2 : 0);
    };
    const right = (b) => b.getBoundingClientRect().right;
    return all("a, button, [role=button]").map((b) => [score(b), b]).filter(([n]) => n > 0)
      .sort((a, b) => b[0] - a[0] || right(b[1]) - right(a[1])).map(([, b]) => b);
  }

  // The box that held the rows. Still on screen with no rows, the list is empty.
  let rowsBox = null;
  function rememberBox(rows) {
    const first = [...rows.values()][0];
    if (!first) return;
    let box = first.parentElement;
    while (!isEdge(box) && ![...rows.values()].every((r) => box.contains(r))) box = box.parentElement;
    if (!isEdge(box)) rowsBox = box;
  }

  function looksEmpty() {
    const opener = listOpeners()[0];
    return /(list|cart) is (currently )?empty|(nothing|no items) in your (list|cart)|your (list|cart) has no items/i.test(document.body.innerText) ||
      Boolean(opener && /(^|\s)0(\s|$)|\b0 items?\b/i.test(label(opener))) ||
      Boolean(rowsBox && rowsBox.isConnected && visible(rowsBox));
  }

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

    // Make the cart (or list) hold exactly `count` of a product; 0 removes it.
    // Safe to repeat: it reads the current amount first, and clicks Add only if
    // there's none. `grams` is used if the store counts this product by weight.
    // `typed` in the answer means the amount shown may only be what we typed.
    async set({ id, count, grams }) {
      const start = Date.now();
      const appear = () => {
        // The product's card shows what the store accepted, so give it time to
        // load before settling for its row in the list.
        const found = (cards().get(id) || Date.now() - start > 8000) && added(id);
        // Long lists may only render as they're scrolled.
        if (!found && Date.now() - start > 3000) window.scrollBy(0, window.innerHeight * 0.7);
        return found;
      };
      let now = await until(appear, 20000, 500);
      if (!now) {
        const human = humanNeeded();
        if (human) return { needs: human };
        return stuck(cards().get(id) ? "Couldn't find this product's Add button." : "This product wasn't on the results page.");
      }
      const card = () => cards().get(id);
      const place = card() && /list/i.test(label(addButton(card()) || document.body).slice(0, 12)) ||
        /in your list/i.test(now.field ? now.field.getAttribute("aria-label") : "") ? "list" : "cart";
      const done = (status, message) => ({ ok: true, status, message, place });

      if (count === 0) {
        return await takeOff(id) ? done("removed", `Removed from your ${place}`)
          : stuck(`Couldn't remove this from your ${place}. Remove it there yourself.`);
      }

      let step = null;          // how much one click of + changes the amount
      let least = 0;            // the amount one click of Add gives
      const addOne = async () => {
        const button = addButton(now.root);
        if (!button || button.disabled) return stuck("The Add button is missing or disabled.");
        button.scrollIntoView({ block: "center" });
        await sleep(300);
        button.click();
        const got = await until(() => added(id)?.n > 0 && added(id), 10000);
        if (!got) return stuck(`Clicked Add, but the store didn't show it in your ${place}. Check there before retrying.`);
        now = got;
        least = now.n;
        return null;
      };
      if (now.n === 0) {
        const problem = await addOne();
        if (problem) return problem;
      }

      // Without a unit, a big number for something priced by weight means grams.
      const unit = unitOf(now) || (now.n >= 10 && now.n !== count && card() && pricedByWeight(card()) ? "g" : null);
      if (unit ? !grams : !Number.isInteger(now.n)) {
        return done("partial", `The store shows ${now.text} in your ${place}. This is sold by weight, so set the amount yourself.`);
      }
      const inGrams = { g: 1, kg: 1000, lb: 453.6 }[unit];
      const tidy = (n) => Math.round(n * 1000) / 1000;
      const target = unit ? tidy(grams / inGrams) : count;
      if (!unit) step = 1;

      // Would one more click get closer? A tie goes to having enough.
      const clickHelps = () => {
        const gap = tidy(target - now.n), size = step || tidy(50 / inGrams);
        const after = tidy(now.n + Math.sign(gap) * size);
        if (!gap || after <= 0 || after < least) return false;   // that would remove it
        const newGap = Math.abs(tidy(target - after));
        return newGap < Math.abs(gap) || (newGap === Math.abs(gap) && gap > 0);
      };

      // Click + or - until it's there, reading the amount after every click.
      const deadline = Date.now() + 150000;
      let misses = 0, clicked = true;
      while (clicked && misses < 2) {
        clicked = false;
        while (clickHelps() && misses < 2 && Date.now() < deadline) {
          const find = target > now.n ? plusButton : minusButton;
          let button = find(now.root);
          if (!button && now.field) {
            // Some steppers only show their buttons while in use.
            now.field.focus();
            now.field.dispatchEvent(new MouseEvent("mouseover", { bubbles: true }));
            await sleep(300);
            button = find(now.root);
          }
          if (!button || button.disabled || button.getAttribute("aria-disabled") === "true") break;
          const before = now.n;
          press(button);
          const next = await until(() => { const a = added(id); return a && a.n !== before && a; }, 6000, 100);
          if (!next) { misses++; continue; }
          if (next.n === 0) {
            // It was already at the least you can buy, so put that back.
            now = next;
            const problem = await addOne();
            if (problem) return problem;
            step = least;
            continue;
          }
          misses = 0;
          clicked = true;
          step = tidy(Math.abs(next.n - before));
          now = next;
          await sleep(150);
        }
        // The store may correct the amount once it catches up.
        if (clicked) { await sleep(1200); now = added(id) || now; }
      }

      const most = Number(now.field?.max) || Infinity;
      let typed = false;
      if (clickHelps() && now.field && now.n < most && Date.now() < deadline) {
        const size = step || 1;
        const value = Math.min(most, unit && step ? Math.max(size, tidy(Math.round(target / size) * size)) : target);
        typed = true;
        await typeInto(now.field, value);
        await until(() => added(id)?.n === value, 6000);
        await sleep(1200);      // it can look right until the store answers
        now = added(id) || now;
      }

      const show = (n) => unit ? `${n} ${unit}` : `${n}`;
      const near = !clickHelps() || (unit && Math.abs(target - now.n) <= target * 0.1);
      if (near) {
        return { ...done("added", `${show(now.n)} in your ${place}` + (now.n === target ? "" : `, the closest to ${show(target)}`)), typed };
      }
      return { ...done("partial", `The store shows ${show(now.n)} in your ${place}, not ${show(target)}.` +
        (now.n >= most ? " That's the most it allows." : "")), typed, debug: describe() };
    },

    // What's on the list right now. `empty` only if the page says so.
    async listed() {
      const human = humanNeeded();
      if (human) return { needs: human };
      const rows = listRows();
      rememberBox(rows);
      return { ok: true, count: rows.size, ids: [...rows.keys()], empty: !rows.size && looksEmpty(), debug: describe() };
    },

    // Click the nth thing that might open the list.
    async openList({ n = 0 }) {
      if (listRows().size) return { ok: true, opened: true };   // a click would close it
      const opener = listOpeners()[n];
      if (!opener) return { ok: true, opened: false };
      setTimeout(() => press(opener), 50);   // may unload this page
      return { ok: true, opened: true };
    },

    // Remove one product using its row in the open list.
    async remove({ id }) {
      if (!listRow(id)) return { ok: true, found: false };
      rememberBox(listRows());
      return await takeOff(id) ? { ok: true, found: true, status: "removed", message: "Removed from your list" }
        : stuck("Couldn't remove this from your list. Remove it there yourself.");
    },

    // Remove the first few things on the list, so progress can be shown.
    async clearSome() {
      const removed = [];
      const rows = listRows();
      rememberBox(rows);
      for (const [id, row] of [...rows].slice(0, 3)) {
        const name = rowName(row);
        if (!await takeOff(id)) return { ...stuck(`Couldn't remove ${name}.`), removed };
        removed.push(name);
        await sleep(300);
      }
      return { ok: true, removed, left: listRows().size };
    },

    async describe() { return { ok: true, debug: describe() }; },
  };

  let leaving = false;
  chrome.runtime.onMessage.addListener((msg, sender, respond) => {
    // Once told to leave, stay silent so the next page answers instead.
    if (msg.op === "leave" && sender.id === chrome.runtime.id) leaving = true;
    if (leaving) return false;
    if (sender.id !== chrome.runtime.id || !Object.hasOwn(ops, msg.op)) return false;
    ops[msg.op](msg.args || {})
      .catch((e) => ({ error: `Couldn't read the store page: ${e.message}`, debug: describe() }))
      .then(respond);
    return true;
  });
})();
