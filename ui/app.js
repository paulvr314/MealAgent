"use strict";

// All text goes through h() as text nodes, never innerHTML: plan and feedback
// content is model- or user-written.

let state = null;
let loadError = null;
let busy = false;
let tab = "order";
let step = null;                 // null = follow the next step
let draft = "";                  // unsaved feedback, kept across re-renders
let query = "", filter = "all", managing = false;
let addDraft = { name: "", category: "" };
const openMeals = new Set();
let prefs = null;                // unsaved Preferences answers, null = none
let ask = null;                  // the next order's form, null = usual order
let askOpen = false;
let welcome = null;              // answers on the first-run page
let keyDraft = "";
let closed = false;              // the user quit MealAgent

const answers = () => prefs || state.profile;

const TABS = [["order", "This order"], ["preferences", "Preferences"], ["pantry", "Pantry"], ["history", "History"]];
const STEPS = [["plan", "Plan"], ["shop", "Shop"], ["confirm", "Confirm"], ["feedback", "Feedback"]];

// ---- helpers ---------------------------------------------------------------

function h(tag, props, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "value" || k === "checked" || k === "open") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...children.flat(Infinity).filter((c) => c != null && c !== false));
  return el;
}

const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
const button = (label, onclick, cls, props) =>
  h("button", { type: "button", class: cls, onclick, disabled: busy, ...props }, label);

function formatDate(iso) {
  if (!iso) return "Date unknown";
  // Date-only strings parse as UTC; add a time so they mean local midnight.
  const d = new Date(iso.length === 10 ? iso + "T00:00" : iso);
  return d.toLocaleDateString(undefined, { day: "numeric", month: "long", year: "numeric" });
}

let toastTimer;
function toast(message, bad) {
  const el = document.getElementById("toast");
  el.textContent = message;
  el.className = bad ? "bad" : "";
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, bad ? 9000 : 3500);
}

// ---- server ----------------------------------------------------------------

async function request(path, body) {
  let res;
  try {
    res = await fetch(path, body && {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    throw new Error("MealAgent isn't running. Open it again, then reload this page.");
  }
  const data = await res.json();
  if (!res.ok) throw new Error(data.error);
  return data;
}

async function refresh() {
  if (busy || job || closed) return;       // a running order keeps state up to date itself
  try {
    const fresh = await request("/api/state");
    if (busy || job) return;     // an action started meanwhile; its answer is newer
    const finished = state && state.generating && !fresh.generating && !fresh.generation_error;
    const changed = loadError || JSON.stringify(fresh) !== JSON.stringify(state);
    state = fresh;
    loadError = null;
    if (finished) { step = "plan"; openMeals.clear(); toast("Your new plan is ready"); }
    if (changed) render();
  } catch (e) {
    if (state) toast(e.message, true);
    else { loadError = e.message; render(); }
  }
}

async function act(path, body, done) {
  if (busy) return false;
  if (job && !path.startsWith("/api/pantry/")) {
    toast("Wait for the cart to finish, or stop it.", true);
    return false;
  }
  busy = true;
  render();
  let ok = false;
  try {
    state = await request(path, body || {});
    ok = true;
    if (done) toast(done);
  } catch (e) {
    toast(e.message, true);
  }
  busy = false;
  render();
  if (!ok) refresh();            // the page may have been out of date
  return ok;
}

async function quit() {
  if (prefs && !confirm("You have unsaved changes in Preferences. Close anyway?")) return;
  if (await act("/api/quit")) { closed = true; render(); }
}

async function generate() {
  const unrecorded = state.plan && !state.recorded;
  if (unrecorded && !confirm(
    "The current plan isn't recorded in your history yet. Generating a new one " +
    "replaces it, and the planner won't know about it.\n\nReplace it anyway?")) return;
  const { days, counts, note } = ask || usualOrder();
  if (await act("/api/plan", { force: Boolean(unrecorded), days, counts, note })) {
    ask = null;
    askOpen = false;
    render();
  }
}

// ---- the cart at the store ---------------------------------------------------------------

// The extension does the clicking at Save-On-Foods; this page decides each step.
// job = { label, done, total, pause } while something is running.
let job = null, jobError = null;
// Must match extension/manifest.json. Chrome keeps running the old extension
// until it's reloaded, and an old one ignores steps it doesn't know.
const EXTENSION_VERSION = "1.5";

const pending = new Map();

window.addEventListener("message", (e) => {
  const msg = e.data;
  if (e.source !== window || !msg || msg.from !== "mealagent-extension") return;
  const finish = pending.get(msg.id);
  if (finish) { pending.delete(msg.id); finish(msg.answer); }
});
window.addEventListener("beforeunload", (e) => { if (job || prefs) e.preventDefault(); });

function extension(op, args, timeout = 120000) {
  return new Promise((resolve) => {
    const id = crypto.randomUUID();
    const timer = setTimeout(() => { pending.delete(id); resolve(null); }, timeout);
    pending.set(id, (answer) => { clearTimeout(timer); resolve(answer); });
    window.postMessage({ to: "mealagent-extension", id, op, args }, location.origin);
  });
}

class Stopped extends Error {}

const progress = (changes) => { Object.assign(job, changes); render(); };

// Wait for Continue or Stop.
async function pause(message) {
  const go = await new Promise((resolve) => progress({ pause: { message, resolve } }));
  progress({ pause: null });
  if (!go) throw new Stopped();
}

// One extension step, pausing for anything only a person can do.
async function storeStep(op, args) {
  for (;;) {
    if (job.stop) throw new Stopped();
    // Clicking a heavy bulk item up 50 g at a time takes a while.
    const answer = await extension(op, args, op === "set" ? 400000 : 120000);
    if (!answer) return { error: "The extension didn't answer. Reload it in chrome://extensions, then reload this page." };
    if (answer.debug) request("/api/order/debug", { op, args, ...answer }).catch(() => {});
    if (!answer.needs) return answer;
    await pause(answer.needs);
  }
}

async function runJob(label, work) {
  if (job || busy) return;
  job = { label, done: 0, total: 0, pause: null };
  jobError = null;
  render();
  try {
    const found = await extension("ping", {}, 1500);
    if (!found) throw new Error("setup");
    if (found.error) throw new Error(found.error);
    if (found.version !== EXTENSION_VERSION) throw new Error(
      `Chrome is running version ${found.version} of the MealAgent extension, but this page needs ${EXTENSION_VERSION}. ` +
      "Open chrome://extensions, click the reload arrow on “MealAgent ordering”, then reload this page.");
    await work();
  } catch (e) {
    if (!(e instanceof Stopped)) jobError = e.message;
  }
  job = null;
  render();
}

async function openStore() {
  progress({ label: "Opening Save-On-Foods…" });
  const open = async () => {
    const answer = await storeStep("open");
    if (answer.error) throw new Error(answer.error);
    return answer;
  };
  let store = await open();
  // The site can fall back to a default store, so check once per store.
  if (!store.signedOut && localStorage.getItem("store") === store.store) return;
  await pause(store.signedOut
    ? "Sign in to Save-On-Foods in its window and check it shows the right store, then continue."
    : "Check the Save-On-Foods window: is this your account and the right store? Then continue.");
  store = await open();
  if (!store.signedOut) localStorage.setItem("store", store.store);
}

async function searchFor(wanted, firstPass = true) {
  const results = [];
  let failures = 0, offTopic = 0;
  for (const [i, { name, query }] of wanted.entries()) {
    progress({ label: `Searching for ${name}`, done: i, total: wanted.length });
    const found = await storeStep("search", { query });
    failures = found.error ? failures + 1 : 0;
    // Twice in a row means the page can't be read, not that an item is missing.
    if (failures === 2 || (found.error && wanted.length === 1)) throw new Error(found.error);
    // Several searches with nothing on topic means the wrong part of the page is
    // being read. Stop before paying Claude to look at it.
    offTopic = found.ok && !found.relevant && !found.nothing ? offTopic + 1 : 0;
    if (offTopic === (firstPass ? Math.min(3, wanted.length) : Infinity)) throw new Error(
      "The searches only turned up unrelated products, such as promotions, so I stopped. " +
      "What the page showed is saved in order_debug.json.");
    results.push({ name, query, candidates: found.products || [] });
  }
  return results;
}

async function match(results) {
  progress({ label: "Claude is choosing products…", done: 0, total: 0 });
  state = await request("/api/order/match", { results });
  while (state.matching) {
    await new Promise((done) => setTimeout(done, 1000));
    state = await request("/api/state");
  }
  if (state.matching_error) throw new Error(state.matching_error);
}

const findProducts = () => runJob("Starting…", async () => {
  await openStore();
  await match(await searchFor(state.searches));
  const retry = state.order.lines.filter((l) => !l.choice && l.better_search)
    .map((l) => ({ name: l.name, query: l.better_search }));
  if (retry.length) await match(await searchFor(retry, false));
  toast("Products found. Check them, then fill your cart.");
});

// Take everything off the store's list, so the order starts from nothing.
async function emptyList() {
  const removed = new Set();
  let looks = 0;
  for (let round = 0; round < 8; round++) {
    progress({ label: "Checking what's already on your Save-On list…" });
    const seen = await storeStep("list");
    if (seen.error) throw new Error(seen.error);
    if (!seen.count) {
      // Not every empty list says so. We've seen this one's items, so having
      // opened and closed it again without any showing is proof enough.
      if (!seen.empty && removed.size && ++looks < 2) continue;
      if (!seen.empty && !removed.size) await pause(
        "I couldn't tell whether your Save-On list is empty. Check it in its window, empty it if needed, then continue.");
      return [...removed];
    }
    for (let left = seen.count; left > 0;) {
      progress({ label: `Emptying your Save-On list, ${left} left` });
      const step = await storeStep("clearSome");
      for (const name of step.removed || []) removed.add(name);
      if (step.error) {
        await pause(`${step.error} Empty the list in the Save-On-Foods window, then continue.`);
        break;
      }
      left = step.removed.length ? step.left : 0;
    }
  }
  throw new Error("Items keep coming back on your Save-On list, so I stopped before adding anything. Empty it yourself, then try again.");
}

const fillCart = (startOver) => runJob("Starting…", async () => {
  await openStore();
  if (startOver) state = await request("/api/order/restart", {});
  if (!state.order.cleared_at && !state.order.filled_at) {
    state = await request("/api/order/cleared", { removed: await emptyList() });
  }
  const steps = state.order.lines.flatMap((line) => line.todo.map((step) => ({ line, step })));
  const stuckLines = new Set();
  let failures = 0;
  for (const [i, { line, step }] of steps.entries()) {
    if (stuckLines.has(line.name)) continue;   // don't add a swap if the old one is still there
    const doing = step.count === 0 ? "Removing" : line.placed && line.placed.id === step.id ? "Updating" : "Adding";
    progress({ label: `${doing} ${line.name}`, done: i, total: steps.length });
    const got = await storeStep("set", { query: line.query, ...step });
    if (got.error) stuckLines.add(line.name);
    state = await request("/api/order/result", {
      name: line.name, status: got.error ? "failed" : got.status, message: got.error || got.message });
    failures = got.error ? failures + 1 : 0;
    if (failures === 3) throw new Error("Three items in a row failed, so I stopped. " + got.error);
  }
  state = await request("/api/order/done", {});
  progress({ label: "Opening your cart…", done: 0, total: 0 });
  await storeStep("cart");
  toast("Your cart is ready to check");
});

const checkConnection = () => runJob("Starting…", async () => {
  await openStore();
  const [found] = await searchFor([{ name: "milk", query: "milk" }]);
  if (!found.candidates.length) throw new Error("The search for milk found nothing.");
  toast(`It works. Found ${plural(found.candidates.length, "product")}, such as ${found.candidates[0].name}.`);
});

function jobCard() {
  if (job && job.pause) return h("div", { class: "note warn", role: "alert" },
    h("p", null, job.pause.message),
    h("div", { class: "row" },
      h("button", { type: "button", class: "primary", "data-key": "job-go", onclick: () => job.pause.resolve(true) }, "Continue"),
      h("button", { type: "button", onclick: () => job.pause.resolve(false) }, "Stop")));
  if (job) return h("div", { class: "note row", role: "status" },
    h("span", { class: "grow" }, h("span", { class: "spinner" }), job.stop ? "Stopping after this step…" : job.label,
      job.total > 0 && ` (${job.done + 1} of ${job.total})`),
    h("button", { type: "button", disabled: job.stop, onclick: () => progress({ stop: true }) }, "Stop"));
  if (jobError === "setup") return h("div", { class: "note warn", role: "alert" },
    h("strong", null, "Set up the Chrome extension first"),
    h("ol", null,
      h("li", null, "In Chrome, open chrome://extensions and turn on Developer mode (top right)."),
      h("li", null, "Click “Load unpacked” and choose this folder. You can paste its location into the box at the bottom of the window:",
        h("div", { class: "row" }, h("code", null, state.extension_dir), copyButton("Copy location", state.extension_dir))),
      h("li", null, "Reload this page in Chrome, at http://127.0.0.1:8765.")));
  if (jobError) return h("div", { class: "note bad", role: "alert" }, jobError);
  return null;
}

const money = (n) => n.toLocaleString("en-CA", { style: "currency", currency: "CAD" });

function orderLine(line) {
  const product = line.candidates.find((c) => c.id === line.choice);
  const edit = (body) => act("/api/order/line", { name: line.name, ...body });
  const locked = Boolean(job) || busy;
  const status = line.result && { added: "✓ Added", partial: "⚠ Partly added", failed: "✗ Not done", removed: "Removed" }[line.result.status];
  return h("li", { class: "order-line" },
    h("label", { class: "check" },
      h("input", { type: "checkbox", checked: line.include, disabled: locked || !line.choice,
        "data-key": "inc-" + line.name, onchange: (e) => edit({ include: e.target.checked }) }),
      h("b", null, line.name, h("span", { class: "muted small" }, line.quantity ? `  ${line.quantity}` : ""),
        line.section === "untracked" && h("span", { class: "drift" }, "Not in your pantry list. Untick it if you have some."))),
    h("div", { class: "order-pick" },
      line.candidates.length > 0 && h("select", { "aria-label": `Product for ${line.name}`, disabled: locked,
        "data-key": "pick-" + line.name, onchange: (e) => edit({ choice: e.target.value }) },
        !line.choice && h("option", { value: "", selected: true, disabled: true }, "Choose a product"),
        line.candidates.map((c) => h("option", { value: c.id, selected: c.id === line.choice },
          `${c.name}${c.price == null ? "" : ` — ${money(c.price)}`}${c.available ? "" : " (unavailable)"}`))),
      line.choice && line.by_weight && h("label", { class: "row" },
        h("input", { type: "number", min: 1, max: 10000, value: line.grams ?? "", disabled: locked,
          "aria-label": `Grams of ${line.name}`, "data-key": "grams-" + line.name,
          onchange: (e) => edit({ grams: Number(e.target.value) }) }), "g"),
      line.choice && !line.by_weight && h("input", { type: "number", min: 1, max: 20, value: line.count, disabled: locked,
        "aria-label": `How many of ${line.name}`, "data-key": "count-" + line.name,
        onchange: (e) => edit({ count: Number(e.target.value) }) })),
    product && h("div", { class: "muted small" }, product.text),
    line.include && line.short && h("div", { class: "muted small" }, `Rounded down to whole packs: ${line.short}`),
    !line.result && (line.note || !line.sure) && h("div", { class: "drift" }, `⚠ ${line.note || "Check this one."}`),
    state.order.filled_at && !line.result && line.todo.length > 0 &&
      h("div", { class: "drift" }, line.include ? "Changed. Update your cart to apply it." : "Will be removed when you update your cart."),
    status && h("div", { class: ["added", "removed"].includes(line.result.status) ? "small" : "drift" }, `${status}. ${line.result.message}`));
}

function orderCard() {
  const { order, list, generating } = state;
  const blocked = busy || generating || Boolean(job);
  const start = (label, cls) => button(label, findProducts, cls, { disabled: blocked, "data-key": "order" });
  const check = button("Test connection", checkConnection, null, { disabled: blocked, "data-key": "order-test" });

  if (list.confirmed_at) return h("section", { class: "card" },
    h("h2", null, "Fill a cart at Save-On-Foods"),
    h("p", { class: "muted" }, "This list is already confirmed. Your next one can go to the store from here."),
    jobCard(), h("div", { class: "row" }, check));

  if (!order) return h("section", { class: "card" },
    h("h2", null, "Fill a cart at Save-On-Foods"),
    h("p", { class: "muted" }, "Finds each item, lets you check the choices, then fills your cart. You check out and pay yourself. Each cart makes one or two small paid Claude calls, using " + modelName(state.profile.matching_model) + "."),
    untested(), jobCard(), h("div", { class: "row" }, start("Find these groceries", "primary"), check));

  const chosen = order.lines.filter((l) => l.include && l.choice);
  const changes = order.lines.filter((l) => l.todo.length > 0);
  const total = chosen.reduce((sum, l) => sum + (l.cost || 0), 0);
  const unpriced = chosen.filter((l) => l.cost == null).length;
  const budget = state.plan.order && state.plan.order.budget;
  const attention = (l) => (l.result ? ["partial", "failed"].includes(l.result.status) : !l.sure);
  const lines = [...order.lines].sort((a, b) => attention(b) - attention(a));
  const missing = order.lines.filter((l) => !l.choice);
  return h("section", { class: "card" },
    h("div", { class: "head" },
      h("div", null, h("h2", null, "Fill a cart at Save-On-Foods"),
        h("div", { class: "muted small" }, `${plural(chosen.length, "item")}, about ${money(total)} before weights, deposits, tax and fees` +
          (unpriced ? `, not counting ${plural(unpriced, "item")} without a price` : "")),
        budget && h("div", { class: total > budget ? "drift" : "muted small" }, total > budget
          ? `⚠ ${money(total - budget)} over your budget of ${money(budget)}. Untick, swap or lower something.`
          : `${money(budget - total)} under your budget of ${money(budget)}`)),
      h("div", { class: "row" },
        start("Search again", null),
        order.filled_at && button("Empty and refill", () => {
          if (confirm("Remove everything from your Save-On list, including anything you added yourself, and add these groceries again?")) fillCart(true);
        }, null, { disabled: blocked, "data-key": "refill" }),
        changes.length > 0 && button(order.filled_at ? `Update my cart (${plural(changes.length, "change")})` : "Fill my cart",
          () => fillCart(false), "primary", { disabled: blocked, "data-key": "fill" }))),
    jobCard(),
    !order.filled_at && !order.cleared_at && !job && h("p", { class: "muted small" },
      "Filling starts by removing everything already on your Save-On list."),
    (order.removed || []).length > 0 && h("details", null,
      h("summary", null, `Removed ${plural(order.removed.length, "item")} that ${order.removed.length === 1 ? "was" : "were"} already on your list`),
      h("p", { class: "muted small" }, order.removed.join(" · "))),
    order.filled_at && !job && h("div", { class: "note" },
      "Check the cart in the Save-On-Foods window. To change something, edit it here and update your cart. " +
      "If it's still called a list, choose pickup or delivery there. Then pick a time and pay. " +
      "Once you've ordered, confirm it here to restock your pantry."),
    missing.length > 0 && !job && h("div", { class: "note warn" }, `Not found: ${missing.map((l) => l.name).join(", ")}. Add ${missing.length === 1 ? "it" : "these"} yourself.`),
    h("ul", { class: "items" }, lines.map(orderLine)));
}

const untested = () => h("p", { class: "note warn" },
  "This part is new and hasn't been tested much, so it might not work. Check the cart carefully before you pay. " +
  "If it gets stuck, use “Copy list” and shop as usual.");

// ---- this order -------------------------------------------------------------

function stepStatus(id) {
  const s = state;
  if (s.generating) return id === "plan" ? "Generating…" : "";
  if (id === s.next) return id === "plan" && s.recorded ? "Next: new order" : "Next";
  if (id === "plan") return s.plan ? "Done" : "";
  if (id === "shop") return s.list ? "List ready" : "";
  if (id === "confirm") return s.list && s.list.confirmed_at ? "Done" : "";
  return s.recorded ? "Done" : "";
}

function orderView() {
  // While an order is pending, the list is what you come back for.
  const current = step || (state.next === "confirm" ? "shop" : state.next);
  const views = { plan: planStep, shop: shopStep, confirm: confirmStep, feedback: feedbackStep };
  return [
    h("ol", { class: "steps" }, STEPS.map(([id, label], i) =>
      h("li", null, h("button", {
        type: "button", "data-key": "step-" + id,
        class: id === state.next && !state.generating ? "next" : null,
        "aria-current": id === current ? "step" : null,
        onclick: () => { step = id; render(); },
      }, h("strong", null, `${i + 1}. ${label}`), h("span", null, stepStatus(id) || "\u00a0"))))),
    views[current](),
  ];
}

const goTo = (id, label, cls) => button(label, () => { step = id; render(); }, cls);

function needsPlan() {
  return h("div", { class: "card" }, h("p", null, "There's no meal plan yet."), goTo("plan", "Go to Plan", "primary"));
}

// Same sum as preferences.scale_count, so the form shows what will be asked for.
function usualOrder(days = state.profile.days) {
  const factor = days / state.profile.days;
  const counts = Object.fromEntries(state.profile.meal_types.map((t) =>
    [t.name, t.count ? Math.max(1, Math.floor(t.count * factor + 0.5)) : 0]));
  return { days, counts, note: ask ? ask.note : "" };
}

function askForm() {
  const { profile, generating } = state;
  const now = ask || usualOrder();
  // Meal types may have changed on the Preferences tab since this was typed.
  const names = profile.meal_types.map((t) => t.name);
  if (ask && (names.length !== Object.keys(ask.counts).length || names.some((n) => !(n in ask.counts)))) {
    ask = usualOrder(ask.days);
    return askForm();
  }
  const number = (value, min, max, key, label, onchange) => h("input", {
    type: "number", min, max, value, "data-key": key, "aria-label": label, disabled: generating,
    onchange: (e) => {
      const n = Math.round(Number(e.target.value));
      if (e.target.value !== "" && n >= min && n <= max) onchange(n);
      render();
    },
  });
  return [
    !state.orders.length && exampleFields().length > 0 && h("div", { class: "note warn" },
      "Some of your preferences are still the examples. Your plan will be better with your own. ",
      button("Edit them", () => { tab = "preferences"; render(); }, "compact")),
    h("div", { class: "fields" },
      h("label", { class: "field" }, h("span", null, "How many days should it last?"),
        number(now.days, 1, 28, "ask-days", "Days", (n) => { ask = usualOrder(n); })),
      profile.meal_types.map((t) => h("label", { class: "field" },
        h("span", null, t.name, h("span", { class: "muted small" }, `  ${plural(t.servings, "serving")} each`)),
        number(now.counts[t.name], 0, 20, "ask-" + t.name, t.name,
          (n) => { ask = { ...now, counts: { ...now.counts, [t.name]: n } }; })))),
    h("label", { class: "field" }, h("span", null, "Anything special for this order? (optional)"),
      h("textarea", { class: "short", "data-key": "ask-note", value: now.note, maxlength: 2000, disabled: generating,
        placeholder: "e.g. use up the sour cream, a friend is over on Friday, no fish this time",
        oninput: (e) => { ask = { ...(ask || now), note: e.target.value }; } })),
    h("div", { class: "row" },
      button("Generate plan", generate, "primary", { disabled: busy || generating || Boolean(prefs) || !state.has_key, "data-key": "generate" }),
      h("span", { class: "muted small" }, !state.has_key ? "Add your Claude API key in Preferences first."
        : prefs ? "Save or discard your changes in Preferences first."
        : `Makes one paid Claude call, using ${modelName(profile.planning_model)}.`)),
  ];
}

function planStep() {
  const { plan, recorded, generating, generation_error: error } = state;
  const starting = !plan || recorded;
  const made = plan && plan.order;
  const out = [h("div", { class: "head" },
    h("div", null,
      h("h1", null, starting ? "Plan an order" : "Meal plan"),
      !starting && h("div", { class: "muted small" },
        `Generated ${formatDate(state.planned_on)}${made ? `, for ${plural(made.days, "day")}` : ""}`),
      !starting && made && made.note && h("div", { class: "muted small" }, `Your request: ${made.note}`)),
    !starting && !generating && state.next === "shop" && goTo("shop", "Next: shopping list", "primary"))];

  if (generating) out.push(h("div", { class: "note", role: "status" }, h("span", { class: "spinner" }),
    "Claude is planning your order. You can keep using the pantry meanwhile."));
  if (error) out.push(h("div", { class: "note bad", role: "alert" }, error));
  if (!generating) out.push(starting ? h("section", { class: "card" }, askForm())
    : h("details", { class: "card", open: askOpen, ontoggle: (e) => { askOpen = e.target.open; } },
      h("summary", { "data-key": "ask-open" }, "Replace this plan with a new one"), askForm()));
  if (!plan) return out;
  if (recorded) out.push(h("h2", null, `Last plan, ${formatDate(state.planned_on)}`));
  if (!recorded && state.warnings.length) out.push(h("div", { class: "note warn" },
    h("strong", null, "Worth checking"), h("ul", null, state.warnings.map((w) => h("li", null, w)))));

  const item = (i) => h("li", null, h("span", null, i.name),
    h("span", { class: "qty" }, i.quantity || (i.is_staple ? "staple" : "")));
  out.push(h("div", { class: "grid" }, plan.meals.map((m) => h("section", { class: "card" },
    h("h2", null, m.name),
    h("p", { class: "muted" }, [
      m.estimated_calories && `${m.estimated_calories.toLocaleString()} kcal per serving`,
      m.servings && plural(m.servings, "serving"),
      m.meal_type,
    ].filter(Boolean).join(" · ")),
    h("details", {
      open: openMeals.has(m.name),
      ontoggle: (e) => openMeals[e.target.open ? "add" : "delete"](m.name),
    }, h("summary", { "data-key": "meal-" + m.name }, plural((m.ingredients || []).length, "ingredient")),
      h("ul", { class: "items" }, (m.ingredients || []).map(item)))))));
  if ((plan.other_items || []).length) out.push(h("section", { class: "card" },
    h("h2", null, "Snacks and other items"), h("ul", { class: "items" }, plan.other_items.map(item))));
  if (plan.notes) out.push(h("section", { class: "card" }, h("h2", null, "Why this plan"), h("p", null, plan.notes)));
  return out;
}

// Ticks are a visual aid only: stored in this browser, tied to one list.
function ticks() {
  try {
    const saved = JSON.parse(localStorage.getItem("ticks"));
    if (saved && saved.list === state.list.generated_at) return new Set(saved.names);
  } catch { /* unreadable: start clean */ }
  return new Set();
}

const SECTIONS = [
  ["fresh", "Fresh"],
  ["restock", "Restock"],
  ["untracked", "Untracked staples"],
];

function listAsText() {
  return SECTIONS.filter(([key]) => state.list[key].length).map(([key, title]) =>
    [title.toUpperCase(), ...state.list[key].map((i) => "- " + i.name + (i.quantity ? ` — ${i.quantity}` : ""))].join("\n")
  ).join("\n\n");
}

async function copyList() {
  try {
    await navigator.clipboard.writeText(listAsText());
    toast("List copied");
  } catch {
    toast("Your browser blocked copying.", true);
  }
}

function shopStep() {
  const { plan, list, generating } = state;
  if (!plan) return needsPlan();
  if (!list) return h("div", { class: "card" },
    h("h1", null, "Shopping list"),
    h("p", { class: "muted" }, "Sorts the plan into fresh items to buy and staples to restock, leaving out what you already have."),
    button("Build shopping list", () => act("/api/list", {}, "Shopping list built"), "primary", { disabled: busy || generating }));

  const ticked = ticks();
  const total = SECTIONS.reduce((n, [key]) => n + list[key].length, 0);
  const row = (i) => h("li", null,
    h("label", { class: "check" },
      h("input", {
        type: "checkbox", checked: ticked.has(i.name), "data-key": "tick-" + i.name,
        onchange: (e) => {
          ticked[e.target.checked ? "add" : "delete"](i.name);
          localStorage.setItem("ticks", JSON.stringify({ list: list.generated_at, names: [...ticked] }));
        },
      }),
      h("span", null, i.name,
        (i.near_matches || []).length > 0 &&
          h("span", { class: "drift" }, `⚠ Pantry has ${i.near_matches.join(", ")}. Same thing?`))),
    h("span", { class: "qty" }, i.quantity || ""));

  const sections = SECTIONS.map(([key, title]) =>
    (list[key].length > 0 || key !== "untracked") && h("section", { class: "card" },
      h("h2", null, `${title} (${list[key].length})`),
      key === "untracked" && h("p", { class: "muted small" }, "The planner called these staples, but the pantry doesn't track them."),
      list[key].length ? h("ul", { class: "items" }, list[key].map(row)) : h("p", { class: "muted" }, "Nothing needed.")));

  return [
    h("div", { class: "head" },
      h("div", null, h("h1", null, "Shopping list"),
        h("div", { class: "muted small" }, `${plural(total, "item")}, built ${formatDate(list.generated_at)}`)),
      h("div", { class: "row" },
        !list.confirmed_at && button("Rebuild", () => act("/api/list", {}, "List rebuilt from the current pantry"), null,
          { disabled: busy || generating || Boolean(job), title: "Use this if the pantry changed since the list was built" }),
        button("Copy list", copyList),
        !list.confirmed_at && goTo("confirm", "Next: confirm order", "primary"))),
    orderCard(),
    h("div", { class: "grid" }, sections[0], h("div", { class: "stack" }, sections.slice(1))),
    list.skipped.length > 0 && h("details", { class: "card" },
      h("summary", null, `${plural(list.skipped.length, "staple")} already on hand`),
      h("p", { class: "muted" }, list.skipped.join(", "))),
  ];
}

function categorySelect(props, selected) {
  return h("select", { "aria-label": "Category", ...props },
    h("option", { value: "" }, "No category"),
    state.categories.map((c) => h("option", { value: c, selected: c === selected }, c)));
}

function confirmStep() {
  const { plan, list, generating } = state;
  if (!plan) return needsPlan();
  if (!list) return h("div", { class: "card" }, h("p", null, "Build the shopping list first."), goTo("shop", "Go to Shop", "primary"));

  const names = list.restock.map((i) => i.name);
  const out = [h("div", { class: "card" },
    h("h1", null, list.confirmed_at ? "Order confirmed" : "Confirm your order"),
    list.confirmed_at
      ? h("p", { class: "muted" }, `Confirmed ${formatDate(list.confirmed_at)}. If the store was out of something, mark it out in the Pantry tab.`)
      : [h("p", { class: "muted" }, names.length
          ? `Once you've ordered, this marks ${plural(names.length, "staple")} as in stock:`
          : "No staples to restock this time. Confirming closes the order."),
        names.length > 0 && h("p", null, names.join(", "))],
    h("div", { class: "row" }, list.confirmed_at
      ? !state.recorded && goTo("feedback", "Next: feedback", "primary")
      : button("Confirm order", () => act("/api/confirm", {}, "Order confirmed"), "primary", { disabled: busy || generating })))];

  const drift = [...list.fresh, ...list.untracked].filter((i) => (i.near_matches || []).length);
  if (drift.length) out.push(h("section", { class: "card" },
    h("h2", null, "Same as something in your pantry?"),
    h("p", { class: "muted small" }, "These names are close to a pantry staple. If you bought the same thing, mark the staple in stock."),
    h("ul", { class: "items" }, drift.map((i) => h("li", null, h("span", null, i.name),
      h("span", { class: "row" }, i.near_matches.map((key) => {
        const entry = state.pantry[key];
        if (!entry) return null;
        return entry.status === "have"
          ? h("span", { class: "muted small" }, `✓ ${key} in stock`)
          : button(`Mark ${key} in stock`, () => act("/api/pantry/set", { name: key, status: "have" }, `${key} is in stock`), "compact");
      })))))));

  if (list.untracked.length) out.push(h("section", { class: "card" },
    h("h2", null, "Start tracking these?"),
    h("p", { class: "muted small" }, "Add any that are real staples. Skip ones your pantry already tracks under another name."),
    h("ul", { class: "items" }, list.untracked.map((i) => {
      if (state.pantry[i.name]) return h("li", null, h("span", null, i.name), h("span", { class: "muted small" }, "✓ tracked"));
      const select = categorySelect({ "aria-label": `Category for ${i.name}` });
      return h("li", null, h("span", null, i.name), h("span", { class: "row" }, select,
        button("Add to pantry", () => act("/api/pantry/add", { name: i.name, category: select.value }, `${i.name} added`), "compact")));
    }))));
  return out;
}

function feedbackStep() {
  const { plan, recorded, orders, generating } = state;
  if (!plan) return needsPlan();
  if (recorded) return h("div", { class: "card" },
    h("h1", null, "Order recorded"),
    h("p", null, orders[orders.length - 1].feedback || "Saved without a comment."),
    goTo("plan", "Plan the next order", "primary"));

  const save = async (text) => {
    if (await act("/api/feedback", { text }, "Order saved to your history")) { draft = ""; render(); }
  };
  const saveButton = button("Save order", () => save(draft), "primary", { disabled: busy || generating || !draft.trim() });
  return h("div", { class: "card" },
    h("h1", null, "How did the order go?"),
    h("p", { class: "muted" }, plan.meals.map((m) => m.name).join(" · ")),
    h("textarea", {
      "aria-label": "Feedback", "data-key": "feedback", value: draft,
      placeholder: "What worked, what didn't, what to change next time",
      oninput: (e) => { draft = e.target.value; saveButton.disabled = busy || generating || !draft.trim(); },
    }),
    h("div", { class: "row" }, saveButton,
      button("Save without a comment", () => {
        if (confirm("Save this order without a comment? You can't add one later here.")) save("");
      }, null, { disabled: busy || generating })));
}

const modelName = (id) => state.models.find((m) => m.id === id).name;

// ---- first run and API key --------------------------------------------------

// Which written answers are still word for word the example ones.
function exampleFields() {
  const mine = state.profile, example = state.example;
  const same = [["about", "Overall preferences"], ["targets", "Daily targets"], ["snacks", "Example snacks"]]
    .filter(([k]) => mine[k] && mine[k] === example[k]).map(([, label]) => label);
  const meals = mine.meal_types.some((t) => t.examples && example.meal_types.some((e) => e.examples === t.examples));
  return meals ? [...same, "Example meals"] : same;
}

function copyButton(label, text) {
  return button(label, async () => {
    try { await navigator.clipboard.writeText(text); toast("Copied"); }
    catch { toast("Couldn't copy. Select the text and press Ctrl+C.", true); }
  }, "compact");
}

function keyForm() {
  const save = async (e) => {
    e.preventDefault();
    if (await act("/api/key", { key: keyDraft }, "Connected to Claude")) { keyDraft = ""; render(); }
  };
  return h("form", { onsubmit: save },
    h("label", { class: "field" }, h("span", null, state.has_key ? "Replace the key" : "Paste your Claude API key"),
      h("span", { class: "muted small" }, "It starts with sk-ant-. It's saved on this computer and sent only to Claude."),
      h("input", { type: "password", autocomplete: "off", value: keyDraft, disabled: busy, "data-key": "api-key",
        oninput: (e) => { keyDraft = e.target.value; } })),
    h("button", { type: "submit", disabled: busy }, busy ? "Checking…" : "Check and save key"));
}

function welcomeView() {
  welcome ||= { profile: structuredClone(state.example), have: new Set() };
  const p = welcome.profile;
  const number = (label, at, key, min, max, name, props) => h("label", { class: "field" }, h("span", null, label),
    h("input", { type: "number", min, max, value: at[key], disabled: busy, "data-key": name, ...props,
      oninput: (e) => { at[key] = e.target.value === "" ? null : Number(e.target.value); } }));
  const staples = Object.keys(state.pantry).length ? {} : state.common_staples;
  const finish = async () => {
    if (!state.has_key && !confirm("You haven't added a Claude API key, so you can't make a plan yet. Finish anyway?")) return;
    if (await act("/api/setup", { profile: p, in_stock: [...welcome.have] }, "You're set up")) {
      welcome = null;
      tab = "preferences";
      render();
      window.scrollTo(0, 0);
    }
  };
  return [
    h("div", { class: "head" }, h("div", null, h("h1", null, "Welcome to MealAgent"),
      h("div", { class: "muted" }, "It plans your meals, writes the grocery list, and learns from what you liked. This takes about five minutes, and you can change everything later."))),
    h("section", { class: "card" }, h("h2", null, "1. Connect to Claude"),
      h("p", { class: "muted small" }, "Claude is the AI that writes your plans. A week's plan cost about 17 cents in testing, charged to the account the key belongs to."),
      state.has_key ? h("p", null, "✓ Connected") : keyForm()),
    h("section", { class: "card" }, h("h2", null, "2. The basics"),
      h("label", { class: "field" }, h("span", null, "Allergies and foods you can't have"),
        h("span", { class: "muted small" }, "Applies to every meal and snack. Claude can make mistakes, so check labels for anything serious."),
        h("textarea", { class: "short", value: p.restrictions, maxlength: 4000, disabled: busy, "data-key": "w-restrictions",
          placeholder: "e.g. peanut allergy, vegetarian, no pork. Leave blank if there are none.",
          oninput: (e) => { p.restrictions = e.target.value; } })),
      h("div", { class: "fields" },
        number("How many days should a grocery order last?", p, "days", 1, 28, "w-days"),
        number("Budget for that order in $ (optional)", p, "budget", 1, 10000, "w-budget", { step: "any" })),
      h("p", { class: "muted small" }, "One serving is one meal for one person. These numbers suit one person for a week, so for two people, double the servings."),
      p.meal_types.map((t, i) => h("div", { class: "fields" },
        number(`${t.name}: how many different meals?`, t, "count", 0, 14, `w-count-${i}`),
        number(`${t.name}: servings of each`, t, "servings", 1, 12, `w-servings-${i}`)))),
    Object.keys(staples).length > 0 && h("section", { class: "card" }, h("h2", null, "3. What's in your kitchen?"),
      h("p", { class: "muted small" }, "Click everything you have. MealAgent won't buy these until you mark them as out."),
      Object.entries(staples).map(([category, names]) => h("div", { class: "field" },
        h("span", null, category[0].toUpperCase() + category.slice(1)),
        h("div", { class: "chips" }, names.map((name) => {
          const have = welcome.have.has(name);
          return h("span", { class: "chip " + (have ? "have" : "out") }, h("button", {
            type: "button", class: "toggle", "data-key": "w-" + name, "aria-pressed": String(have), disabled: busy,
            onclick: () => { have ? welcome.have.delete(name) : welcome.have.add(name); render(); },
          }, `${have ? "✓ " : ""}${name}`));
        }))))),
    h("div", { class: "row" }, button("Finish setup", finish, "primary", { "data-key": "w-finish" }),
      h("span", { class: "muted small" }, "Next you'll see your preferences, filled in with an example to edit.")),
  ];
}

// ---- preferences -----------------------------------------------------------

function preferencesView() {
  const p = answers();
  const locked = busy || state.generating;
  // Typing only updates the draft; anything that changes the layout re-renders.
  const change = (redraw, edit) => {
    const first = !prefs;
    if (first) prefs = structuredClone(state.profile);
    edit(prefs);
    if (redraw || first) render();
  };
  // get(p) finds the object holding `key`, in the draft or the saved answers.
  const input = (get, key, props) => h("input", { type: "text", value: get(p)[key] ?? "", disabled: locked, ...props,
    oninput: (e) => {
      const raw = e.target.value;
      const value = props.type !== "number" ? raw : raw === "" ? null : Number(raw);
      change(false, (d) => { get(d)[key] = value; });
    } });
  const text = (get, key, dataKey, label, hint, placeholder) => h("label", { class: "field" },
    h("span", null, label), hint && h("span", { class: "muted small" }, hint),
    h("textarea", { class: "short", value: get(p)[key], maxlength: 4000, placeholder, disabled: locked, "data-key": dataKey,
      oninput: (e) => change(false, (d) => { get(d)[key] = e.target.value; }) }));
  const field = (label, control) => h("label", { class: "field" }, h("span", null, label), control);
  const top = (d) => d;
  const model = (key, cost, label, hint) => h("label", { class: "field" }, h("span", null, label),
    h("span", { class: "muted small" }, hint),
    h("select", { "data-key": "p-" + key, disabled: locked, onchange: (e) => { const id = e.target.value; change(true, (d) => { d[key] = id; }); } },
      state.models.map((m) => h("option", { value: m.id, selected: m.id === p[key] },
        `${m.name} (${m[cost] < 0.005 ? "under $0.01" : `about $${m[cost].toFixed(2)}`})`))));

  const mealType = (_, i) => {
    const at = (d) => d.meal_types[i];
    const k = (name) => `type-${i}-${name}`;
    return h("section", { class: "card" },
      h("div", { class: "fields" },
        field("Meal type", input(at, "name", { maxlength: 60, "data-key": k("name"), placeholder: "e.g. Quick meals" })),
        field("Meals per order", input(at, "count", { type: "number", min: 0, max: 14, "data-key": k("count") })),
        field("Servings per meal", input(at, "servings", { type: "number", min: 1, max: 12, "data-key": k("servings") }))),
      text(at, "style", k("style"), "Cooking style and preferences", null, "e.g. one pot, under 30 minutes, not much chopping"),
      text(at, "needs", k("needs"), "Dietary needs", "Such as calories or protein. Put allergies in About you, so they cover everything.", null),
      text(at, "price", k("price"), "Price guide and other requests", null, "e.g. about $5 a serving"),
      text(at, "examples", k("examples"), "Example meals", null, "Meals you've enjoyed, one per line"),
      button("Remove this meal type", () => {
        if (confirm(`Remove ${at(p).name || "this meal type"}?`)) change(true, (d) => d.meal_types.splice(i, 1));
      }, "compact", { disabled: locked }));
  };

  const alwaysBuy = (_, i) => {
    const at = (d) => d.always_buy[i];
    return h("div", { class: "row pair" },
      input(at, "name", { class: "grow", maxlength: 100, "aria-label": "Item", placeholder: "e.g. whole milk", "data-key": `always-${i}-name` }),
      input(at, "amount", { maxlength: 60, "aria-label": "Amount", placeholder: "e.g. 4L", "data-key": `always-${i}-amount` }),
      button("Remove", () => change(true, (d) => d.always_buy.splice(i, 1)), "compact", { disabled: locked }));
  };

  const save = async () => {
    // A row left completely blank isn't an answer.
    const profile = { ...prefs, always_buy: prefs.always_buy.filter((a) => a.name.trim() || a.amount.trim()) };
    if (await act("/api/preferences", { profile }, "Preferences saved")) { prefs = null; ask = null; render(); }
  };
  const actions = () => h("div", { class: "row" },
    prefs && button("Discard changes", () => { if (confirm("Discard your unsaved changes?")) { prefs = null; render(); } }, null, { disabled: locked }),
    button("Save", save, "primary", { disabled: locked || !prefs }));

  return [
    h("div", { class: "head" },
      h("div", null, h("h1", null, "Preferences"),
        h("div", { class: "muted small" }, "Used for every order. Only the numbers are required, but more detail gives better plans.")),
      actions()),
    !state.orders.length && exampleFields().length > 0 && h("div", { class: "note" },
      h("strong", null, "These are example answers"),
      h("p", null, `They show how much detail helps. Change them to suit you, especially if something doesn't fit your allergies or diet. Still the example: ${exampleFields().join(", ")}.`),
      button("Plan my first order", () => { tab = "order"; render(); }, "compact", { disabled: Boolean(prefs) })),
    state.generating && h("div", { class: "note" }, "A plan is being generated. You can edit these when it's done."),
    h("section", { class: "card" }, h("h2", null, "About you"),
      h("div", { class: "fields" },
        field("How long does an order usually last? (days)", input(top, "days", { type: "number", min: 1, max: 28, "data-key": "p-days" })),
        field("Budget for that order in $ (optional)", input(top, "budget", { type: "number", min: 1, step: "any", "data-key": "p-budget" }))),
      h("p", { class: "muted small" }, "Meal counts, amounts and budget on this page are for an order of that length. Shorter and longer orders are scaled from it."),
      text(top, "restrictions", "p-restrictions", "Allergies and foods you can't have",
        "Applies to every meal and snack. Claude can make mistakes, so check labels for anything serious.", "e.g. peanut allergy, no pork"),
      text(top, "about", "p-about", "Overall preferences", "Who you're feeding, how you like to eat, what the plan should leave out.", null),
      text(top, "targets", "p-targets", "Daily targets", null, "e.g. 2,200 kcal and 90 g of protein")),
    h("h2", null, "Meals"),
    p.meal_types.map(mealType),
    p.meal_types.length < 8 && h("p", null, button("Add a meal type", () => change(true, (d) => d.meal_types.push(
      { name: "", count: 2, servings: 2, style: "", needs: "", price: "", examples: "" })), null, { disabled: locked, "data-key": "add-type" })),
    h("section", { class: "card" }, h("h2", null, "Other groceries"),
      h("div", { class: "field" }, h("span", null, "Always buy"),
        h("span", { class: "muted small" }, "Exact items and amounts for every order. Anything your pantry tracks is bought only when it's out."),
        p.always_buy.map(alwaysBuy),
        h("div", null, button("Add an item", () => change(true, (d) => d.always_buy.push({ name: "", amount: "" })), "compact",
          { disabled: locked, "data-key": "add-always" }))),
      text(top, "snacks", "p-snacks", "Example snacks", "Shows your taste. Not everything here is bought each time.", null),
      text(top, "snack_amount", "p-snack-amount", "How much to get, and price range", null, "e.g. four or five snacks, about $25 in total")),
    h("section", { class: "card" }, h("h2", null, "Claude API key"),
      h("p", { class: "muted small" }, state.has_key ? "✓ A key is saved on this computer." : "Add a key to make plans."),
      state.has_key ? h("details", { open: keyDraft !== "" }, h("summary", { "data-key": "key-open" }, "Use a different key"), keyForm()) : keyForm()),
    h("section", { class: "card" }, h("h2", null, "Claude models"),
      h("p", { class: "muted small" }, "Prices are rough estimates for one use: planning a 7-day order, or matching a list of about 15 items. Longer orders and lists cost more. Filling a cart sometimes needs a second matching."),
      h("div", { class: "fields" },
        model("planning_model", "planning_cost", "Meal planning", "Chooses the meals and amounts. Opus 5.6 wasted the least food in testing."),
        model("matching_model", "matching_cost", "Grocery matching", "Picks a store product for each item on your list."))),
    actions(),
  ];
}

// ---- pantry ----------------------------------------------------------------

function pantryGroups() {
  const q = query.trim().toLowerCase();
  const groups = {};
  for (const [name, item] of Object.entries(state.pantry).sort(([a], [b]) => a.localeCompare(b))) {
    if (q && !name.includes(q)) continue;
    if (filter !== "all" && item.status !== filter) continue;
    (groups[item.category || "uncategorized"] ||= []).push([name, item.status]);
  }
  const cats = Object.keys(groups).sort();
  if (!cats.length) return [h("p", { class: "muted" }, "No staples match.")];
  return cats.map((cat) => h("section", { class: "card" },
    h("h2", null, cat[0].toUpperCase() + cat.slice(1)),
    h("div", { class: "chips" }, groups[cat].map(([name, status]) => {
      const have = status === "have";
      return h("span", { class: "chip " + status },
        h("button", {
          type: "button", class: "toggle", "data-key": "item-" + name, "aria-pressed": String(have),
          title: have ? "In stock. Click to mark out" : "Out. Click to mark in stock",
          onclick: () => act("/api/pantry/set", { name, status: have ? "out" : "have" }),
        }, `${have ? "✓" : "✗"} ${name}`),
        managing && h("button", {
          type: "button", class: "x", "aria-label": `Remove ${name}`,
          onclick: () => { if (confirm(`Stop tracking ${name}?`)) act("/api/pantry/remove", { name }, `${name} removed`); },
        }, "Remove"));
    }))));
}

function pantryView() {
  const items = Object.values(state.pantry);
  const out = items.filter((i) => i.status === "out").length;
  const groups = h("div", null, pantryGroups());
  // Only the groups re-render while typing, so the search box keeps its cursor.
  const redraw = () => groups.replaceChildren(...pantryGroups());
  return [
    h("div", { class: "head" },
      h("div", null, h("h1", null, "Pantry"),
        h("div", { class: "muted small" }, `${items.length - out} in stock, ${out} out. Click a staple to switch it.`)),
      button(managing ? "Done removing" : "Remove items", () => { managing = !managing; render(); }, null,
        { "aria-pressed": String(managing), "data-key": "manage" })),
    h("div", { class: "row card" },
      h("input", { type: "search", class: "grow", placeholder: "Search staples", "aria-label": "Search staples",
        "data-key": "search", value: query, oninput: (e) => { query = e.target.value; redraw(); } }),
      h("select", { "aria-label": "Show", "data-key": "filter", onchange: (e) => { filter = e.target.value; redraw(); } },
        [["all", "All"], ["have", "In stock"], ["out", "Out"]].map(([v, l]) => h("option", { value: v, selected: v === filter }, l)))),
    groups,
    h("form", { class: "card", onsubmit: async (e) => {
      e.preventDefault();
      const name = addDraft.name.trim();
      if (name && await act("/api/pantry/add", { name, category: addDraft.category }, `${name} added`)) {
        addDraft = { name: "", category: "" };
        render();
      }
    } },
      h("h2", null, "Add a staple"),
      h("div", { class: "row" },
        h("input", { class: "grow", required: true, placeholder: "e.g. miso paste", "aria-label": "Staple name",
          "data-key": "add-name", value: addDraft.name, oninput: (e) => { addDraft.name = e.target.value; } }),
        categorySelect({ "data-key": "add-cat", onchange: (e) => { addDraft.category = e.target.value; } }, addDraft.category),
        h("button", { type: "submit", class: "primary", disabled: busy }, "Add"))),
  ];
}

// ---- history ---------------------------------------------------------------

function historyView() {
  const orders = state.orders.map((o, i) => ({ ...o, n: i + 1 })).reverse();
  return [
    h("div", { class: "head" }, h("h1", null, "History")),
    !orders.length && h("p", { class: "muted" }, "Orders appear here once you save feedback."),
    orders.map((w) => h("article", { class: "card" },
      h("h2", null, `Order ${w.n}`, h("span", { class: "muted small" }, `  ${formatDate(w.planned_on)}, ${plural(w.days, "day")}`)),
      h("ul", null, (w.meals || []).map((m) => h("li", null, m))),
      h("p", { class: "note" }, w.feedback || "No feedback recorded."),
      h("details", null, h("summary", null, "Planner notes and other items"),
        h("p", null, w.notes || "No notes."),
        (w.other_items || []).length > 0 && h("p", { class: "muted" }, "Also bought: " + w.other_items.join(", "))))),
  ];
}

// ---- render ----------------------------------------------------------------

function render() {
  const active = document.activeElement;
  const key = active && active.dataset ? active.dataset.key : null;
  const caret = active && (active.tagName === "TEXTAREA" || active.type === "text") ? active.selectionStart : null;

  const welcoming = state && !state.profile_saved;
  document.getElementById("quit").replaceChildren(...(state && !closed
    ? [button("Close MealAgent", quit, "compact", { "data-key": "quit" })] : []));
  document.getElementById("tabs").replaceChildren(...(welcoming || closed ? [] : TABS).map(([id, label]) => h("button", {
    type: "button", "data-key": "tab-" + id, "aria-current": id === tab ? "page" : null,
    onclick: () => { tab = id; step = null; render(); },
  }, label)));

  const main = document.getElementById("main");
  if (closed) {
    main.replaceChildren(h("h1", null, "MealAgent is closed"), h("p", null, "You can close this tab. Open MealAgent from its icon when you need it again."));
    return;
  }
  if (!state) {
    main.replaceChildren(loadError
      ? h("div", { class: "note bad", role: "alert" }, loadError)
      : h("p", { class: "muted" }, "Loading…"));
    return;
  }
  const view = welcoming ? welcomeView()
    : { order: orderView, preferences: preferencesView, pantry: pantryView, history: historyView }[tab]();
  main.replaceChildren(...[view].flat(Infinity).filter(Boolean));

  if (key) {
    const again = document.querySelector(`[data-key="${CSS.escape(key)}"]`);
    if (again) {
      again.focus({ preventScroll: true });
      if (caret != null) again.setSelectionRange(caret, caret);
    }
  }
}

refresh();
window.addEventListener("focus", refresh);      // pick up changes made from the CLI
setInterval(() => { if (state && state.generating) refresh(); }, 2000);
