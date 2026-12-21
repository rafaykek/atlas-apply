/* Fill with Atlas Apply: popup. Connect once (address + token), then pick the application and fill / record. */

const $ = (id) => document.getElementById(id);
const send = (msg) =>
  new Promise((resolve, reject) =>
    chrome.runtime.sendMessage(msg, (r) => {
      if (chrome.runtime.lastError) return reject(new Error(chrome.runtime.lastError.message));
      if (!r || !r.ok) return reject(new Error((r && r.error) || "No answer from the extension"));
      resolve(r.result);
    }),
  );

let tab = null;

function say(el, text, kind = "") {
  el.textContent = text;
  el.className = `msg ${kind}`;
}

function show(section) {
  $("connect").hidden = section !== "connect";
  $("main").hidden = section !== "main";
  $("settings").hidden = section !== "main";
}

async function connectView() {
  const { base, token } = await chrome.storage.local.get(["base", "token"]);
  $("base").value = base || "http://localhost:8000";
  $("token").value = token || "";
  show("connect");
}

$("save").addEventListener("click", async () => {
  const base = $("base").value.trim().replace(/\/+$/, "");
  const token = $("token").value.trim();
  let origin;
  try {
    origin = new URL(base).origin;
  } catch {
    return say($("connect-msg"), "That address isn't a URL (e.g. http://localhost:8000)", "err");
  }
  if (!token.startsWith("atl_")) return say($("connect-msg"), "Paste the token Atlas Apply showed you (it starts with atl_)", "err");
  // Atlas Apply on another machine (e.g. over Tailscale): ask Chrome for access to that address.
  const granted = await chrome.permissions.request({ origins: [`${origin}/*`] }).catch(() => false);
  if (!granted) return say($("connect-msg"), "Chrome needs permission to reach Atlas Apply at that address", "err");
  await chrome.storage.local.set({ base, token });
  try {
    await send({ type: "ping" });
    say($("connect-msg"), "Connected", "ok");
    await mainView();
  } catch (e) {
    say($("connect-msg"), e.message, "err");
  }
});

$("settings").addEventListener("click", connectView);

function renderReport(r) {
  const box = $("report");
  box.hidden = false;
  box.replaceChildren();
  const head = document.createElement("div");
  if (!r.formFound) {
    head.textContent = "No form found on this page. Open the application form (click “Apply” on the posting) and try again.";
    box.append(head);
    return;
  }
  head.innerHTML = "";
  const b = document.createElement("b");
  b.textContent = `Filled ${r.filled} field${r.filled === 1 ? "" : "s"}`;
  head.append(b);
  if (r.uploaded.length) head.append(` · uploaded ${r.uploaded.join(", ")}`);
  box.append(head);
  if (r.problems.length) {
    const p = document.createElement("div");
    p.textContent = "Please do these yourself:";
    p.style.marginTop = "6px";
    const ul = document.createElement("ul");
    for (const f of r.problems) {
      const li = document.createElement("li");
      li.className = `st-${f.status}`;
      li.textContent = `${f.label || f.id}: ${f.status === "not_found" ? "field not found" : f.detail || f.status}`;
      ul.append(li);
    }
    box.append(p, ul);
  } else {
    const ok = document.createElement("div");
    ok.textContent = "Check the form, then submit it yourself.";
    ok.style.marginTop = "6px";
    box.append(ok);
  }
}

function selectedApp() {
  const id = Number($("app").value);
  return Number.isFinite(id) && id > 0 ? id : null;
}

async function mainView() {
  show("main");
  [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  say($("msg"), "");
  $("app").replaceChildren();
  let apps = [];
  try {
    apps = await send({ type: "match", url: tab.url });
  } catch (e) {
    return say($("msg"), e.message, "err");
  }
  for (const a of apps) {
    const o = document.createElement("option");
    o.value = String(a.id);
    o.textContent = `${a.company_name} · ${a.job_title} (${a.status.replace(/_/g, " ")})`;
    o.dataset.unresolved = String(a.unresolved_count);
    $("app").append(o);
  }
  const exact = apps.length && apps[0].match !== "recent";
  $("match-note").textContent = !apps.length
    ? "No prepared application is waiting. Prepare one in Atlas Apply first."
    : exact
      ? "Matched to this page."
      : "This page doesn't match a prepared application; pick the right one.";
  $("fill").disabled = !apps.length;
  $("record").disabled = !apps.length;
  updateUnresolved();
  const { [`report:${tab.id}`]: last } = await chrome.storage.session.get(`report:${tab.id}`);
  if (last) renderReport(last);
}

function updateUnresolved() {
  const o = $("app").selectedOptions[0];
  const n = o ? Number(o.dataset.unresolved) : 0;
  $("unresolved").hidden = !n;
  $("unresolved").textContent = n ? `${n} question${n === 1 ? " is" : "s are"} still unanswered in Atlas Apply; answer ${n === 1 ? "it" : "them"} on the form yourself.` : "";
}
$("app").addEventListener("change", updateUnresolved);

$("fill").addEventListener("click", async () => {
  const id = selectedApp();
  if (!id) return;
  $("fill").disabled = true;
  say($("msg"), "Filling…");
  try {
    const r = await send({ type: "fill", tabId: tab.id, applicationId: id });
    renderReport(r);
    say($("msg"), "");
  } catch (e) {
    say($("msg"), e.message, "err");
  } finally {
    $("fill").disabled = false;
  }
});

async function recordSubmission(force) {
  const id = selectedApp();
  if (!id) return;
  $("record").disabled = true;
  try {
    const r = await send({ type: "record", tabId: tab.id, windowId: tab.windowId, applicationId: id, force });
    if (r.needsConfirm) {
      say($("msg"), "No confirmation message on this page. If the portal did accept it, click again to record it anyway.", "err");
      $("record").textContent = "Record anyway";
      $("record").dataset.force = "1";
      return;
    }
    say($("msg"), `Recorded as submitted${r.screenshot_saved ? " with a screenshot" : ""}.`, "ok");
    $("record").textContent = "I submitted it: record in Atlas Apply";
    delete $("record").dataset.force;
  } catch (e) {
    say($("msg"), e.message, "err");
  } finally {
    $("record").disabled = false;
  }
}
$("record").addEventListener("click", () => recordSubmission(Boolean($("record").dataset.force)));

(async () => {
  const { base, token } = await chrome.storage.local.get(["base", "token"]);
  if (base && token) await mainView();
  else await connectView();
})();
