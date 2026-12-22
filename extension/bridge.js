"use strict";

// Runs on the MealAgent page. Passes its requests to background.js and the
// answers back. Web pages can't reach an extension directly.

window.addEventListener("message", async (event) => {
  const msg = event.data;
  if (event.source !== window || event.origin !== location.origin) return;
  if (!msg || msg.to !== "mealagent-extension") return;
  let answer;
  try {
    answer = await chrome.runtime.sendMessage({ op: msg.op, args: msg.args });
  } catch {
    answer = { error: "The extension was updated or stopped. Reload this page." };
  }
  window.postMessage({ from: "mealagent-extension", id: msg.id, answer }, location.origin);
});
