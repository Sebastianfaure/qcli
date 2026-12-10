"use strict";
// q web: chats live only in this tab's memory. Nothing is stored in the browser except the
// sign-in cookie, and nothing is loaded from anywhere but your own computer.

const $ = (id) => document.getElementById(id);
const log = $("log"), input = $("input"), form = $("composer"), sendBtn = $("send"), micBtn = $("mic");
let messages = [];          // [{role, content}]
let busy = null;            // AbortController while an answer streams

// ------------------------------------------------------------------ markdown (escape first)
function esc(s) {
  return s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function inline(s) {
  return esc(s)
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[^*\w])\*([^*\s][^*]*)\*(?!\w)/g, "$1<em>$2</em>")
    .replace(/(^|[^_\w])_([^_\s][^_]*)_(?!\w)/g, "$1<em>$2</em>");
}
function markdown(text) {
  const out = [], lines = text.split("\n");
  let para = [], list = null, code = null;
  const flushPara = () => { if (para.length) { out.push("<p>" + para.map(inline).join("<br>") + "</p>"); para = []; } };
  const flushList = () => { if (list) { out.push(`<${list.tag}>` + list.items.map((i) => "<li>" + inline(i) + "</li>").join("") + `</${list.tag}>`); list = null; } };
  for (const line of lines) {
    if (code) {
      if (/^\s*```/.test(line)) { out.push(`<pre>${code.lang ? `<span class="lang">${esc(code.lang)}</span>` : ""}<code>${esc(code.lines.join("\n"))}</code></pre>`); code = null; }
      else code.lines.push(line);
      continue;
    }
    let m;
    if ((m = line.match(/^\s*```\s*([\w+#.-]*)/))) { flushPara(); flushList(); code = { lang: m[1], lines: [] }; continue; }
    if ((m = line.match(/^(#{1,6})\s+(.*)/))) { flushPara(); flushList(); out.push(`<h3>${inline(m[2])}</h3>`); continue; }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { flushPara(); flushList(); out.push("<hr>"); continue; }
    if ((m = line.match(/^>\s?(.*)/))) { flushPara(); flushList(); out.push(`<blockquote>${inline(m[1])}</blockquote>`); continue; }
    if ((m = line.match(/^\s*[-*+]\s+(.*)/)) || (m = line.match(/^\s*\d+[.)]\s+(.*)/))) {
      flushPara();
      const tag = /^\s*\d/.test(line) ? "ol" : "ul";
      if (!list || list.tag !== tag) { flushList(); list = { tag, items: [] }; }
      list.items.push(m[1]); continue;
    }
    if (!line.trim()) { flushPara(); flushList(); continue; }
    if (list) { flushList(); }
    para.push(line);
  }
  if (code) out.push(`<pre><code>${esc(code.lines.join("\n"))}</code></pre>`);
  flushPara(); flushList();
  return out.join("");
}

// ------------------------------------------------------------------ page
function scrollDown() { log.scrollTop = log.scrollHeight; }
function add(cls, html) {
  $("empty")?.remove();
  const d = document.createElement("div");
  d.className = "msg " + cls;
  if (html !== undefined) d.innerHTML = html;
  log.appendChild(d);
  scrollDown();
  return d;
}
function human(n) { return n >= 1000 ? (n / 1000).toFixed(1) + "k" : String(n); }
function grow() { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, innerHeight * 0.4) + "px"; }
function setBusy(on) {
  busy = on;
  sendBtn.title = on ? "stop" : "send";
  sendBtn.innerHTML = on
    ? '<svg viewBox="0 0 24 24" width="18" height="18"><rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor"/></svg>'
    : '<svg viewBox="0 0 24 24" width="20" height="20"><path fill="currentColor" d="M3 20.5 21 12 3 3.5v6.6L15 12 3 13.9z"/></svg>';
}

async function api(path, opts = {}) {
  const r = await fetch(path, { ...opts, headers: { "X-Q": "1", ...(opts.headers || {}) } });
  if (r.status === 401) { location.reload(); throw new Error("signed out"); }
  return r;
}

async function init() {
  const info = await (await api("/api/info")).json();
  const model = $("model"), effort = $("effort");
  for (const m of info.models) model.add(new Option(m.key, m.key, false, m.key === info.model));
  for (const e of info.efforts) effort.add(new Option(e, e, false, e === info.effort));
  model.title = (info.models.find((m) => m.key === info.model) || {}).name || "";
  if (!info.models.length) add("bot error", "No models are downloaded on this computer. Run <code>q --pull tiny</code> there.");
  micBtn.hidden = !(info.voice && navigator.mediaDevices && window.MediaRecorder);
}

// ------------------------------------------------------------------ chat
async function send(text) {
  messages.push({ role: "user", content: text });
  add("user").textContent = text;
  const bot = add("bot", '<div class="status">…</div>');
  let answer = "", thinking = "", thinkEl = null;
  const body = document.createElement("div");
  const ctl = new AbortController();
  setBusy(ctl);
  const render = () => {
    bot.replaceChildren(...(thinkEl ? [thinkEl] : []), body);
    body.innerHTML = markdown(answer);
    scrollDown();
  };
  try {
    const r = await api("/api/chat", {
      method: "POST", signal: ctl.signal, headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ messages, model: $("model").value, effort: $("effort").value }),
    });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.statusText);
    const reader = r.body.getReader(), dec = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let nl;
      while ((nl = buf.indexOf("\n")) >= 0) {
        const ev = JSON.parse(buf.slice(0, nl)); buf = buf.slice(nl + 1);
        if (ev.type === "status") { bot.innerHTML = `<div class="status">${esc(ev.text)}</div>`; }
        else if (ev.type === "think") {
          thinking += ev.text;
          if (!thinkEl) { thinkEl = document.createElement("details"); thinkEl.className = "think"; thinkEl.innerHTML = "<summary>thinking</summary><div></div>"; }
          thinkEl.querySelector("div").textContent = thinking;
          thinkEl.querySelector("summary").textContent = `thinking… ${thinking.length} chars`;
          render();
        } else if (ev.type === "text") { answer += ev.text; render(); }
        else if (ev.type === "error") { throw new Error(ev.text); }
        else if (ev.type === "done") {
          if (thinkEl) thinkEl.querySelector("summary").textContent = `thought ${ev.thought} tokens`;
          const s = document.createElement("div");
          s.className = "stats";
          const pct = ev.n_ctx ? Math.round(100 * ev.ctx / ev.n_ctx) : 0;
          s.textContent = `⏱ ${ev.secs}s · ${ev.tokens} tokens · ${ev.tps} tok/s` +
            (ev.n_ctx ? ` · context ${human(ev.ctx)}/${human(ev.n_ctx)} (${pct}%)` : "") + ` · ${ev.effort}`;
          const copy = document.createElement("button");
          copy.textContent = "copy";
          copy.onclick = () => navigator.clipboard?.writeText(answer).then(() => (copy.textContent = "copied"));
          s.appendChild(copy);
          render(); bot.appendChild(s); scrollDown();
        }
      }
    }
    messages.push({ role: "assistant", content: answer });
  } catch (e) {
    messages.pop();  // roll the turn back so a retry starts clean
    if (e.name === "AbortError") {
      if (answer) { messages.push({ role: "user", content: text }, { role: "assistant", content: answer }); render(); bot.insertAdjacentHTML("beforeend", '<div class="stats">stopped</div>'); }
      else bot.innerHTML = '<div class="status">stopped</div>';
    } else {
      bot.innerHTML = `<div class="error">${esc(e.message)}</div>`;
      input.value = input.value || text; grow();
    }
  } finally {
    setBusy(null);
  }
}

form.addEventListener("submit", (e) => {
  e.preventDefault();
  if (busy) { busy.abort(); return; }
  const text = input.value.trim();
  if (!text) return;
  input.value = ""; grow();
  send(text);
});
input.addEventListener("input", grow);
input.addEventListener("keydown", (e) => {
  // Enter sends on a keyboard; on phones the return key adds a line and the button sends
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing && matchMedia("(pointer: fine)").matches) {
    e.preventDefault(); form.requestSubmit();
  }
});
$("new").addEventListener("click", () => {
  if (busy) busy.abort();
  messages = [];
  log.innerHTML = '<div id="empty" class="empty"><img src="/logo.svg" alt="" width="64" height="64"><p>New chat.</p></div>';
  input.focus();
});
$("model").addEventListener("change", (e) => (e.target.title = ""));

// ------------------------------------------------------------------ dictation (transcribed on your computer)
let rec = null;
micBtn.addEventListener("click", async () => {
  if (rec) { rec.stop(); return; }
  let stream;
  try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
  catch { add("bot error", "The microphone isn't available here. Browsers only allow it over HTTPS (use the Tailscale link)."); return; }
  const chunks = [];
  rec = new MediaRecorder(stream);
  rec.ondataavailable = (e) => e.data.size && chunks.push(e.data);
  rec.onstop = async () => {
    stream.getTracks().forEach((t) => t.stop());
    micBtn.classList.remove("recording");
    const type = rec.mimeType || "audio/webm";
    rec = null;
    micBtn.disabled = true;
    const before = input.placeholder;
    input.placeholder = "transcribing…";
    try {
      const r = await api("/api/transcribe", { method: "POST", headers: { "Content-Type": type }, body: new Blob(chunks, { type }) });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error);
      if (j.text) { input.value = (input.value ? input.value.trimEnd() + " " : "") + j.text; grow(); input.focus(); }
    } catch (e) { add("bot error", esc("dictation: " + e.message)); }
    finally { micBtn.disabled = false; input.placeholder = before; }
  };
  rec.start();
  micBtn.classList.add("recording");
});

init().catch((e) => add("bot error", esc(e.message)));
