"use strict";

// All text goes through h() as text nodes, never innerHTML: plan and feedback
// content is model- or user-written.

let state = null;
let loadError = null;
let busy = false;
let tab = "week";
let step = null;                 // null = follow the next step
let draft = "";                  // unsaved feedback, kept across re-renders
let query = "", filter = "all", managing = false;
let addDraft = { name: "", category: "" };
const openMeals = new Set();

const TABS = [["week", "This week"], ["pantry", "Pantry"], ["history", "History"]];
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
    throw new Error("Can't reach MealAgent. Is app.py still running?");
  }
  const data = await res.json();
  if (!res.ok) throw new Error(data.error);
  return data;
}

async function refresh() {
  if (busy) return;
  try {
    const fresh = await request("/api/state");
    if (busy) return;            // an action started meanwhile; its answer is newer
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

async function generate() {
  const unrecorded = state.plan && !state.recorded;
  if (unrecorded && !confirm(
    "This week's plan isn't recorded in your history yet. Generating a new one " +
    "replaces it, and the planner won't know about this week.\n\nReplace it anyway?")) return;
  await act("/api/plan", { force: Boolean(unrecorded) });
}

// ---- this week -------------------------------------------------------------

function stepStatus(id) {
  const s = state;
  if (s.generating) return id === "plan" ? "Generating…" : "";
  if (id === s.next) return id === "plan" && s.recorded ? "Next: new week" : "Next";
  if (id === "plan") return s.plan ? "Done" : "";
  if (id === "shop") return s.list ? "List ready" : "";
  if (id === "confirm") return s.list && s.list.confirmed_at ? "Done" : "";
  return s.recorded ? "Done" : "";
}

function weekView() {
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

function planStep() {
  const { plan, recorded, generating, generation_error: error } = state;
  const out = [h("div", { class: "head" },
    h("div", null,
      h("h1", null, plan ? "Meal plan" : "Plan your week"),
      plan && h("div", { class: "muted small" },
        `Generated ${formatDate(state.planned_on)}${recorded ? ", already in your history" : ""}`)),
    h("div", { class: "row" },
      button(plan ? "Generate new plan" : "Generate plan", generate,
        !plan || recorded ? "primary" : null, { disabled: busy || generating, "data-key": "generate" }),
      plan && !recorded && !generating && state.next === "shop" && goTo("shop", "Next: shopping list", "primary")))];

  if (generating) out.push(h("div", { class: "note", role: "status" }, h("span", { class: "spinner" }),
    "Claude is planning your week. You can keep using the pantry meanwhile."));
  if (error) out.push(h("div", { class: "note bad", role: "alert" }, error));
  if (!plan) {
    out.push(h("p", { class: "muted" },
      "The planner uses your preferences, pantry and past feedback. Each plan makes one paid Claude API call."));
    return out;
  }
  if (state.warnings.length) out.push(h("div", { class: "note warn" },
    h("strong", null, "Worth checking"), h("ul", null, state.warnings.map((w) => h("li", null, w)))));

  const item = (i) => h("li", null, h("span", null, i.name),
    h("span", { class: "qty" }, i.quantity || (i.is_staple ? "staple" : "")));
  out.push(h("div", { class: "grid" }, plan.meals.map((m) => h("section", { class: "card" },
    h("h2", null, m.name),
    h("p", { class: "muted" }, [
      m.estimated_calories && `${m.estimated_calories.toLocaleString()} kcal per serving`,
      m.servings && plural(m.servings, "serving"),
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
          { disabled: busy || generating, title: "Use this if the pantry changed since the list was built" }),
        button("Copy list", copyList),
        !list.confirmed_at && goTo("confirm", "Next: confirm order", "primary"))),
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
          : "No staples to restock this week. Confirming closes the order."),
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
  const { plan, recorded, weeks, generating } = state;
  if (!plan) return needsPlan();
  if (recorded) return h("div", { class: "card" },
    h("h1", null, "Week recorded"),
    h("p", null, weeks[weeks.length - 1].feedback || "Saved without a comment."),
    goTo("plan", "Plan the next week", "primary"));

  const save = async (text) => {
    if (await act("/api/feedback", { text }, "Week saved to your history")) { draft = ""; render(); }
  };
  const saveButton = button("Save week", () => save(draft), "primary", { disabled: busy || generating || !draft.trim() });
  return h("div", { class: "card" },
    h("h1", null, "How did the week go?"),
    h("p", { class: "muted" }, plan.meals.map((m) => m.name).join(" · ")),
    h("textarea", {
      "aria-label": "Feedback", "data-key": "feedback", value: draft,
      placeholder: "What worked, what didn't, what to change next time",
      oninput: (e) => { draft = e.target.value; saveButton.disabled = busy || generating || !draft.trim(); },
    }),
    h("div", { class: "row" }, saveButton,
      button("Save without a comment", () => {
        if (confirm("Save this week without a comment? You can't add one later here.")) save("");
      }, null, { disabled: busy || generating })));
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
  const weeks = state.weeks.map((w, i) => ({ ...w, n: i + 1 })).reverse();
  return [
    h("div", { class: "head" }, h("h1", null, "History")),
    !weeks.length && h("p", { class: "muted" }, "Weeks appear here once you save feedback."),
    weeks.map((w) => h("article", { class: "card" },
      h("h2", null, `Week ${w.n}`, h("span", { class: "muted small" }, `  ${formatDate(w.planned_on)}`)),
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
  const caret = active && active.tagName === "TEXTAREA" ? active.selectionStart : null;

  document.getElementById("tabs").replaceChildren(...TABS.map(([id, label]) => h("button", {
    type: "button", "data-key": "tab-" + id, "aria-current": id === tab ? "page" : null,
    onclick: () => { tab = id; step = null; render(); },
  }, label)));

  const main = document.getElementById("main");
  if (!state) {
    main.replaceChildren(loadError
      ? h("div", { class: "note bad", role: "alert" }, loadError)
      : h("p", { class: "muted" }, "Loading…"));
    return;
  }
  const view = { week: weekView, pantry: pantryView, history: historyView }[tab]();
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
