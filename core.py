# -*- coding: utf-8 -*-
"""
core.py — منطق الوكيل بدون أي طباعة.
مأخوذ من agent.py (الحقوق للمبرمج محمود عادل) ومفصول عن الطرفية:
كل الدوال هنا ترجع/تُنتج أحداثاً (dict) بدل print، وبدون input().

صيغة الأحداث الموحّدة (يرسلها السيرفر للمتصفح عبر SSE):
  {"t":"status","msg":..}                      رسالة حالة
  {"t":"block","id":..,"kind":"reasoning|text|tool","name":..}   بدء كتلة
  {"t":"delta","id":..,"text":..}              نص يُضاف للكتلة
  {"t":"tool_input","id":..,"input":{..}}      مدخلات الأداة
  {"t":"tool_output","id":..,"segments":[{"label","text","level"}]}
  {"t":"tool_error","id":..,"text":..}
  {"t":"end","id":..}                          نهاية الكتلة
  {"t":"file","artifactId","filename","sizeBytes","kind","url","note"}
  {"t":"clarify","requestId":..,"questions":[{"id","prompt","choices":[..]}]}
  {"t":"title","title":..}
  {"t":"finish","reason":..}
  {"t":"error","msg":..}
  {"t":"done","need_clarify":bool}
"""
import hashlib
import json
import mimetypes
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import defaultdict

BASE = os.environ.get("AGENT_BASE", "http://107.172.78.104").rstrip("/")
ACCOUNTS = BASE + "/accounts"
MODE = BASE + "/mode"

TERMINAL = ("completed", "failed", "cancelled", "error", "stopped")


# ----------------------------------------------------------------------
# HTTP
# ----------------------------------------------------------------------
def http(method, url, body=None, headers=None, timeout=120):
    h = {"Content-Type": "application/json", "Accept": "application/json"}
    if headers:
        h.update(headers)
    data = json.dumps(body).encode() if body is not None else None
    try:
        req = urllib.request.Request(url, data=data, headers=h, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            d = json.loads(raw)
            d.setdefault("_http", e.code)
            return d
        except Exception:
            return {"ok": False, "_http": e.code,
                    "error": "HTTP %s: %s" % (e.code, raw[:200])}
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}


def classify_file(name):
    n = (name or "").lower()
    if n.endswith(".apk"):
        return "apk"
    if n.endswith((".zip", ".tar.gz", ".tgz", ".7z", ".rar")):
        return "source"
    if n.endswith(".aab"):
        return "bundle"
    if n.endswith((".txt", ".md", ".log")):
        return "doc"
    if n.endswith((".java", ".kt", ".py", ".js", ".xml", ".gradle", ".sh")):
        return "code"
    if n.endswith((".jpg", ".jpeg", ".png", ".webp", ".gif")):
        return "image"
    return "other"


def fp(*parts):
    """بصمة قصيرة لمنع تكرار عرض نفس الكتلة."""
    return hashlib.sha1("\x1f".join(str(p) for p in parts).encode("utf-8", "replace")).hexdigest()[:16]


def format_output(out):
    """يحوّل مخرجات أداة إلى مقاطع منظمة (نفس منطق _print_tool_output)."""
    segs = []
    if isinstance(out, dict):
        if out.get("stdout"):
            segs.append({"label": "stdout", "text": str(out["stdout"]), "level": "ok"})
        if out.get("stderr"):
            segs.append({"label": "stderr", "text": str(out["stderr"]), "level": "err"})
        if out.get("exit_code") is not None:
            segs.append({"label": "exit_code", "text": str(out["exit_code"]),
                         "level": "ok" if out["exit_code"] == 0 else "err"})
        if out.get("content"):
            c = out["content"]
            if isinstance(c, list):
                txt = "\n".join((x.get("text") if isinstance(x, dict) else str(x)) or "" for x in c)
            else:
                txt = str(c)
            if txt.strip().startswith("{") and len(txt) < 8000:
                try:
                    txt = json.dumps(json.loads(txt), ensure_ascii=False, indent=1)
                except Exception:
                    pass
            segs.append({"label": "content", "text": txt, "level": "dim"})
        for k, v in out.items():
            if k in ("stdout", "stderr", "exit_code", "content", "sandbox", "reason"):
                continue
            segs.append({"label": k, "level": "dim",
                         "text": v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, indent=1)})
        if not segs:
            segs.append({"label": "output", "text": json.dumps(out, ensure_ascii=False), "level": "dim"})
    else:
        segs.append({"label": "output", "text": str(out), "level": "dim"})
    return segs


def make_questions(data):
    """يطبّع أسئلة الاستفتاء لشكل بسيط للواجهة."""
    out = []
    for q in data.get("questions") or []:
        choices = []
        for ch in q.get("choices") or []:
            label = (ch.get("label") or ch.get("text")) if isinstance(ch, dict) else ch
            choices.append(str(label))
        out.append({
            "id": q.get("id") or q.get("questionId"),
            "prompt": q.get("prompt") or q.get("question") or q.get("text") or "?",
            "choices": choices,
        })
    return out


# ----------------------------------------------------------------------
# تحويل أحداث الخام إلى أحداث موحّدة
# ----------------------------------------------------------------------
class Normalizer:
    """
    يحوّل (1) أحداث البث الحي و(2) أجزاء الاستعلام (polling) إلى نفس الصيغة،
    ويتجنب إعادة عرض شيء سبق عرضه (shown: مجموعة بصمات مشتركة لكل محادثة).
    """

    def __init__(self, cid, shown, base_url_prefix="/api/download"):
        self.cid = cid
        self.shown = shown
        self.prefix = base_url_prefix
        self.buf = {}          # id -> {"kind","text"}
        self.cur = {}          # kind -> id الحالي
        self.finished = False
        self.need_clarify = False
        self.tools = {}        # toolCallId -> {"out": bool}
        self.last_text = ""

    # ----- ملف -----
    def file_event(self, d, note=""):
        aid = d.get("artifactId")
        name = d.get("filename") or aid
        return {"t": "file", "artifactId": aid, "filename": name,
                "sizeBytes": d.get("sizeBytes") or 0, "kind": classify_file(name),
                "url": "%s/%s/%s" % (self.prefix, self.cid, aid),
                "note": note or (d.get("caption") or "").strip()}

    # ----- البث الحي -----
    def stream(self, ev):
        t = ev.get("type") or ""
        out = []
        if t == "start":
            out.append({"t": "status", "msg": "بدأ الرد"})
        elif t in ("text-start", "reasoning-start"):
            kind = "text" if t == "text-start" else "reasoning"
            bid = "%s-%s" % (kind, ev.get("id") or uuid.uuid4().hex[:8])
            self.cur[kind] = bid
            self.buf[bid] = {"kind": kind, "text": ""}
            out.append({"t": "block", "id": bid, "kind": kind})
        elif t in ("text-delta", "reasoning-delta"):
            kind = "text" if t == "text-delta" else "reasoning"
            bid = self.cur.get(kind)
            d = ev.get("delta") or ""
            if bid is None:      # delta بدون start
                bid = "%s-%s" % (kind, uuid.uuid4().hex[:8])
                self.cur[kind] = bid
                self.buf[bid] = {"kind": kind, "text": ""}
                out.append({"t": "block", "id": bid, "kind": kind})
            if d:
                self.buf[bid]["text"] += d
                out.append({"t": "delta", "id": bid, "text": d})
        elif t in ("text-end", "reasoning-end"):
            kind = "text" if t == "text-end" else "reasoning"
            bid = self.cur.pop(kind, None)
            if bid:
                txt = self.buf.get(bid, {}).get("text", "")
                if kind == "text":
                    self.last_text = txt
                self.shown.add(fp(kind, txt.strip()))
                out.append({"t": "end", "id": bid})
        elif t == "tool-input-start":
            tid = ev.get("toolCallId") or uuid.uuid4().hex[:8]
            self.tools[tid] = {"out": False}
            out.append({"t": "block", "id": "tool-" + tid, "kind": "tool",
                        "name": ev.get("toolName") or "?"})
        elif t == "tool-input-available":
            tid = ev.get("toolCallId") or ""
            if tid not in self.tools:
                self.tools[tid] = {"out": False}
                out.append({"t": "block", "id": "tool-" + tid, "kind": "tool",
                            "name": ev.get("toolName") or "?"})
            out.append({"t": "tool_input", "id": "tool-" + tid, "input": ev.get("input") or {}})
        elif t == "tool-output-available":
            tid = ev.get("toolCallId") or ""
            self.tools.setdefault(tid, {})["out"] = True
            self.shown.add("tool:" + tid)
            out.append({"t": "tool_output", "id": "tool-" + tid,
                        "segments": format_output(ev.get("output"))})
            out.append({"t": "end", "id": "tool-" + tid})
        elif t in ("tool-output-error", "tool-input-error", "tool-error"):
            tid = ev.get("toolCallId") or ""
            err = ev.get("error") or ev.get("errorText") or ev.get("output") or ev
            self.shown.add("tool:" + tid)
            out.append({"t": "tool_error", "id": "tool-" + tid,
                        "text": err if isinstance(err, str) else json.dumps(err, ensure_ascii=False)})
            out.append({"t": "end", "id": "tool-" + tid})
        elif t == "data-file-shared":
            d = ev.get("data") or {}
            key = "file:" + str(d.get("artifactId"))
            if key not in self.shown:
                self.shown.add(key)
                out.append(self.file_event(d, note=(d.get("caption") or "").strip() or self.last_text.strip()))
        elif t == "data-session-title":
            title = (ev.get("data") or {}).get("title")
            if title:
                out.append({"t": "title", "title": title})
        elif t == "data-clarify-request":
            data = ev.get("data") or {}
            if data.get("requestId") and data.get("questions"):
                self.need_clarify = True
                out.append({"t": "clarify", "requestId": data["requestId"],
                            "questions": make_questions(data)})
        elif t == "finish":
            self.finished = True
            out.append({"t": "finish", "reason": ev.get("finishReason") or ""})
        elif t in ("finish-step", "start-step", "ping"):
            pass
        elif t.startswith("data-"):
            pass
        return out

    # ----- أجزاء الاستعلام (polling) / السجل -----
    def part(self, p, force=False):
        """جزء مكتمل من رد مخزّن. force=True يتجاهل shown (للسجل)."""
        t = p.get("type")
        out = []
        if t in ("reasoning", "text"):
            txt = (p.get("text") or p.get("reasoning") or "")
            key = fp(t, txt.strip())
            if not txt.strip() or (not force and key in self.shown):
                return out
            self.shown.add(key)
            if t == "text":
                self.last_text = txt
            bid = "p%s-%s" % (t[0], key)
            out += [{"t": "block", "id": bid, "kind": t},
                    {"t": "delta", "id": bid, "text": txt},
                    {"t": "end", "id": bid}]
        elif t == "dynamic-tool" or (isinstance(t, str) and t.startswith("tool-")):
            tid = p.get("toolCallId") or fp("tool", p.get("toolName"), json.dumps(p.get("input"), sort_keys=True, default=str))
            if not force and ("tool:" + tid) in self.shown:
                return out
            bid = "tool-" + tid
            inp = p.get("input") or p.get("args") or {}
            res = p.get("output") or p.get("result")
            err = p.get("errorText")
            st = self.tools.get(tid)
            if st is None:
                st = self.tools[tid] = {"out": False}
                out.append({"t": "block", "id": bid, "kind": "tool",
                            "name": p.get("toolName") or (t[5:] if t.startswith("tool-") else "?")})
                if inp:
                    out.append({"t": "tool_input", "id": bid, "input": inp})
            if (res or err) and not st["out"]:
                st["out"] = True
                self.shown.add("tool:" + tid)
                if res:
                    out.append({"t": "tool_output", "id": bid, "segments": format_output(res)})
                if err:
                    out.append({"t": "tool_error", "id": bid, "text": str(err)})
                out.append({"t": "end", "id": bid})
        elif t == "data-file-shared":
            d = p.get("data") or {}
            key = "file:" + str(d.get("artifactId"))
            if force or key not in self.shown:
                self.shown.add(key)
                out.append(self.file_event(d, note=(d.get("caption") or "").strip() or self.last_text.strip()))
        elif t == "data-clarify-request":
            data = p.get("data") or {}
            if data.get("requestId") and data.get("questions"):
                self.need_clarify = True
                out.append({"t": "clarify", "requestId": data["requestId"],
                            "questions": make_questions(data)})
        return out


# ----------------------------------------------------------------------
# الحساب + الاتصال بالخدمة
# ----------------------------------------------------------------------
def signup_account(password):
    """ينشئ حساب خدمة جديداً بكلمة سر. يرجع dict بالاعتماد، أو None لو بلغ حد الـ IP.
    أي خطأ آخر يرفع RuntimeError (حتى لا نخلط بين العطل ونفاد الحصة)."""
    d = http("POST", ACCOUNTS + "/api/signup", {"password": password}, timeout=60)
    if d.get("ok"):
        acc = d.get("account") or {}
        if acc.get("jwt") or acc.get("session_token"):
            return {"jwt": acc.get("jwt", ""), "session": acc.get("session_token", ""),
                    "email": acc.get("email", ""), "password": password}
        raise RuntimeError("signup رجع بدون jwt")
    if d.get("code") == "ip_limit":
        return None
    raise RuntimeError("signup فشل: %s" % str(d.get("error", "unknown"))[:150])


class Upstream:
    """
    جلسة واحدة مع الخدمة الأصلية.
      Upstream(password)            حساب مشترك: signup ثم auto (السلوك القديم)
      Upstream(creds=..., own=True) حساب مستخدم محفوظ في السيرفر — لا يتحول أبداً لحساب آخر
    on_refresh(creds) يُستدعى بعد تجديد الدخول ليحفظه السيرفر.
    """

    def __init__(self, password="", creds=None, own=False, on_refresh=None):
        self.lock = threading.Lock()
        self.shown = defaultdict(set)      # cid -> بصمات ما عُرض
        self.baseline = {}                 # cid -> ملفات موجودة قبل الرسالة
        self.clarify_state = {}            # cid -> {"done":bool,"result":..}
        self.own = own
        self.on_refresh = on_refresh
        if creds:
            self.password = creds.get("password", "")
            self.jwt = creds.get("jwt", "")
            self.session = creds.get("session", "")
            self.email = creds.get("email", "")
            self.auto = False
            self.login_ts = creds.get("ts") or time.time()
        else:
            self.login(password)

    def creds(self):
        return {"jwt": self.jwt, "session": self.session, "email": self.email,
                "password": self.password, "ts": self.login_ts}

    # ----- دخول -----
    def login(self, password=""):
        d = None
        if password:
            d = http("POST", ACCOUNTS + "/api/signup", {"password": password}, timeout=60)
            if not d.get("ok") and d.get("code") == "ip_limit":
                d = None
        if d is None:
            if self.own:       # حساب مستخدم: ممنوع التحويل لحساب تلقائي (ضياع محادثاته)
                raise RuntimeError("تجديد دخول الحساب فشل")
            d = http("POST", ACCOUNTS + "/api/auto", {}, timeout=150)
        if not d or not d.get("ok"):
            raise RuntimeError("دخول فشل: %s" % (d or {}).get("error", "unknown"))
        acc = d.get("account") or {}
        if self.own and acc.get("email") != self.email:
            raise RuntimeError("الحساب المُجدَّد لا يطابق الأصلي — أُلغي التبديل")
        self.password = password
        self.jwt = acc.get("jwt", "")
        self.session = acc.get("session_token", "")
        self.email = acc.get("email", "")
        self.auto = bool(d.get("auto"))
        self.login_ts = time.time()

    def ensure_fresh(self, max_age=6 * 3600):
        if time.time() - self.login_ts > max_age:
            with self.lock:
                if time.time() - self.login_ts > max_age:
                    try:
                        self.login(self.password)
                        if self.on_refresh:
                            self.on_refresh(self.creds())
                    except Exception:
                        self.login_ts = time.time() - max_age + 300   # أعد المحاولة بعد 5 دقائق

    def _h(self):
        if self.jwt:
            return {"Authorization": "Bearer " + self.jwt}
        return {"X-Session-Token": self.session} if self.session else {}

    def proxy_get(self, path):
        d = http("POST", MODE + "/api/call",
                 {"service": "chat", "method": "GET", "path": path, "params": {}},
                 headers=self._h(), timeout=45)
        if not d.get("ok"):
            return None
        data = d.get("data")
        return data if isinstance(data, dict) else None

    def proxy_post(self, path, body=None, timeout=180):
        d = http("POST", MODE + "/api/call",
                 {"service": "chat", "method": "POST", "path": path, "body": body or {}},
                 headers=self._h(), timeout=timeout)
        if not d.get("ok"):
            return None
        data = d.get("data")
        return data if isinstance(data, dict) else None

    # ----- محادثات / ملفات -----
    def new_conversation(self, title=""):
        d = http("POST", MODE + "/api/conversations/new",
                 {"title": title} if title else {}, headers=self._h(), timeout=60)
        data = d.get("data") if isinstance(d.get("data"), dict) else {}
        cid = data.get("id") or d.get("conversation_id") or ""
        if not cid:
            raise RuntimeError("فشل إنشاء محادثة: %s" % str(d)[:200])
        return cid

    def list_files(self, cid):
        fl = http("POST", MODE + "/api/files/list", {"conversation_id": cid},
                  headers=self._h(), timeout=60)
        return fl.get("files") or [] if fl.get("ok") else []

    def active_response_id(self, cid):
        d = http("POST", MODE + "/api/conversations/get", {"conversation_id": cid},
                 headers=self._h(), timeout=60)
        return ((d.get("data") or {}).get("activeResponseId") or "")

    def messages(self, cid, limit=200):
        d = http("POST", MODE + "/api/messages", {"conversation_id": cid, "limit": limit},
                 headers=self._h(), timeout=90)
        return (d.get("data") or {}).get("data") or []

    def upload(self, cid, name, data):
        """يرفع ملفاً (bytes) للمحادثة. يرجع dict(artifactId, filename, mediaType)."""
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if name.endswith(".py"):
            mime = "text/x-python"
        r1 = self.proxy_post("/v1/artifacts/upload-url", {
            "conversationId": cid, "filename": name,
            "mimeType": mime, "sizeBytes": len(data)})
        if not r1 or not r1.get("uploadUrl"):
            raise RuntimeError("upload-url فشل: %s" % str(r1)[:250])
        aid = r1.get("artifactId")
        req = urllib.request.Request(r1["uploadUrl"], data=data, method="PUT",
                                     headers={"Content-Type": mime})
        with urllib.request.urlopen(req, timeout=300) as resp:
            if resp.status >= 300:
                raise RuntimeError("فشل رفع الملف: HTTP %s" % resp.status)
        r3 = self.proxy_post("/v1/artifacts/commit", {
            "conversationId": cid, "artifactId": aid, "storagePath": r1.get("storagePath"),
            "filename": name, "mimeType": mime, "sizeBytes": len(data),
            "sha256Hex": hashlib.sha256(data).hexdigest()})
        return {"artifactId": (r3 or {}).get("artifactId") or aid,
                "filename": name, "mediaType": mime}

    # ----- الدردشة (بث) -----
    def chat(self, cid, text, file=None, max_seconds=1800):
        """مولّد أحداث: يبعت الرسالة ويبث كل شيء، ثم يكمل بالاستعلام عند الحاجة."""
        self.ensure_fresh()
        shown = self.shown[cid]
        nz = Normalizer(cid, shown)
        before = {f.get("artifactId") for f in self.list_files(cid)}
        self.baseline[cid] = before

        parts = []
        if file:
            parts.append({"type": "file", "artifactId": file["artifactId"],
                          "mediaType": file.get("mediaType", "application/octet-stream"),
                          "filename": file["filename"]})
        parts.append({"type": "text", "text": text})
        body = {"id": cid, "message": {"id": str(uuid.uuid4()), "role": "user", "parts": parts}}

        h = dict(self._h(), **{"Content-Type": "application/json", "Accept": "text/event-stream"})
        if file:     # نفس مسار agent.py لرسائل الملفات
            url = MODE + "/api/call"
            payload = {"service": "chat", "method": "POST", "path": "/v1/responses",
                       "body": body, "stream": True}
        else:
            url = MODE + "/api/stream/proxy"
            payload = {"service": "chat", "method": "POST", "path": "/v1/responses", "body": body}
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                     headers=h, method="POST")
        yield {"t": "status", "msg": "إرسال الطلب..."}
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=max_seconds) as r:
                for raw in r:
                    if time.time() - t0 > max_seconds:
                        yield {"t": "status", "msg": "تجاوز الوقت — تحوّل للمتابعة"}
                        break
                    line = raw.decode("utf-8", "replace").strip()
                    if not line:
                        continue
                    if line.startswith("data:"):
                        data = line[5:].strip()
                    elif line.startswith(("id:", ":", "event:")):
                        continue
                    else:
                        data = line
                    if data in ("[DONE]", ""):
                        break
                    try:
                        ev = json.loads(data)
                    except Exception:
                        continue
                    if isinstance(ev, dict) and ev.get("error") and not ev.get("type"):
                        yield {"t": "error", "msg": str(ev["error"])[:250]}
                        continue
                    for o in nz.stream(ev):
                        yield o
        except Exception as e:
            yield {"t": "status", "msg": "انقطع البث: %s" % str(e)[:120]}

        if not nz.need_clarify and not nz.finished:
            # البث قفل بدري — نبحث عن استفتاء معلّق، وإلا نتابع بالاستعلام
            found = None
            for msg in reversed(self.messages(cid, 100)):
                for p in msg.get("parts") or []:
                    if isinstance(p, dict) and p.get("type") == "data-clarify-request":
                        found = p
                        break
                if found:
                    break
            if found:
                for o in nz.part(found):
                    yield o
            else:
                for o in self.watch(cid, max_seconds=max(60, max_seconds - (time.time() - t0)),
                                    wait_start=6):
                    yield o
                for o in self._new_files(cid, nz):
                    yield o
                yield {"t": "done", "need_clarify": False}
                return

        if not nz.need_clarify:
            for o in self._new_files(cid, nz):
                yield o
        yield {"t": "done", "need_clarify": nz.need_clarify}

    def _new_files(self, cid, nz):
        before = self.baseline.get(cid, set())
        for f in self.list_files(cid):
            aid = f.get("artifactId")
            key = "file:" + str(aid)
            if aid in before or key in self.shown[cid]:
                continue
            self.shown[cid].add(key)
            yield nz.file_event(f)

    # ----- متابعة رد شغال بالاستعلام -----
    def watch(self, cid, rid="", max_seconds=1800, poll=3.0, wait_start=0):
        """مولّد: يتابع /responses/{rid} ويُنتج الأجزاء الجديدة أول بأول."""
        nz = Normalizer(cid, self.shown[cid])
        t0 = time.time()
        if not rid:
            for _ in range(max(1, int(wait_start / 2) + 1)):
                rid = self.active_response_id(cid)
                if rid:
                    break
                time.sleep(2)
        if not rid:
            yield {"t": "status", "msg": "لا يوجد رد نشط"}
            return
        yield {"t": "status", "msg": "متابعة حيّة للبناء..."}
        last_status = None
        errors = 0
        while time.time() - t0 < max_seconds:
            data = self.proxy_get("/v1/conversations/%s/responses/%s" % (cid, rid))
            if not data:
                errors += 1
                if errors > 5:
                    yield {"t": "error", "msg": "فشل جلب حالة الرد"}
                    return
                time.sleep(poll)
                continue
            errors = 0
            status = data.get("status") or "?"
            if status != last_status:
                last_status = status
                yield {"t": "status", "msg": "الحالة: " + status}
            parts = []
            for blk in data.get("output") or []:
                if isinstance(blk, dict) and blk.get("role") == "assistant":
                    parts = blk.get("parts") or []
            for p in parts:
                for o in nz.part(p):
                    yield o
            if status in TERMINAL:
                yield {"t": "finish", "reason": status}
                return
            yield {"t": "ping"}
            time.sleep(poll)
        yield {"t": "status", "msg": "انتهى وقت المتابعة"}

    # ----- استفتاء -----
    def answer_clarify(self, cid, request_id, answers):
        """يبعت الإجابات في خيط خلفي (الطلب يبقى ساكتاً حتى ينتهي البناء)."""
        self.baseline.setdefault(cid, {f.get("artifactId") for f in self.list_files(cid)})
        state = {"done": False, "result": None}
        self.clarify_state[cid] = state

        def _send():
            try:
                state["result"] = http("POST", MODE + "/api/clarify", {
                    "conversation_id": cid, "request_id": request_id,
                    "action": "answer", "answers": answers,
                }, headers=self._h(), timeout=1800)
            except Exception as e:
                state["result"] = {"ok": False, "error": str(e)[:200]}
            state["done"] = True

        threading.Thread(target=_send, daemon=True).start()

    def watch_after_clarify(self, cid, max_seconds=1800):
        nz = Normalizer(cid, self.shown[cid])
        time.sleep(2.5)
        for o in self.watch(cid, max_seconds=max_seconds, wait_start=10):
            yield o
        st = self.clarify_state.get(cid) or {}
        r = st.get("result") or {}
        for f in r.get("files") or []:
            key = "file:" + str(f.get("artifactId"))
            if key not in self.shown[cid]:
                self.shown[cid].add(key)
                yield nz.file_event(f)
        for o in self._new_files(cid, nz):
            yield o
        yield {"t": "done", "need_clarify": False}

    # ----- سجل محادثة قديمة -----
    def history(self, cid):
        """قائمة أحداث موحّدة تمثل المحادثة كاملة (للعرض عند فتح محادثة قديمة)."""
        nz = Normalizer(cid, set())
        events = []
        uploaded = set()          # ملفات رفعها المستخدم — لا تُعرض كملفات جاهزة
        msgs = self.messages(cid, 200)
        for mi, m in enumerate(msgs):
            role = m.get("role", "?")
            parts = [p for p in (m.get("parts") or []) if isinstance(p, dict)]
            if role == "user":
                txt = "\n".join(p.get("text") or "" for p in parts if p.get("type") == "text")
                files = [p.get("filename") for p in parts if p.get("type") == "file"]
                uploaded |= {p.get("artifactId") for p in parts if p.get("type") == "file"}
                events.append({"t": "user", "text": txt, "files": [f for f in files if f]})
                continue
            for p in parts:
                evs = nz.part(p, force=True)
                if mi != len(msgs) - 1:        # استفتاء قديم سبق الرد عليه
                    evs = [e for e in evs if e["t"] != "clarify"]
                events += evs
        seen = {e.get("artifactId") for e in events if e.get("t") == "file"} | uploaded
        for f in self.list_files(cid):
            if f.get("artifactId") not in seen:
                events.append(nz.file_event(f))
        return events
