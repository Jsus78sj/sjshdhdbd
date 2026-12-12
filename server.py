# -*- coding: utf-8 -*-
"""
server.py — سيرفر FastAPI يحوّل agent.py إلى موقع ويب (المرحلة 4: الجلسات والأمان).

التشغيل:
    pip install -r requirements.txt
    uvicorn server:app --host 127.0.0.1 --port 8000

ما يضمنه هذا الملف:
  • حسابات مستخدمين خاصة بالموقع (اسم + كلمة سر scrypt) وجلسات بكوكي HttpOnly.
  • الـ JWT وبيانات حساب الخدمة تبقى في السيرفر فقط — لا تصل المتصفح أبداً.
  • كل محادثة مربوطة بمالكها؛ أي طلب لمحادثة غيرك يرجع 404.
  • حدّ للمعدل (دخول/تسجيل/رسائل/رفع/بث) وحدّ لحجم الرفع وللبثوث المتزامنة.
  • حماية CSRF (ترويسة مخصّصة + فحص Origin) وترويسات أمان وتحصين تحميل الملفات.

متغيرات البيئة (كلها اختيارية) — انظر README.md.
"""
import hmac
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import json
import queue
from collections import defaultdict

from fastapi import Body, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders

import core
import security
import store

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")


def env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def env_flag(name, default=False):
    v = os.environ.get(name)
    return default if v is None else v.strip().lower() in ("1", "true", "yes", "on")


# ---------------------------- الإعدادات ----------------------------
ACCESS_CODE = os.environ.get("ACCESS_CODE", "")            # رمز دعوة مطلوب عند إنشاء حساب
SIGNUP_OPEN = env_flag("ALLOW_SIGNUP", True)
TRUST_PROXY = env_flag("TRUST_PROXY", False)               # فعّلها فقط خلف Nginx (يقرأ X-Real-IP)
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "auto")    # auto | 1 | 0
SITE_ORIGIN = os.environ.get("SITE_ORIGIN", "").rstrip("/")  # مثال: https://agent.example.com
PER_USER_ACCOUNTS = env_flag("PER_USER_ACCOUNTS", True)

MAX_STREAMS = env_int("MAX_STREAMS", 8)                    # بثوث متزامنة (كل الموقع)
USER_STREAMS = env_int("USER_STREAMS", 3)                  # بثوث متزامنة (للمستخدم)
MAX_UPLOAD = env_int("MAX_UPLOAD_MB", 25) * 1024 * 1024
MAX_CONVS = env_int("MAX_CONVS", 200)                      # أقصى محادثات للمستخدم

# اسم الحد: (عدد الطلبات، النافذة بالثواني)
LIMITS = {
    "register_ip": (5, 3600),
    "api_user": (300, 60),                                 # كل الطلبات المصادَق عليها
    "new_user": (20, 3600),
    "chat_user": (10, 60),
    "chat_day": (env_int("DAILY_MESSAGES", 150), 86400),
    "upload_user": (10, 600),
    "stream_user": (30, 60),                               # watch / reconnect
    "clarify_user": (30, 60),
    "download_user": (60, 60),
    "history_user": (60, 60),
}
# محاولات الدخول الفاشلة فقط
LOGIN_FAIL = {"user_ip": (5, 900), "user": (30, 3600), "ip": (20, 900)}

CID_RE = re.compile(r"^[A-Za-z0-9_\-]{6,80}$")
AID_RE = re.compile(r"^[A-Za-z0-9_\-]{3,120}$")
COOKIE = "sid"
HOST_COOKIE = "__Host-sid"

rl = security.RateLimiter()
store.init()


# ----------------------------------------------------------------------
# أدوات عامة
# ----------------------------------------------------------------------
def client_ip(request: Request):
    if TRUST_PROXY:
        ip = request.headers.get("x-real-ip")
        if ip:
            return ip.strip()[:64]
    return request.client.host if request.client else "?"


def is_https(scheme, headers):
    if COOKIE_SECURE in ("1", "true"):
        return True
    if COOKIE_SECURE in ("0", "false"):
        return False
    return scheme == "https" or (TRUST_PROXY and headers.get("x-forwarded-proto", "").lower() == "https")


def limit(name, key):
    n, w = LIMITS[name]
    retry = rl.hit("%s:%s" % (name, key), n, w)
    if retry:
        raise HTTPException(429, "طلبات كثيرة — حاول بعد %d ثانية" % retry, headers={"Retry-After": str(retry)})


def token_of(request: Request):
    return request.cookies.get(HOST_COOKIE) or request.cookies.get(COOKIE) or ""


def user_or_none(request: Request):
    tok = token_of(request)
    return store.session_user(tok) if tok else None


def current_user(request: Request):
    u = user_or_none(request)
    if not u:
        raise HTTPException(401, "auth")
    limit("api_user", u["id"])
    return u


def set_session_cookie(resp, request: Request, token):
    secure = is_https(request.url.scheme, request.headers)
    resp.set_cookie(HOST_COOKIE if secure else COOKIE, token, httponly=True, secure=secure,
                    samesite="lax", max_age=store.SESSION_DAYS * 86400, path="/")


def clear_session_cookie(resp):
    resp.delete_cookie(COOKIE, path="/")
    resp.delete_cookie(HOST_COOKIE, path="/", secure=True)


def check_cid(cid):
    if not isinstance(cid, str) or not CID_RE.match(cid):
        raise HTTPException(400, "معرّف محادثة غير صالح")
    return cid


def own_conv(user, cid):
    """يتأكد أن المحادثة للمستخدم. غير ذلك → 404 (لا نكشف وجود محادثات الآخرين)."""
    check_cid(cid)
    if store.conv_owner(cid) != user["id"]:
        raise HTTPException(404, "المحادثة غير موجودة")
    return cid


# ----------------------------------------------------------------------
# ترويسات الأمان + حماية CSRF (ASGI خالص حتى لا يتأثر البث)
# ----------------------------------------------------------------------
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
       "font-src https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'")
SEC_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


class Guard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        path = scope.get("path", "")
        if path.startswith("/api/") and scope["method"] not in SAFE_METHODS:
            bad = None
            if headers.get("x-requested-with") != "agent-web":
                bad = "طلب غير مسموح (CSRF)"
            else:
                origin = headers.get("origin")
                if origin and not self._origin_ok(origin, headers):
                    bad = "مصدر الطلب غير مسموح"
            if bad:
                return await JSONResponse({"detail": bad}, status_code=403)(scope, receive, send)
        https = is_https(scope.get("scheme", "http"), headers)

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                h = MutableHeaders(scope=message)
                for k, v in SEC_HEADERS.items():
                    if k not in h:
                        h[k] = v
                if https:
                    h.setdefault("Strict-Transport-Security", "max-age=15552000")
                if path.startswith("/api/"):
                    h.setdefault("Cache-Control", "no-store")
            await send(message)
        await self.app(scope, receive, send_wrapper)

    @staticmethod
    def _origin_ok(origin, headers):
        host = urllib.parse.urlparse(origin).netloc
        allowed = {headers.get("host", "")}
        if TRUST_PROXY and headers.get("x-forwarded-host"):
            allowed.add(headers["x-forwarded-host"])
        if SITE_ORIGIN:
            allowed.add(urllib.parse.urlparse(SITE_ORIGIN).netloc)
        return host in allowed


# ----------------------------------------------------------------------
# حسابات الخدمة: حساب خاص لكل مستخدم إن أمكن، وإلا الحساب المشترك
# ----------------------------------------------------------------------
class Pool:
    """
    يعطي كل مستخدم Upstream خاص به. عند أول استخدام نحاول فتح حساب خدمة مستقل له؛
    لو بلغ حد الـ IP عند الخدمة نُلحقه بالحساب المشترك. عزل المحادثات بين المستخدمين
    تضمنه جداول الموقع (own_conv) في الحالتين، لا حساب الخدمة.
    """

    def __init__(self):
        self._cache = {}
        self._locks = defaultdict(threading.Lock)
        self._glock = threading.Lock()
        self._shared = None
        self._no_signup_until = 0

    def shared(self):
        with self._glock:
            if self._shared is None:
                self._shared = core.Upstream(os.environ.get("AGENT_PASSWORD", ""))
            return self._shared

    def _own(self, uid, creds):
        return core.Upstream(creds=creds, own=True,
                             on_refresh=lambda c, u=uid: store.set_upstream(u, "own", c))

    def for_user(self, user):
        uid = user["id"]
        with self._glock:
            lock = self._locks[uid]
        with lock:
            up = self._cache.get(uid)
            if up:
                return up
            kind, creds = store.get_upstream(uid)
            if kind == "own" and creds:
                up = self._own(uid, creds)
            elif kind == "shared":
                up = self.shared()
            else:
                creds = None
                if PER_USER_ACCOUNTS and time.time() > self._no_signup_until:
                    creds = core.signup_account(secrets.token_urlsafe(18))
                    if creds is None:                       # ip_limit: لا نكرر المحاولة 10 دقائق
                        self._no_signup_until = time.time() + 600
                if creds:
                    creds["ts"] = time.time()
                    store.set_upstream(uid, "own", creds)
                    up = self._own(uid, creds)
                else:
                    store.set_upstream(uid, "shared")
                    up = self.shared()
            self._cache[uid] = up
            return up


pool = Pool()


def get_up(user):
    try:
        return pool.for_user(user)
    except Exception as e:
        raise HTTPException(502, "تعذّر الاتصال بالخدمة: %s" % str(e)[:120])


# ----------------------------------------------------------------------
# SSE: مولّد → بث، مع نبضات حياة وخيط منتج وحدود تزامن
# ----------------------------------------------------------------------
_streams = threading.BoundedSemaphore(MAX_STREAMS)
_user_streams = defaultdict(int)
_us_lock = threading.Lock()


def _user_acquire(uid):
    with _us_lock:
        if _user_streams[uid] >= USER_STREAMS:
            return False
        _user_streams[uid] += 1
        return True


def _user_release(uid):
    with _us_lock:
        _user_streams[uid] -= 1
        if _user_streams[uid] <= 0:
            _user_streams.pop(uid, None)


def sse(gen_factory, uid, cid=None):
    if not _user_acquire(uid):
        raise HTTPException(429, "لديك عدد كبير من البثوث الجارية — انتظر انتهاء أحدها")
    if not _streams.acquire(blocking=False):
        _user_release(uid)
        raise HTTPException(503, "الخادم مشغول — حاول بعد قليل")
    q = queue.Queue()
    DONE = object()
    cancel = threading.Event()

    def produce():
        gen = None
        try:
            gen = gen_factory()
            for ev in gen:
                if cancel.is_set():
                    break
                if cid and ev.get("t") == "title" and ev.get("title"):
                    try:
                        store.conv_set_title(cid, str(ev["title"]))
                    except Exception:
                        pass
                q.put(ev)
        except Exception as e:
            q.put({"t": "error", "msg": str(e)[:250]})
            q.put({"t": "done", "need_clarify": False})
        finally:
            if gen is not None:
                try:
                    gen.close()
                except Exception:
                    pass
            if cid:
                try:
                    store.conv_touch(cid)
                except Exception:
                    pass
            q.put(DONE)
            _streams.release()
            _user_release(uid)

    threading.Thread(target=produce, daemon=True).start()

    def consume():
        try:
            yield "retry: 3000\n\n"
            while True:
                try:
                    ev = q.get(timeout=15)
                except queue.Empty:
                    yield ": ping\n\n"
                    continue
                if ev is DONE:
                    return
                yield "data: %s\n\n" % json.dumps(ev, ensure_ascii=False)
        finally:
            cancel.set()          # العميل غادر → يتوقف المنتج عند الحدث التالي

    return StreamingResponse(consume(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no",
        "Connection": "keep-alive"})


app = FastAPI(title="Agent Web", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(Guard)

SAFE_DL_TYPES = {
    "application/vnd.android.package-archive", "application/zip", "application/pdf",
    "application/json", "text/plain", "image/png", "image/jpeg", "image/gif", "image/webp",
}


# ----------------------------------------------------------------------
# الحساب: تسجيل / دخول / خروج
# ----------------------------------------------------------------------
@app.get("/api/me")
def me(request: Request):
    u = user_or_none(request)
    return {"ok": True, "authed": bool(u), "user": u["username"] if u else None,
            "signup_open": SIGNUP_OPEN, "need_invite": bool(ACCESS_CODE)}


def _start_session(request, user_id, username):
    token = store.create_session(user_id, client_ip(request), request.headers.get("user-agent", ""))
    r = JSONResponse({"ok": True, "user": username})
    set_session_cookie(r, request, token)
    return r


@app.post("/api/register")
def register(request: Request, b: dict = Body(...)):
    limit("register_ip", client_ip(request))
    if not SIGNUP_OPEN:
        raise HTTPException(403, "التسجيل مغلق حالياً")
    if ACCESS_CODE and not hmac.compare_digest(str(b.get("invite") or "").encode("utf-8"),
                                               ACCESS_CODE.encode("utf-8")):
        raise HTTPException(403, "رمز الدعوة خاطئ")
    username = security.norm_username(b.get("username"))
    password = str(b.get("password") or "")
    if not security.valid_username(username):
        raise HTTPException(400, "اسم المستخدم: 3–32 حرفاً إنجليزياً صغيراً أو أرقاماً أو _ . -")
    prob = security.password_problem(password)
    if prob:
        raise HTTPException(400, prob)
    try:
        uid = store.create_user(username, password)
    except store.UsernameTaken:
        raise HTTPException(409, "اسم المستخدم مستخدم من قبل")
    return _start_session(request, uid, username)


@app.post("/api/login")
def login(request: Request, b: dict = Body(...)):
    ip = client_ip(request)
    username = security.norm_username(b.get("username"))[:64]
    password = str(b.get("password") or "")[:256]
    keys = {"user_ip": "lf_ui:%s|%s" % (username, ip), "user": "lf_u:" + username, "ip": "lf_i:" + ip}
    wait = max(rl.peek(keys[k], *LOGIN_FAIL[k]) for k in keys)
    if wait:
        raise HTTPException(429, "محاولات دخول كثيرة — حاول بعد %d ثانية" % wait,
                            headers={"Retry-After": str(wait)})
    user = store.check_login(username, password)
    if not user:
        for k in keys:
            rl.record(keys[k])
        raise HTTPException(403, "اسم المستخدم أو كلمة السر غير صحيحة")
    rl.clear(keys["user_ip"])
    return _start_session(request, user["id"], user["username"])


@app.post("/api/logout")
def logout(request: Request):
    store.delete_session(token_of(request))
    r = JSONResponse({"ok": True})
    clear_session_cookie(r)
    return r


@app.post("/api/logout_all")
def logout_all(request: Request, user=Depends(current_user)):
    store.delete_user_sessions(user["id"])
    r = JSONResponse({"ok": True})
    clear_session_cookie(r)
    return r


# ----------------------------------------------------------------------
# المحادثات
# ----------------------------------------------------------------------
@app.get("/api/convs")
def api_convs(user=Depends(current_user)):
    return {"ok": True, "convs": store.conv_list(user["id"])}


@app.delete("/api/convs/{cid}")
def api_conv_delete(cid: str, user=Depends(current_user)):
    own_conv(user, cid)
    store.conv_delete(user["id"], cid)        # يزيلها من قائمتك فقط (تبقى عند الخدمة)
    return {"ok": True}


@app.post("/api/new")
def api_new(user=Depends(current_user)):
    limit("new_user", user["id"])
    if store.conv_count(user["id"]) >= MAX_CONVS:
        raise HTTPException(400, "وصلت للحد الأقصى من المحادثات — احذف بعضها")
    up = get_up(user)
    try:
        cid = up.new_conversation()
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)[:200]}, status_code=502)
    store.conv_add(user["id"], cid)
    return {"ok": True, "cid": cid}


@app.post("/api/upload")
async def api_upload(request: Request, cid: str, name: str, user=Depends(current_user)):
    await run_in_threadpool(own_conv, user, cid)
    limit("upload_user", user["id"])
    name = os.path.basename(urllib.parse.unquote(name)).strip()[:150] or "file.txt"
    name = re.sub(r"[\x00-\x1f\\/]", "_", name)
    try:
        if int(request.headers.get("content-length") or 0) > MAX_UPLOAD:
            raise HTTPException(413, "الملف كبير جداً (الحد %d MB)" % (MAX_UPLOAD // 1048576))
    except ValueError:
        raise HTTPException(400, "طلب غير صالح")
    chunks, size = [], 0
    async for chunk in request.stream():            # نقطع القراءة عند تجاوز الحد
        size += len(chunk)
        if size > MAX_UPLOAD:
            raise HTTPException(413, "الملف كبير جداً (الحد %d MB)" % (MAX_UPLOAD // 1048576))
        chunks.append(chunk)
    data = b"".join(chunks)
    if not data:
        raise HTTPException(400, "ملف فارغ")
    up = await run_in_threadpool(get_up, user)
    try:
        f = await run_in_threadpool(up.upload, cid, name, data)
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)[:200]}, status_code=502)
    return {"ok": True, "file": f}


@app.post("/api/chat")
def api_chat(b: dict = Body(...), user=Depends(current_user)):
    cid = own_conv(user, b.get("cid"))
    text = str(b.get("text") or "").strip()
    file = b.get("file") if isinstance(b.get("file"), dict) else None
    if file and not (AID_RE.match(str(file.get("artifactId") or "")) and file.get("filename")):
        raise HTTPException(400, "ملف غير صالح")
    if not text:
        raise HTTPException(400, "الرسالة فارغة")
    if len(text) > 100_000:
        raise HTTPException(413, "الرسالة طويلة جداً")
    limit("chat_user", user["id"])
    limit("chat_day", user["id"])
    up = get_up(user)
    if not store.conv_title(cid):
        store.conv_set_title(cid, text[:40])
    return sse(lambda: up.chat(cid, text, file=file), user["id"], cid)


@app.post("/api/clarify")
def api_clarify(b: dict = Body(...), user=Depends(current_user)):
    cid = own_conv(user, b.get("cid"))
    rid = str(b.get("requestId") or "")
    answers = b.get("answers")
    if not rid or not isinstance(answers, dict) or len(json.dumps(answers)) > 50_000:
        raise HTTPException(400, "إجابات غير صالحة")
    limit("clarify_user", user["id"])
    get_up(user).answer_clarify(cid, rid, answers)
    return {"ok": True}


@app.get("/api/watch/{cid}")
def api_watch(cid: str, after_clarify: int = 0, user=Depends(current_user)):
    own_conv(user, cid)
    limit("stream_user", user["id"])
    up = get_up(user)
    if after_clarify:
        return sse(lambda: up.watch_after_clarify(cid), user["id"], cid)

    def g():
        for o in up.watch(cid, wait_start=6):
            yield o
        yield {"t": "done", "need_clarify": False}
    return sse(g, user["id"], cid)


@app.get("/api/diag/sse")
def api_diag_sse(user=Depends(current_user)):
    """
    فحص النشر (لا يمسّ الخدمة الأصلية): 6 نبضات بفاصل ثانية عبر نفس مسار البث الحقيقي.
    deploy/smoke_test.py يقيس زمن وصولها: لو وصلت كلها دفعة واحدة بعد ~6 ثوانٍ فالبث
    مخزَّن مؤقتاً في مكان ما بين التطبيق والمتصفح (Nginx أو CDN).
    """
    limit("stream_user", user["id"])

    def g():
        for i in range(6):
            yield {"t": "tick", "i": i}
            time.sleep(1)
        yield {"t": "done", "need_clarify": False}
    return sse(g, user["id"])


@app.get("/api/history/{cid}")
def api_history(cid: str, user=Depends(current_user)):
    own_conv(user, cid)
    limit("history_user", user["id"])
    return {"ok": True, "events": get_up(user).history(cid)}


@app.get("/api/download/{cid}/{aid}")
def api_download(cid: str, aid: str, user=Depends(current_user)):
    own_conv(user, cid)
    if not AID_RE.match(aid):
        raise HTTPException(400, "معرّف ملف غير صالح")
    limit("download_user", user["id"])
    url = "%s/d/%s/%s" % (core.BASE, cid, aid)
    try:
        r = urllib.request.urlopen(urllib.request.Request(url), timeout=60)
    except urllib.error.HTTPError as e:
        raise HTTPException(e.code if e.code in (403, 404) else 502, "تعذّر جلب الملف")
    except Exception:
        raise HTTPException(502, "تعذّر جلب الملف")
    # الملفات مصدرها وكيل خارجي: نفرض التحميل كمرفق ولا نسمح بعرضها داخل موقعنا
    disp = r.headers.get("Content-Disposition") or ""
    if not disp.lower().startswith("attachment"):
        disp = 'attachment; filename="%s"' % aid
    headers = {"Content-Disposition": disp, "Content-Security-Policy": "sandbox; default-src 'none'"}
    if r.headers.get("Content-Length"):
        headers["Content-Length"] = r.headers["Content-Length"]
    ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    if ctype not in SAFE_DL_TYPES:
        ctype = "application/octet-stream"

    def it():
        try:
            while True:
                chunk = r.read(65536)
                if not chunk:
                    break
                yield chunk
        finally:
            r.close()
    return StreamingResponse(it(), media_type=ctype, headers=headers)


@app.get("/healthz")
def healthz():
    return {"ok": True, "time": int(time.time())}


# ----------------------------------------------------------------------
# تنظيف دوري
# ----------------------------------------------------------------------
def _janitor():
    while True:
        time.sleep(3600)
        try:
            store.purge_expired()
        except Exception:
            pass


threading.Thread(target=_janitor, daemon=True).start()


# ----------------------------------------------------------------------
# الواجهة
# ----------------------------------------------------------------------
@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC, "index.html"))


app.mount("/static", StaticFiles(directory=STATIC), name="static")
