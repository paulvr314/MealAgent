"use strict";

// Drives one Save-On-Foods window on behalf of the MealAgent page. Each request
// is one small step; the page decides what comes next.
//
// Answers:  { ok: true, ... }
//           { needs: "..." }            you have to do something in the store window
//           { error: "...", debug }     this step failed

const STORE = "https://www.saveonfoods.com/";
const APP = "http://127.0.0.1:8765/";
const PAUSE_MS = 1500;          // between page loads: no faster than a person
const LOAD_TIMEOUT_MS = 30000;

const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
const saved = (key) => chrome.storage.session.get(key).then((all) => all[key]);
const save = (values) => chrome.storage.session.set(values);

async function storeTab() {
  const id = await saved("tabId");
  if (id == null) return null;
  try {
    return await chrome.tabs.get(id);
  } catch {
    return null;                // closed
  }
}

async function focusTab(tab) {
  await chrome.tabs.update(tab.id, { active: true });
  await chrome.windows.update(tab.windowId, { focused: true });
}

async function loaded(tabId) {
  const deadline = Date.now() + LOAD_TIMEOUT_MS;
  while (Date.now() < deadline) {
    const tab = await chrome.tabs.get(tabId);
    if (tab.status === "complete") return;
    await sleep(250);
  }
  // Slow trackers can keep a usable page "loading"; let store.js decide.
}

// Ask store.js, waiting for it to be injected after a navigation.
async function ask(tabId, op, args) {
  let failure;
  for (let i = 0; i < 20; i++) {
    try {
      return await chrome.tabs.sendMessage(tabId, { op, args });
    } catch (e) {
      failure = e;
      await sleep(400);
    }
  }
  return { needs: "MealAgent can't read the store window. Make sure it shows saveonfoods.com, then continue.",
           detail: String(failure) };
}

async function go(tabId, url) {
  await sleep(PAUSE_MS);
  await chrome.tabs.update(tabId, { url });
  await sleep(300);             // let the tab leave its old "complete" state
  await loaded(tabId);
}

// Show the results for a search. The site's address for a search isn't
// documented, so the first one goes through its search box and the rest reuse
// the address that produced.
async function showResults(tabId, query) {
  const template = await saved("template");
  if (template) {
    await go(tabId, template.replace("QUERY", encodeURIComponent(query)));
    return ask(tabId, "ready");
  }
  const ready = await ask(tabId, "ready");
  if (!ready.ok) return ready;
  const typed = await ask(tabId, "type", { query });
  if (!typed.ok) return typed;

  const deadline = Date.now() + 15000;
  while (Date.now() < deadline) {
    await sleep(500);
    const { url } = await chrome.tabs.get(tabId);
    const found = makeTemplate(url, query);
    if (found) {
      await save({ template: found });
      await loaded(tabId);
      return ask(tabId, "ready");
    }
  }
  return { error: "The store's search box didn't open a results page.",
           debug: (await ask(tabId, "describe")).debug };
}

function makeTemplate(url, query) {
  if (!url || !url.startsWith(STORE)) return null;
  const spellings = [encodeURIComponent(query), encodeURIComponent(query).replace(/%20/g, "+")];
  for (const text of spellings) {
    // Only after "?" or as a whole path part, so "/rsid/12" can't match "1".
    const at = url.search(new RegExp(`[=/]${text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?=$|[&/?#])`, "i"));
    if (at >= 0) return url.slice(0, at + 1) + "QUERY" + url.slice(at + 1 + text.length);
  }
  return null;
}

const ops = {
  async ping() {
    return { ok: true, version: chrome.runtime.getManifest().version };
  },

  async open() {
    let tab = await storeTab();
    if (!tab) {
      const win = await chrome.windows.create({ url: STORE, focused: true, width: 1200, height: 900 });
      tab = win.tabs[0];
      await save({ tabId: tab.id });
    } else {
      await focusTab(tab);
    }
    // The store may have changed, and its address holds the store number.
    await chrome.storage.session.remove("template");
    await loaded(tab.id);
    return ask(tab.id, "ready");
  },

  async search({ query }) {
    const tab = await storeTab();
    if (!tab) return { error: "The store window was closed. Start again." };
    const shown = await showResults(tab.id, query);
    return shown.ok ? ask(tab.id, "read", { query }) : shown;
  },

  async add({ query, id, count }) {
    const tab = await storeTab();
    if (!tab) return { error: "The store window was closed. Start again." };
    const shown = await showResults(tab.id, query);
    if (!shown.ok) return shown;
    const answer = await ask(tab.id, "add", { id, count });
    // You may switch store, pickup or delivery now, which changes the address.
    if (answer.needs) await chrome.storage.session.remove("template");
    return answer;
  },

  async cart() {
    const tab = await storeTab();
    if (!tab) return { error: "The store window was closed. Your cart is still in your account." };
    await focusTab(tab);
    return ask(tab.id, "cart");
  },
};

chrome.runtime.onMessage.addListener((msg, sender, respond) => {
  if (!sender.url || !sender.url.startsWith(APP) || !Object.hasOwn(ops, msg.op)) return false;
  ops[msg.op](msg.args || {})
    .catch((e) => ({ error: `The extension hit a problem: ${e.message}` }))
    .then(respond);
  return true;                  // answer comes later
});
