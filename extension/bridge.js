// Runs inside the Job Radar page (localhost:8000). It tells the page the extension
// is installed, and passes the page's Run / Stop button presses to the extension.
document.documentElement.dataset.jobradarExtension = chrome.runtime.getManifest().version;

window.addEventListener("message", (event) => {
  if (event.source !== window || !event.data || typeof event.data.type !== "string") return;
  const cmd = { JOBRADAR_RUN: "run", JOBRADAR_STOP: "stop" }[event.data.type];
  if (!cmd) return;
  chrome.runtime.sendMessage({ cmd, api: location.origin }, (reply) => {
    window.postMessage({ type: "JOBRADAR_REPLY", cmd, reply: reply || null,
                         error: chrome.runtime.lastError ? chrome.runtime.lastError.message : null }, "*");
  });
});
