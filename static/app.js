"use strict";
/* واجهة الوكيل — تستقبل أحداث SSE الموحّدة من server.py وتعرضها. */

/* كل طلب غير GET يحمل ترويسة يتحقق منها السيرفر (حماية CSRF) */
const _fetch = window.fetch.bind(window);
window.fetch = (url, opts) => {
  const o = Object.assign({}, opts || {});
  if (o.method && o.method.toUpperCase() !== "GET") o.headers = Object.assign({ "X-Requested-With": "agent-web" }, o.headers || {});
  return _fetch(url, o);
};
async function errMsg(r, fallback) { try { const d = await r.json(); return d.detail || d.error || fallback; } catch { return fallback; } }

const $ = (s) => document.querySelector(s);
const feed = $("#feed"), input = $("#input"), form = $("#form");
const sendBtn = $("#sendBtn"), stopBtn = $("#stopBtn");
const emptyEl = $("#empty");

const S = {
  cid: "", running: false, abort: null, blocks: new Map(),
  file: null, t0: 0, timer: null, gotDone: false, needClarify: false,
  skip: new Set(), hadError: false, got: false, retry: null,
};

/* ---------- قائمة المحادثات (مصدرها السيرفر، مربوطة بحسابك) ---------- */
let convs = [];
async function loadConvs() {
  try { const r = await fetch("/api/convs"); if (r.ok) convs = (await r.json()).convs || []; } catch {}
  renderConvs();
}

/* ---------- أدوات ---------- */
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtSize = (n) => n > 1048576 ? (n / 1048576).toFixed(1) + " MB" : n > 1024 ? Math.round(n / 1024) + " KB" : n + " B";
const nearBottom = () => feed.scrollHeight - feed.scrollTop - feed.clientHeight < 160;
let stick = true;   // هل المستخدم عند أسفل الصفحة؟ (يُحدَّث عند تمريره هو فقط)
feed.addEventListener("scroll", () => { stick = nearBottom(); }, { passive: true });
function scrollDown(force) { if (force) stick = true; if (stick) feed.scrollTop = feed.scrollHeight; }

/* ---------- ماركداون بسيط وآمن ---------- */
function md(src) {
  const blocks = [];
  const pre = (code) => {
    blocks.push(`<div class="pre-wrap"><button type="button" class="copy-btn">نسخ</button><pre><code>${esc(code.replace(/\n$/, ""))}</code></pre></div>`);
    return `\u0000${blocks.length - 1}\u0000`;
  };
  let s = String(src).replace(/```([\w+-]*)\n?([\s\S]*?)```/g, (_, lang, code) => pre(code));
  s = s.replace(/```([\w+-]*)\n?([\s\S]*)$/, (_, lang, code) => pre(code));   // كتلة كود لم تُغلق بعد (أثناء البث)
  s = esc(s);
  const inline = (t) => t
    .replace(/`([^`\n]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[\s(])\*([^*\n]+)\*(?=[\s).,،:؛!؟]|$)/g, "$1<em>$2</em>")
    .replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
    .replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g, '$1<a href="$2" target="_blank" rel="noopener noreferrer">$2</a>');
  const isSep = (l) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(l) && l.includes("-");
  const cells = (l) => l.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
  const lines = s.split("\n");
  const out = []; let list = null;
  const close = () => { if (list) { out.push(`</${list}>`); list = null; } };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]; let m;
    if (line.includes("|") && i + 1 < lines.length && isSep(lines[i + 1]) && line.trim()) {
      close();
      const head = cells(line); i += 2;
      const rows = [];
      while (i < lines.length && lines[i].includes("|") && lines[i].trim()) rows.push(cells(lines[i++]));
      i--;
      out.push('<div class="tablewrap"><table><thead><tr>' + head.map((c) => `<th>${inline(c)}</th>`).join("") + "</tr></thead><tbody>" +
        rows.map((r) => "<tr>" + head.map((_, k) => `<td>${inline(r[k] || "")}</td>`).join("") + "</tr>").join("") + "</tbody></table></div>");
    }
    else if ((m = line.match(/^(#{1,3})\s+(.*)$/))) { close(); out.push(`<h${m[1].length}>${inline(m[2])}</h${m[1].length}>`); }
    else if ((m = line.match(/^\s*[-*•]\s+(.*)$/))) { if (list !== "ul") { close(); out.push("<ul>"); list = "ul"; } out.push(`<li>${inline(m[1])}</li>`); }
    else if ((m = line.match(/^\s*\d+[.)]\s+(.*)$/))) { if (list !== "ol") { close(); out.push("<ol>"); list = "ol"; } out.push(`<li>${inline(m[1])}</li>`); }
    else if ((m = line.match(/^&gt;\s?(.*)$/))) { close(); out.push(`<blockquote>${inline(m[1])}</blockquote>`); }
    else if (/^\u0000\d+\u0000$/.test(line.trim())) { close(); out.push(line.trim()); }
    else if (/^\s*(-{3,}|\*{3,})\s*$/.test(line)) { close(); out.push("<hr>"); }
    else if (!line.trim()) { close(); }
    else { close(); out.push(`<p>${inline(line)}</p>`); }
  }
  close();
  return out.join("").replace(/\u0000(\d+)\u0000/g, (_, i) => blocks[+i]);
}

/* ---------- عرض الكتل ---------- */
function codeBlock(label, text, cls) {
  const d = el("div", "codeblock " + (cls || ""));
  const head = el("div", "cb-label"); head.append(el("span", null, label));
  const cp = el("button", "copy-btn", "نسخ"); cp.type = "button"; head.append(cp);
  d.append(head);
  const pre = el("pre"); pre.textContent = text; d.append(pre);
  return d;
}

function startBlock(ev) {
  let b;
  if (ev.kind === "reasoning") {
    const d = el("details", "card think"); d.open = true;
    const sum = el("summary"); sum.append(el("span", "spinner"), el("span", null, "💭 تفكير الوكيل"), el("span", "count", ""));
    const body = el("div", "body"); const txt = el("div", "think-body"); body.append(txt);
    d.append(sum, body); feed.append(d);
    b = { kind: "reasoning", root: d, txt, count: sum.querySelector(".count"), buf: "" };
  } else if (ev.kind === "text") {
    const d = el("div", "assistant caret"); feed.append(d);
    b = { kind: "text", root: d, buf: "" };
  } else {
    const d = el("details", "card tool"); d.open = true;
    const sum = el("summary"); const lab = el("span", null, "🔧 أداة: "); const nm = document.createElement("bdi"); nm.dir = "ltr"; nm.className = "mono"; nm.textContent = ev.name || "?"; lab.append(nm);
    sum.append(el("span", "spinner"), lab);
    const body = el("div", "body"); d.append(sum, body); feed.append(d);
    b = { kind: "tool", root: d, body };
  }
  S.blocks.set(ev.id, b);
  scrollDown();
}

function addDelta(ev) {
  const b = S.blocks.get(ev.id); if (!b) return;
  b.buf += ev.text;
  if (b.kind === "reasoning") { b.txt.textContent = b.buf; b.count.textContent = b.buf.length.toLocaleString("ar-EG") + " حرف"; }
  else if (b.kind === "text") { b.root.innerHTML = md(b.buf); }
  scrollDown();
}

function toolInput(ev) {
  const b = S.blocks.get(ev.id); if (!b) return;
  const inp = ev.input || {};
  if (inp && typeof inp === "object" && inp.command) {
    b.body.append(codeBlock("COMMAND", String(inp.command), "cmd"));
    const rest = Object.assign({}, inp); delete rest.command;
    if (Object.keys(rest).length) b.body.append(codeBlock("fields", JSON.stringify(rest, null, 1), ""));
  } else if (inp && Object.keys(inp).length) {
    b.body.append(codeBlock("input", JSON.stringify(inp, null, 1), ""));
  }
  scrollDown();
}

function toolOutput(ev) {
  const b = S.blocks.get(ev.id); if (!b) return;
  for (const seg of ev.segments || []) b.body.append(codeBlock("↳ " + seg.label, seg.text, seg.level));
  scrollDown();
}

function toolError(ev) {
  const b = S.blocks.get(ev.id); if (!b) return;
  b.body.append(codeBlock("✗ ERROR", ev.text, "err")); scrollDown();
}

function endBlock(ev) {
  const b = S.blocks.get(ev.id); if (!b) return;
  if (b.kind === "text") { b.root.classList.remove("caret"); b.root.innerHTML = md(b.buf); }
  else {
    b.root.classList.add("done");
    if (b.kind === "reasoning") b.root.open = false;
    if (b.kind === "tool") {
      const long = b.body.querySelectorAll("pre");
      let lines = 0; long.forEach((p) => { lines += p.textContent.split("\n").length; });
      if (lines > 28) b.root.open = false;
    }
  }
}

const FILE_ICON = { apk: "📱", source: "🗂", bundle: "📦", doc: "📄", code: "📝", image: "🖼", other: "📎" };
const FILE_DESC = { apk: "تطبيق أندرويد جاهز للتثبيت", source: "أرشيف — غالباً السورس", bundle: "حزمة نشر Google Play", doc: "ملف نصي", code: "كود مصدري", image: "صورة", other: "ملف" };
function fileCard(ev) {
  if (document.querySelector(`[data-aid="${CSS.escape(ev.artifactId || "")}"]`)) return;
  const c = el("div", "filecard"); c.dataset.aid = ev.artifactId || "";
  c.append(el("div", "ico", FILE_ICON[ev.kind] || "📎"));
  const meta = el("div", "meta");
  const sub = el("div", "fsub", (FILE_DESC[ev.kind] || "ملف") + " · ");
  const sz = document.createElement("bdi"); sz.dir = "ltr"; sz.textContent = fmtSize(ev.sizeBytes || 0); sub.append(sz);
  meta.append(el("div", "fname", ev.filename), sub);
  if (ev.note) meta.append(el("div", "note", ev.note));
  const a = el("a", "btn primary", "تحميل"); a.href = ev.url; a.setAttribute("download", ev.filename || "");
  c.append(meta, a); feed.append(c); scrollDown();
}

/* نسخ الكود (تفويض أحداث) */
feed.addEventListener("click", async (e) => {
  const b = e.target.closest(".copy-btn"); if (!b) return;
  const pre = b.closest(".codeblock, .pre-wrap"); const p = pre && pre.querySelector("pre"); if (!p) return;
  try { await navigator.clipboard.writeText(p.textContent); }
  catch { const r = document.createRange(); r.selectNodeContents(p); const sel = getSelection(); sel.removeAllRanges(); sel.addRange(r); try { document.execCommand("copy"); } catch {} sel.removeAllRanges(); }
  b.textContent = "تم ✓"; setTimeout(() => { b.textContent = "نسخ"; }, 1200);
});

function sysline(text, err) { const d = el("div", "sysline" + (err ? " err" : ""), text); feed.append(d); scrollDown(); }

function userMsg(ev) {
  const d = el("div", "msg-user");
  (ev.files || []).forEach((f) => d.append(el("div", "att", "📎 " + f)));
  d.append(document.createTextNode(ev.text || ""));
  feed.append(d);
}

function clarifyForm(ev) {
  const box = el("form", "clarify"); box.dataset.rid = ev.requestId || "";
  box.append(el("h3", null, `❓ الوكيل يريد معرفة ${(n => n === 1 ? "شيء واحد" : n === 2 ? "شيئين" : n <= 10 ? n + " أشياء" : n + " شيئاً")(ev.questions.length)} قبل أن يبني`));
  ev.questions.forEach((q, i) => {
    const w = el("div", "q"); w.append(el("div", "q-p", `${i + 1}. ${q.prompt}`));
    if (q.choices && q.choices.length) {
      q.choices.forEach((c, j) => {
        const l = el("label", "opt"); const r = document.createElement("input");
        r.type = "radio"; r.name = "q" + i; r.value = c; if (j === 0) r.checked = true;
        l.append(r, el("span", null, c)); w.append(l);
      });
    } else {
      const t = document.createElement("input"); t.type = "text"; t.name = "q" + i; t.placeholder = "إجابتك…"; w.append(t);
    }
    box.append(w);
  });
  const go = el("button", "btn primary", "إرسال الإجابات"); go.type = "submit"; box.append(go);
  box.addEventListener("submit", async (e) => {
    e.preventDefault();
    const answers = {};
    ev.questions.forEach((q, i) => {
      const r = box.querySelector(`input[name="q${i}"]:checked`) || box.querySelector(`input[name="q${i}"]`);
      answers[q.id] = { text: (r && r.value.trim()) || "نعم" };
    });
    box.classList.add("sent"); go.disabled = true; go.textContent = "تم الإرسال";
    try {
      const r = await fetch("/api/clarify", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cid: S.cid, requestId: ev.requestId, answers }) });
      if (!r.ok) throw new Error(await errMsg(r, "HTTP " + r.status));
      runStream("/api/watch/" + S.cid + "?after_clarify=1", { method: "GET" });
    } catch (err) { sysline("فشل إرسال الإجابات: " + err.message, true); box.classList.remove("sent"); go.disabled = false; go.textContent = "إعادة المحاولة"; }
  });
  feed.append(box); scrollDown(true);
}

/* ---------- شريط التقدّم ---------- */
const prog = {
  el: $("#progress"), bar: $("#bar"), n: 0, d: 0, pct: 0, hide: null,
  est() { return 6 + 86 * (1 - Math.exp(-(this.n * 0.6 + this.d * 0.4) / 5)); },   // يقترب من 92% ولا يبلغها
  render(p) { this.pct = Math.max(this.pct, Math.min(100, p)); this.bar.style.width = this.pct + "%"; this.el.setAttribute("aria-valuenow", String(Math.round(this.pct))); },
  start() {
    clearTimeout(this.hide); this.n = this.d = 0; this.pct = 0;
    this.bar.style.transition = "none"; this.bar.style.width = "0%"; void this.bar.offsetWidth; this.bar.style.transition = "";
    this.el.className = "progress"; this.el.hidden = false; this.render(4);
  },
  bump() { this.render(this.est()); },
  creep() { if (this.pct < Math.min(95, this.est() + 5)) this.render(this.pct + 0.12); },   // حركة بطيئة أثناء الخطوات الطويلة
  stop(outcome) {
    clearTimeout(this.hide);
    if (outcome === "ok") { this.el.classList.add("done"); this.render(100); this.hide = setTimeout(() => this.fade(), 1800); }
    else if (outcome === "fail") { this.el.classList.add("fail"); this.hide = setTimeout(() => this.fade(), 4000); }
    else this.fade();
  },
  fade() { clearTimeout(this.hide); this.el.hidden = true; },
};

/* ---------- معالجة الأحداث ---------- */
const SKIPPABLE = new Set(["delta", "tool_input", "tool_output", "tool_error", "end"]);
function handle(ev) {
  const id = ev.id;
  // تجاهل ما سبق عرضه (مثلاً عند استئناف متابعة بعد فتح السجل): المعرّفات ثابتة للأجزاء المخزّنة
  if (ev.t === "block" && S.blocks.has(id)) { S.skip.add(id); return; }
  if (id && S.skip.has(id) && SKIPPABLE.has(ev.t)) return;
  if (ev.t === "clarify" && document.querySelector(`[data-rid="${CSS.escape(ev.requestId || "")}"]`)) return;
  switch (ev.t) {
    case "status":
      if (/لا يوجد/.test(ev.msg || "")) sysline(ev.msg); else if (S.running) setStatus(ev.msg);
      break;
    case "block":
      startBlock(ev); S.got = true;
      if (S.running) {
        if (ev.kind === "tool") { prog.n++; setStatus(`ينفّذ ${ev.name || "أداة"} · الخطوة ${prog.n}`); }
        else setStatus(ev.kind === "reasoning" ? "يفكّر…" : "يكتب الرد…");
        prog.bump();
      }
      break;
    case "delta": addDelta(ev); break;
    case "tool_input":
      toolInput(ev);
      if (S.running && ev.input && ev.input.command) setStatus(`الخطوة ${prog.n}:`, String(ev.input.command).replace(/\s+/g, " ").slice(0, 46));
      break;
    case "tool_output": toolOutput(ev); break;
    case "tool_error": toolError(ev); break;
    case "end": {
      const b = S.blocks.get(id); endBlock(ev);
      if (b && b.kind === "tool" && S.running) { prog.d++; prog.bump(); }
      break;
    }
    case "file": fileCard(ev); S.got = true; if (S.running) { setStatus("الملف جاهز ✅"); prog.render(96); } break;
    case "clarify": S.needClarify = true; S.got = true; clarifyForm(ev); break;
    case "title": setTitle(ev.title); break;
    case "finish": break;
    case "error": S.hadError = true; sysline("✗ " + ev.msg, true); break;
    case "user": userMsg(ev); break;
    case "done": S.gotDone = true; break;
  }
}

/* ---------- الحالة والمؤقت ---------- */
function setStatus(msg, ltr) {
  const s = $("#statusText"); s.replaceChildren(document.createTextNode(msg || "يعمل…"));
  if (ltr) { const b = document.createElement("bdi"); b.dir = "ltr"; b.className = "mono"; b.textContent = ltr; s.append(" ", b); }   // أمر إنجليزي داخل جملة عربية
}
function tick() {
  const s = Math.floor((Date.now() - S.t0) / 1000);
  $("#timer").textContent = Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0");
  prog.creep();
}
function updateResume() { $("#resumeBtn").hidden = !S.cid || S.running; }
function setRunning(on, outcome) {
  const was = S.running;
  S.running = on;
  $("#statusBox").hidden = !on; sendBtn.hidden = on; stopBtn.hidden = !on;
  input.disabled = false;
  if (on) {
    if (!was) { S.t0 = Date.now(); prog.start(); setStatus("يعمل…"); }   // إعادة التوصيل لا تصفّر المؤقت ولا الشريط
    if (!S.timer) S.timer = setInterval(tick, 500);
  } else {
    clearInterval(S.timer); S.timer = null;
    if (was) prog.stop(outcome || "abort"); else prog.fade();
  }
  updateResume();
}

/* ---------- بث SSE عبر fetch ---------- */
// عند انقطاع البث (إعادة تشغيل الخدمة، تحميل Nginx، شبكة الجوال…) نكمل بالمتابعة بالاستعلام
// /api/watch بتأخير متصاعد (ثوانٍ). العدّاد يبدأ من جديد كلما وصلت بيانات، والبناء نفسه يستمر عند الخدمة.
const RETRY_DELAYS = [3, 5, 8, 12, 20, 30, 30, 30];
const RETRYABLE = new Set([429, 502, 503, 504]);   // خدمة تُعاد تشغيلها أو حدّ مؤقت

function cancelRetry() {
  const r = S.retry; if (!r) return;
  clearTimeout(r.timer); clearInterval(r.iv); S.retry = null;
}
function scheduleRetry(cid, used) {
  const delay = RETRY_DELAYS[used]; let left = delay;
  const show = () => setStatus(`انقطع الاتصال — إعادة المحاولة بعد ${left}ث (${used + 1}/${RETRY_DELAYS.length})`);
  const fire = () => { cancelRetry(); if (S.cid === cid) runStream("/api/watch/" + encodeURIComponent(cid), { method: "GET" }, used + 1); };
  show();
  S.retry = { fire, iv: setInterval(() => { if (--left > 0) show(); }, 1000), timer: setTimeout(fire, delay * 1000) };
}
window.addEventListener("online", () => { if (S.retry) S.retry.fire(); });   // عادت الشبكة: لا ننتظر

async function runStream(url, opts, attempt = 0, meta = {}) {
  cancelRetry();
  if (S.abort) S.abort.abort();
  const ctl = new AbortController(); S.abort = ctl;
  const cid = S.cid;
  S.gotDone = false; S.needClarify = false; S.hadError = false; S.got = false;
  setRunning(true);
  let dropped = false, fatal = false, accepted = false, gotData = false, lastMsg = "";
  try {
    const r = await fetch(url, Object.assign({ signal: ctl.signal }, opts));
    if (r.status === 401) { showGate(); fatal = true; throw new Error("يلزم تسجيل الدخول"); }
    if (!r.ok) {
      const e = new Error(await errMsg(r, "HTTP " + r.status));
      e.fatal = !RETRYABLE.has(r.status);
      throw e;
    }
    accepted = true;
    const reader = r.body.getReader(); const dec = new TextDecoder(); let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf("\n\n")) >= 0) {
        const chunk = buf.slice(0, i); buf = buf.slice(i + 2);
        for (const line of chunk.split("\n")) {
          if (!line.startsWith("data:")) continue;
          gotData = true;
          try { handle(JSON.parse(line.slice(5).trim())); } catch (e) { console.error(e); }
        }
      }
    }
    if (!S.gotDone) { dropped = true; lastMsg = "انتهى البث قبل اكتمال الرد"; }
  } catch (e) {
    if (e.name === "AbortError") { sysline("أُوقفت المتابعة — الوكيل قد يكون ما زال يعمل. افتح المحادثة لاحقاً لرؤية النتيجة."); }
    else { dropped = true; lastMsg = e.message; fatal = fatal || !!e.fatal; }
  }
  if (S.abort === ctl) S.abort = null;

  if (dropped && !ctl.signal.aborted) {
    const wasPost = !accepted && opts && opts.method && opts.method.toUpperCase() !== "GET";
    if (wasPost) {                                   // الطلب لم يُقبل أصلاً: المتابعة لن تجد شيئاً
      fatal = true;
      sysline("✗ لم تُرسل الرسالة: " + lastMsg, true);
      if (meta.restore && !input.value) { input.value = meta.restore; autosize(); }
    }
    const used = gotData ? 0 : attempt;              // تقدّم الاتصال → نبدأ العدّ من جديد
    if (!fatal && cid && cid === S.cid && !S.needClarify && used < RETRY_DELAYS.length) {
      if (!attempt || gotData) sysline("انقطع الاتصال — أعيد التوصيل تلقائياً بالمتابعة…");
      scheduleRetry(cid, used);
      return;                                        // يبقى الوضع «يعمل» حتى تنجح المتابعة أو تُستنفد المحاولات
    }
    if (!wasPost) sysline("✗ " + lastMsg + (fatal ? "" : " — تعذّرت إعادة الاتصال؛ اضغط «🔄 متابعة» لاحقاً"), true);
  }
  if (S.abort === null) {
    const outcome = S.needClarify || ctl.signal.aborted || !S.got ? "abort" : (S.hadError || dropped ? "fail" : "ok");
    setRunning(false, outcome);
  }
  S.blocks.forEach((b) => { if (b.kind === "text") b.root.classList.remove("caret"); });
  refreshTitle();
}

/* ---------- محادثات ---------- */
function setTitle(t) { $("#title").textContent = t || "محادثة جديدة"; const c = convs.find((x) => x.cid === S.cid); if (c && t) { c.title = t; renderConvs(); } }
function refreshTitle() { const c = convs.find((x) => x.cid === S.cid); if (c) c.ts = Date.now(); }
function renderConvs() {
  const ul = $("#convs"); ul.replaceChildren();
  convs.sort((a, b) => b.ts - a.ts).forEach((c) => {
    const li = el("li", "conv" + (c.cid === S.cid ? " active" : "")); li.dataset.cid = c.cid;
    li.append(el("span", "conv-t", c.title || "محادثة"));
    const x = el("button", "conv-x", "✕"); x.title = "إزالة من القائمة";
    x.addEventListener("click", async (e) => {
      e.stopPropagation();
      try { await fetch("/api/convs/" + encodeURIComponent(c.cid), { method: "DELETE" }); } catch {}
      convs = convs.filter((y) => y.cid !== c.cid); renderConvs(); if (S.cid === c.cid) resetChat();
    });
    li.append(x); li.addEventListener("click", () => { openConv(c.cid); closeSide(); });
    ul.append(li);
  });
}
function clearBlocks() { S.blocks.clear(); S.skip.clear(); }
function resetChat() {
  cancelRetry();
  if (S.abort) S.abort.abort();
  S.cid = ""; clearBlocks(); feed.replaceChildren(); feed.append(emptyEl); emptyEl.hidden = false;
  setTitle(""); setRunning(false); renderConvs();
}
async function openConv(cid) {
  cancelRetry();
  if (S.abort) S.abort.abort();
  S.cid = cid; clearBlocks(); feed.replaceChildren(); setRunning(false); renderConvs();
  const c = convs.find((x) => x.cid === cid); $("#title").textContent = (c && c.title) || "محادثة";
  sysline("جارٍ تحميل المحادثة…");
  try {
    const r = await fetch("/api/history/" + encodeURIComponent(cid));
    if (r.status === 401) { showGate(); return; }
    if (!r.ok) { feed.replaceChildren(); sysline("✗ " + await errMsg(r, "تعذّر تحميل المحادثة"), true); if (r.status === 404) loadConvs(); return; }
    const d = await r.json();
    feed.replaceChildren();
    (d.events || []).forEach(handle);
    S.blocks.forEach((b) => { if (b.kind === "text") b.root.classList.remove("caret"); });
    if (!(d.events || []).length) sysline("لا توجد رسائل في هذه المحادثة.");
    scrollDown(true);
  } catch (e) { feed.replaceChildren(); sysline("تعذّر تحميل المحادثة: " + e.message, true); }
}

/* ---------- إرسال ---------- */
async function send(text) {
  text = (text || "").trim(); if (!text || S.running) return;
  emptyEl.hidden = true; if (emptyEl.parentNode === feed) feed.removeChild(emptyEl);
  try {
    if (!S.cid) {
      const r = await fetch("/api/new", { method: "POST" });
      if (r.status === 401) { showGate(); return; }
      if (!r.ok) throw new Error(await errMsg(r, "فشل إنشاء المحادثة"));
      const d = await r.json(); if (!d.ok) throw new Error(d.error || "فشل إنشاء المحادثة");
      S.cid = d.cid;
      convs.unshift({ cid: S.cid, title: text.slice(0, 40), ts: Date.now() }); renderConvs();
      $("#title").textContent = text.slice(0, 40);
    }
    let file = null;
    if (S.file) {
      setRunning(true); setStatus("رفع الملف…");
      const r = await fetch(`/api/upload?cid=${encodeURIComponent(S.cid)}&name=${encodeURIComponent(S.file.name)}`, { method: "POST", body: S.file });
      const d = await r.json().catch(() => ({})); setRunning(false);
      if (r.status === 401) { showGate(); return; }
      if (!r.ok || !d.ok) throw new Error(d.error || d.detail || "فشل رفع الملف");
      file = d.file;
    }
    userMsg({ text, files: S.file ? [S.file.name] : [] });
    input.value = ""; autosize(); clearFile(); scrollDown(true);
    runStream("/api/chat", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ cid: S.cid, text, file }) }, 0, { restore: text });
  } catch (e) { setRunning(false); sysline("✗ " + e.message, true); }
}

/* ---------- ملف مرفق ---------- */
function clearFile() { S.file = null; $("#file").value = ""; $("#attach").hidden = true; }
$("#attachBtn").onclick = () => $("#file").click();
$("#attachRemove").onclick = clearFile;
$("#file").onchange = (e) => {
  const f = e.target.files[0]; if (!f) return;
  if (f.size > 25 * 1024 * 1024) { sysline("الملف أكبر من 25MB", true); e.target.value = ""; return; }
  S.file = f; $("#attachName").textContent = "📎 " + f.name + " (" + fmtSize(f.size) + ")"; $("#attach").hidden = false;
};

/* ---------- واجهة ---------- */
function autosize() { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 220) + "px"; }
input.addEventListener("input", autosize);
input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit(); } });
form.addEventListener("submit", (e) => { e.preventDefault(); send(input.value); });
stopBtn.onclick = () => {
  if (S.retry) {                                   // نحن في انتظار إعادة محاولة: لا اتصال نُلغيه
    cancelRetry(); sysline("أُوقفت إعادة المحاولة — الوكيل قد يكون ما زال يعمل. افتح المحادثة لاحقاً لرؤية النتيجة.");
    setRunning(false, "abort"); return;
  }
  if (S.abort) S.abort.abort();
};
$("#resumeBtn").onclick = () => {
  if (!S.cid || S.running) return;
  runStream("/api/watch/" + encodeURIComponent(S.cid), { method: "GET" });
  setStatus("أبحث عن رد جارٍ…");
};
document.querySelectorAll(".chip").forEach((c) => c.addEventListener("click", () => send(c.dataset.q)));
$("#newChat").onclick = () => { resetChat(); closeSide(); input.focus(); };
function closeSide() { $("#side").classList.remove("open"); $("#scrim").classList.remove("show"); }
$("#openSide").onclick = () => { $("#side").classList.add("open"); $("#scrim").classList.add("show"); };
$("#closeSide").onclick = closeSide; $("#scrim").onclick = closeSide;

/* ---------- الحساب: دخول / تسجيل / خروج ---------- */
let authMode = "login", site = { need_invite: false, signup_open: true };
function setAuthMode(m) {
  authMode = m;
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.mode === m));
  const reg = m === "register";
  $("#authBtn").textContent = reg ? "إنشاء الحساب" : "دخول";
  $("#authPass").autocomplete = reg ? "new-password" : "current-password";
  $("#authInvite").hidden = !(reg && site.need_invite);
  $("#authHint").hidden = !reg; $("#gateErr").textContent = "";
}
function showGate() { $("#gate").hidden = false; setRunning(false); $("#authUser").focus(); }
document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => setAuthMode(t.dataset.mode)));
$("#authForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = $("#authBtn"), err = $("#gateErr"); err.textContent = ""; btn.disabled = true;
  try {
    const body = { username: $("#authUser").value, password: $("#authPass").value };
    if (authMode === "register") body.invite = $("#authInvite").value;
    const r = await fetch("/api/" + authMode, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const d = await r.json().catch(() => ({}));
    if (r.ok && d.ok) { $("#authPass").value = ""; $("#authInvite").value = ""; await onAuthed(d.user); }
    else err.textContent = d.detail || d.error || "تعذّر تنفيذ الطلب";
  } catch { err.textContent = "تعذّر الاتصال بالخادم"; }
  btn.disabled = false;
});
async function onAuthed(user) {
  $("#gate").hidden = true; $("#userName").textContent = user;
  resetChat(); await loadConvs(); input.focus();
}
$("#logoutBtn").onclick = async () => {
  if (S.abort) S.abort.abort();
  try { await fetch("/api/logout", { method: "POST" }); } catch {}
  convs = []; resetChat(); $("#userName").textContent = ""; closeSide(); showGate();
};

(async function init() {
  try { localStorage.removeItem("convs"); } catch {}      // قائمة قديمة محلية لم تعد تُستخدم
  renderConvs();
  try {
    const r = await (await fetch("/api/me")).json();
    site = r; $("#tabRegister").hidden = !r.signup_open; setAuthMode("login");
    if (r.authed) await onAuthed(r.user); else showGate();
  } catch { showGate(); }
  input.focus();
})();
