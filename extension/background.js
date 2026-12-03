// Job Radar Collector: runs the saved searches on Google in this browser, one page
// at a time at a human pace, and posts each page of results to the local Job Radar
// server. It never solves or skips CAPTCHAs: if Google shows one, the run pauses,
// the tab comes to the front, and it waits for you to solve it.

const ALLOWED_APIS = ["http://localhost:8000", "http://127.0.0.1:8000"];
const CAPTCHA_WAIT_MS = 10 * 60 * 1000;   // give up on a CAPTCHA after 10 minutes
const PAGE_LOAD_TIMEOUT_MS = 30 * 1000;

let running = false;
let stopRequested = false;
let lastStatus = "Idle";

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg.cmd === "run") {
    if (!ALLOWED_APIS.includes(msg.api)) {
      sendResponse({ ok: false, error: "Unknown Job Radar address: " + msg.api });
    } else if (running) {
      sendResponse({ ok: false, error: "A run is already in progress" });
    } else {
      runAll(msg.api);
      sendResponse({ ok: true });
    }
  } else if (msg.cmd === "stop") {
    stopRequested = true;
    sendResponse({ ok: true, running });
  } else if (msg.cmd === "state") {
    sendResponse({ running, status: lastStatus });
  }
  return false;
});

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const randMs = (minS, maxS) => 1000 * (minS + Math.random() * Math.max(0, maxS - minS));

async function api(base, path, body) {
  const r = await fetch(base + path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!r.ok) throw new Error(`${path}: HTTP ${r.status} ${await r.text()}`);
  return r.json();
}

function googleUrl(search, page) {
  const p = new URLSearchParams({
    q: search.query,
    hl: "en",
    pws: "0",        // no personalisation
    filter: "0",     // include results Google would hide as "similar"
    start: String(page * 10),
  });
  if (search.tbs) p.set("tbs", search.tbs);
  return "https://www.google.com/search?" + p.toString();
}

function waitForLoad(tabId) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => { cleanup(); reject(new Error("Page load timed out")); }, PAGE_LOAD_TIMEOUT_MS);
    function listener(id, info) {
      if (id === tabId && info.status === "complete") { cleanup(); resolve(); }
    }
    function cleanup() { clearTimeout(timer); chrome.tabs.onUpdated.removeListener(listener); }
    chrome.tabs.onUpdated.addListener(listener);
  });
}

async function navigate(tabId, url) {
  const loaded = waitForLoad(tabId);
  await chrome.tabs.update(tabId, { url });
  await loaded;
}

// Injected into the Google results page. Must be self-contained.
function scrapeGoogle() {
  const href = location.href;
  if (href.includes("/sorry/") || location.hostname.startsWith("consent.") ||
      document.querySelector("form#captcha-form, #recaptcha, iframe[src*='recaptcha']")) {
    return { blocked: true, results: [], hasNext: false };
  }
  const out = [];
  const seen = new Set();
  for (const h3 of document.querySelectorAll("#search a h3, #rso a h3")) {
    const a = h3.closest("a");
    if (!a) continue;
    let url = a.href;
    try {
      const u = new URL(url);
      if (u.hostname.endsWith("google.com") && (u.pathname === "/url" || u.pathname === "/goto")) {
        const real = u.searchParams.get("q") || u.searchParams.get("url");
        if (real && real.startsWith("http")) url = real;
      }
    } catch (e) { continue; }
    if (!url.startsWith("http") || seen.has(url)) continue;
    seen.add(url);
    const block = a.closest("div.MjjYud, div.g, div[data-hveid]") || a.parentElement;
    const title = h3.innerText.trim();
    let text = block ? block.innerText : "";
    text = text.replace(title, "").replace(/\s+/g, " ").trim();
    const age = text.match(/(\d+\s+(?:minutes?|mins?|hours?|days?|weeks?)\s+ago)/i);
    const cite = block ? block.querySelector("cite") : null;
    out.push({ url, title, snippet: text.slice(0, 500), date: age ? age[1] : "",
               displayed: cite ? cite.innerText.trim() : "" });
  }
  const hasNext = !!document.querySelector("#pnnext, a[aria-label='Next page'], a[aria-label='Next']");
  return { blocked: false, results: out, hasNext };
}

async function scrape(tabId) {
  const [res] = await chrome.scripting.executeScript({ target: { tabId }, func: scrapeGoogle });
  return res.result;
}

async function waitForHuman(base, runId, tabId) {
  const tab = await chrome.tabs.get(tabId);
  await chrome.tabs.update(tabId, { active: true });
  await chrome.windows.update(tab.windowId, { focused: true });
  await status(base, runId, "Google is asking you to confirm you're human. Solve it in the Google tab; the run continues by itself.");
  const until = Date.now() + CAPTCHA_WAIT_MS;
  while (Date.now() < until && !stopRequested) {
    await sleep(3000);
    try {
      const r = await scrape(tabId);
      if (!r.blocked && r.results !== undefined && (await chrome.tabs.get(tabId)).url.includes("/search")) return r;
    } catch (e) { /* page is navigating; try again */ }
    await status(base, runId, "Waiting for you to solve Google's check…");
  }
  return null;
}

async function status(base, runId, message) {
  lastStatus = message;
  try { await api(base, `/api/runs/${runId}/status`, { message }); } catch (e) { /* not fatal */ }
}

async function runAll(base) {
  running = true;
  stopRequested = false;
  const errors = [];
  let runId = null;
  let tabId = null;
  try {
    const plan = await api(base, "/api/runs/start", {});
    runId = plan.run_id;
    const tab = await chrome.tabs.create({ url: "about:blank", active: false });
    tabId = tab.id;
    const total = plan.searches.length;

    for (let i = 0; i < total && !stopRequested; i++) {
      const s = plan.searches[i];
      const seen = new Set();
      for (let page = 0; page < plan.max_pages && !stopRequested; page++) {
        await status(base, runId, `Search ${i + 1} of ${total}, page ${page + 1}`);
        let r;
        try {
          await navigate(tabId, googleUrl(s, page));
          r = await scrape(tabId);
        } catch (e) {
          errors.push(`${s.query} (page ${page + 1}): ${e.message}`);
          await api(base, `/api/runs/${runId}/page`, { search_id: s.id, page: page + 1, results: [], last: true });
          break;
        }
        if (r.blocked) {
          r = await waitForHuman(base, runId, tabId);
          if (!r) {
            errors.push("Stopped: Google's human check was not solved in time.");
            stopRequested = true;
            break;
          }
        }
        const fresh = r.results.filter((x) => !seen.has(x.url));
        fresh.forEach((x) => seen.add(x.url));
        // Stop paging when Google has no next page, a page is clearly the tail,
        // or a page repeats what we already have.
        const last = !r.hasNext || r.results.length < 5 || fresh.length === 0 || page === plan.max_pages - 1;
        await api(base, `/api/runs/${runId}/page`, { search_id: s.id, page: page + 1, results: fresh, last });
        if (last) break;
        await sleep(randMs(plan.delay_min, plan.delay_max));
      }
      if (i < total - 1 && !stopRequested) await sleep(randMs(plan.delay_min, plan.delay_max));
    }
  } catch (e) {
    errors.push(String(e.message || e));
  } finally {
    if (runId !== null) {
      try { await api(base, `/api/runs/${runId}/finish`, { errors, stopped: stopRequested }); }
      catch (e) { /* server gone; nothing else to do */ }
    }
    if (tabId !== null) { try { await chrome.tabs.remove(tabId); } catch (e) { /* already closed */ } }
    lastStatus = stopRequested ? "Stopped" : "Finished";
    running = false;
  }
}
