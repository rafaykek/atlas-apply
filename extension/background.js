/*
 * Fill with Atlas Apply: service worker. Talks to the Atlas Apply API with the token the user pasted, injects the filler into
 * the tab's frames, and records a submission the user made. The popup only sends it messages, so closing the popup
 * mid-fill doesn't stop the fill.
 */

async function settings() {
  const { base, token } = await chrome.storage.local.get(["base", "token"]);
  return { base: (base || "").replace(/\/+$/, ""), token: token || "" };
}

async function api(path, { method = "GET", body, raw = false } = {}) {
  const { base, token } = await settings();
  if (!base || !token) throw new Error("Connect the extension to Atlas Apply first");
  const headers = { Authorization: `Bearer ${token}` };
  if (method !== "GET") headers["X-Atlas-CSRF"] = "1";
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let res;
  try {
    res = await fetch(base + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch {
    throw new Error(`Can't reach Atlas Apply at ${base}. Is it running, and is this the right address?`);
  }
  if (!res.ok) {
    let detail = `Atlas Apply answered ${res.status}`;
    try {
      const j = await res.json();
      if (typeof j.detail === "string") detail = j.detail;
    } catch {
      /* not JSON */
    }
    throw new Error(detail);
  }
  return raw ? res : res.json();
}

function toBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s);
}

async function injectAll(tabId) {
  await chrome.scripting.executeScript({ target: { tabId, allFrames: true }, files: ["content.js"] });
}

const RANK = { filled: 4, error: 3, skipped: 2, not_found: 1 };

/** One report for the whole tab: per field, the best outcome any frame had (the form lives in one of them). */
function merge(results) {
  const frames = results.map((r) => r.result).filter((r) => r && r.form);
  const byId = new Map();
  for (const fr of frames) {
    for (const f of fr.fields) {
      const prev = byId.get(f.id);
      if (!prev || (RANK[f.status] || 0) > (RANK[prev.status] || 0)) byId.set(f.id, { ...f, frame: fr.frame });
    }
  }
  const fields = [...byId.values()];
  return {
    formFound: frames.length > 0,
    frames: frames.map((f) => f.frame),
    fields,
    filled: fields.filter((f) => f.status === "filled").length,
    problems: fields.filter((f) => f.status === "error" || (f.status === "not_found" && f.required)),
    uploaded: fields.filter((f) => f.uploaded).map((f) => f.uploaded),
  };
}

async function fill(tabId, applicationId) {
  const data = await api(`/api/ext/applications/${applicationId}/fill`);
  const files = {};
  for (const [key, meta] of Object.entries(data.files || {})) {
    const res = await api(meta.url, { raw: true });
    files[key] = { name: meta.name, type: res.headers.get("content-type") || "application/pdf", b64: toBase64(await res.arrayBuffer()) };
  }
  data.files = files;
  await injectAll(tabId);
  const results = await chrome.scripting.executeScript({
    target: { tabId, allFrames: true },
    func: (d) => (window.__atlas ? window.__atlas.fill(d) : null),
    args: [data],
  });
  const report = { ...merge(results), application: data.application, unresolved: data.unresolved || [], at: Date.now() };
  await chrome.storage.session.set({ [`report:${tabId}`]: report });
  return report;
}

async function record(tabId, windowId, applicationId, force) {
  await injectAll(tabId);
  const found = await chrome.scripting.executeScript({
    target: { tabId, allFrames: true },
    func: () => (window.__atlas ? window.__atlas.confirmation() : null),
  });
  const text = found.map((r) => r.result).find(Boolean) || "";
  if (!text && !force) return { needsConfirm: true };
  const tab = await chrome.tabs.get(tabId);
  let screenshot = null;
  try {
    screenshot = await chrome.tabs.captureVisibleTab(windowId, { format: "png" });
  } catch {
    /* no screenshot permission on this page; the record still has the URL and text */
  }
  const out = await api(`/api/ext/applications/${applicationId}/submitted`, {
    method: "POST",
    body: { url: tab.url, text, screenshot },
  });
  await chrome.storage.session.remove(`report:${tabId}`);
  return { ...out, text };
}

chrome.runtime.onMessage.addListener((msg, _sender, reply) => {
  const run = async () => {
    switch (msg.type) {
      case "ping":
        return api("/api/ext/ping");
      case "match":
        return api(`/api/ext/match?url=${encodeURIComponent(msg.url)}`);
      case "fill":
        return fill(msg.tabId, msg.applicationId);
      case "record":
        return record(msg.tabId, msg.windowId, msg.applicationId, msg.force);
      default:
        throw new Error(`unknown message ${msg.type}`);
    }
  };
  run().then(
    (result) => reply({ ok: true, result }),
    (e) => reply({ ok: false, error: String((e && e.message) || e) }),
  );
  return true; // async reply
});
