#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
smoke_test.py — اختبار دخان للموقع بعد النشر (مكتبة بايثون القياسية فقط).

    python3 deploy/smoke_test.py https://agent.example.com
    python3 deploy/smoke_test.py https://agent.example.com --user alice --password '...'
    SMOKE_PASSWORD=... python3 deploy/smoke_test.py https://agent.example.com --user alice

بلا حساب: يفحص التحويل إلى HTTPS والشهادة والترويسات وحماية CSRF وإغلاق منفذ التطبيق.
مع حساب: يفحص أيضاً الكوكي، **وأهم فحص: أن البث (SSE) يصل حيّاً لا دفعة واحدة** (/api/diag/sse
يرسل 6 نبضات بفاصل ثانية؛ لو كان Nginx يخزّنها مؤقتاً تصل كلها بعد ~6 ثوانٍ فيفشل الفحص).

رابط http://… (محلي) يتخطى فحوص TLS/HSTS/الكوكي الآمن. كود الخروج 1 عند أي فشل.
لا تستخدم حساب مسؤول؛ أنشئ حساباً عادياً للفحص (الدخول الخاطئ يُحتسب في قفل المحاولات).
"""
import argparse
import http.client
import json
import os
import re
import socket
import ssl
import sys
import time
import urllib.parse

CSRF = {"X-Requested-With": "agent-web"}
results = []


def ok(msg):
    results.append(True)
    print("  ✓ " + msg)


def bad(msg):
    results.append(False)
    print("  ✗ " + msg)


def skip(msg):
    print("  – " + msg)


def check(cond, good, fail):
    (ok if cond else bad)(good if cond else fail)
    return cond


class Site:
    def __init__(self, url, timeout=10, insecure=False):
        u = urllib.parse.urlparse(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise SystemExit("رابط غير صالح: " + url)
        self.scheme, self.host = u.scheme, u.hostname
        self.port = u.port or (443 if u.scheme == "https" else 80)
        self.timeout, self.insecure = timeout, insecure

    @property
    def https(self):
        return self.scheme == "https"

    def ctx(self):
        c = ssl.create_default_context()
        if self.insecure:
            c.check_hostname = False
            c.verify_mode = ssl.CERT_NONE
        return c

    def conn(self, scheme=None, port=None):
        scheme = scheme or self.scheme
        port = port or self.port
        if scheme == "https":
            return http.client.HTTPSConnection(self.host, port, timeout=self.timeout, context=self.ctx())
        return http.client.HTTPConnection(self.host, port, timeout=self.timeout)

    def req(self, method, path, headers=None, body=None, **kw):
        c = self.conn(**kw)
        try:
            c.request(method, path, body=body, headers=headers or {})
            r = c.getresponse()
            return r.status, r.getheaders(), r.read(200_000)
        finally:
            c.close()


def hvals(headers, name):
    return [v for k, v in headers if k.lower() == name]


# ----------------------------------------------------------------------
def check_redirect(s):
    print("• التحويل من HTTP إلى HTTPS")
    try:
        st, h, _ = s.req("GET", "/smoke", scheme="http", port=80)
    except OSError as e:
        return bad("تعذّر الاتصال بالمنفذ 80: %s" % e)
    loc = (hvals(h, "location") or [""])[0]
    check(st in (301, 308) and loc.startswith("https://" + s.host),
          "HTTP → %s %s" % (st, loc), "لا تحويل إلى https (الحالة %s، Location=%r)" % (st, loc))


def check_tls(s):
    print("• شهادة TLS")
    try:
        with socket.create_connection((s.host, s.port), timeout=s.timeout) as raw:
            with s.ctx().wrap_socket(raw, server_hostname=s.host) as t:
                cert = t.getpeercert()
                proto = t.version()
    except (ssl.SSLError, OSError) as e:
        return bad("فشل التحقق من الشهادة: %s" % e)
    ok("الشهادة صالحة لهذا الدومين (%s)" % proto)
    check(proto in ("TLSv1.2", "TLSv1.3"), "بروتوكول حديث", "بروتوكول قديم: %s" % proto)
    if cert:
        left = (ssl.cert_time_to_seconds(cert["notAfter"]) - time.time()) / 86400
        check(left >= 14, "تنتهي بعد %d يوماً" % left,
              "الشهادة تنتهي بعد %d يوماً فقط — تحقق من التجديد التلقائي (certbot renew --dry-run)" % left)
    else:
        skip("تخطّي فحص الانتهاء (--insecure)")


def check_basics(s):
    print("• الصفحة والترويسات")
    st, h, body = s.req("GET", "/")
    check(st == 200 and b"<html" in body.lower(), "الصفحة الرئيسية 200", "الصفحة الرئيسية أعادت %s" % st)
    for name, want in (("content-security-policy", None), ("x-content-type-options", "nosniff"),
                       ("x-frame-options", "deny")):
        vals = hvals(h, name)
        good = len(vals) == 1 and (want is None or vals[0].lower() == want)
        check(good, "%s موجود مرة واحدة" % name,
              "%s: المتوقع قيمة واحدة، الموجود %r (أُضيفت من Nginx أيضاً؟ احذفها من Nginx)" % (name, vals))
    if s.https:
        hsts = hvals(h, "strict-transport-security")
        check(len(hsts) == 1, "HSTS موجود مرة واحدة",
              "HSTS غائب أو مكرّر %r — تأكد من X-Forwarded-Proto في Nginx" % hsts)
    srv = (hvals(h, "server") or [""])[0]
    check(not re.search(r"\d", srv), "ترويسة Server لا تكشف إصداراً (%r)" % srv,
          "ترويسة Server تكشف إصداراً: %r (server_tokens off / --no-server-header)" % srv)
    st, _, _ = s.req("GET", "/static/app.js")
    check(st == 200, "/static/app.js يُخدَّم", "/static/app.js أعاد %s" % st)

    st, _, b = s.req("GET", "/healthz")
    try:
        good = st == 200 and json.loads(b).get("ok") is True
    except ValueError:
        good = False
    check(good, "/healthz سليم", "/healthz أعاد %s" % st)


def check_auth_gates(s):
    print("• بوابة الدخول وحماية CSRF")
    st, _, _ = s.req("GET", "/api/convs")
    check(st == 401, "/api/convs بلا دخول → 401", "/api/convs بلا دخول أعاد %s (المتوقع 401)" % st)
    st, _, b = s.req("GET", "/api/me")
    try:
        authed = json.loads(b).get("authed")
    except ValueError:
        authed = None
    check(st == 200 and authed is False, "/api/me يعيد authed=false", "/api/me غير متوقع: %s %r" % (st, b[:80]))
    st, _, _ = s.req("POST", "/api/login", {"Content-Type": "application/json"},
                     json.dumps({"username": "x", "password": "y"}))
    check(st == 403, "POST بلا ترويسة X-Requested-With → 403", "طلب بلا ترويسة CSRF قُبل (%s)" % st)


def check_app_port(s, app_port):
    print("• منفذ التطبيق الخلفي")
    try:
        socket.create_connection((s.host, app_port), timeout=3).close()
        bad("المنفذ %d مفتوح من الخارج! يجب أن يستمع uvicorn على 127.0.0.1 فقط (جدار ناري)" % app_port)
    except OSError:
        ok("المنفذ %d غير متاح من الخارج" % app_port)


def login(s, user, pw):
    body = json.dumps({"username": user, "password": pw})
    c = s.conn()
    try:
        c.request("POST", "/api/login", body=body, headers=dict(CSRF, **{"Content-Type": "application/json"}))
        r = c.getresponse()
        data = r.read()
        return r.status, r.getheaders(), data
    finally:
        c.close()


def check_session_and_sse(s, user, pw):
    print("• الجلسة والبث الحيّ")
    st, h, _ = login(s, user, pw)
    if not check(st == 200, "تسجيل الدخول", "فشل الدخول (%s) — تحقق من الحساب" % st):
        return
    sc = hvals(h, "set-cookie")
    if not check(len(sc) >= 1, "كوكي الجلسة مُرسَل", "لا كوكي جلسة"):
        return
    low = sc[0].lower()
    check("httponly" in low and "samesite=lax" in low, "الكوكي HttpOnly + SameSite=Lax",
          "الكوكي ينقصه HttpOnly/SameSite: %s" % sc[0].split("=")[0])
    if s.https:
        check("secure" in low and sc[0].startswith("__Host-"), "الكوكي Secure وببادئة __Host-",
              "الكوكي بلا Secure/__Host- (تحقق من X-Forwarded-Proto وTRUST_PROXY)")
    cookie = sc[0].split(";", 1)[0]

    # --- البث: يجب أن تصل النبضات تباعاً لا دفعة واحدة ---
    c = s.conn()
    times = []
    try:
        t0 = time.monotonic()
        c.request("GET", "/api/diag/sse", headers={"Cookie": cookie})
        r = c.getresponse()
        if not check(r.status == 200, "/api/diag/sse يستجيب 200",
                     "/api/diag/sse أعاد %s (هل نُشر server.py الجديد؟)" % r.status):
            return
        check("text/event-stream" in (r.getheader("content-type") or ""), "نوع المحتوى text/event-stream",
              "نوع المحتوى خاطئ: %s" % r.getheader("content-type"))
        while True:
            line = r.readline()
            if not line:
                break
            line = line.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            try:
                ev = json.loads(line[5:])
            except ValueError:
                continue
            if ev.get("t") == "tick":
                times.append(time.monotonic() - t0)
            elif ev.get("t") == "done":
                break
    except OSError as e:
        bad("انقطع البث أثناء الفحص: %s" % e)
    finally:
        c.close()
    if len(times) < 5:
        return bad("وصلت %d نبضة فقط من 6" % len(times))
    spread = times[-1] - times[0]
    live = times[0] < 2.5 and spread >= 3.0
    check(live, "البث حيّ: أول نبضة بعد %.1fs والباقي موزّع على %.1fs" % (times[0], spread),
          "البث مخزَّن مؤقتاً! أول نبضة بعد %.1fs ووصل الباقي خلال %.1fs فقط → تحقق من "
          "proxy_buffering off في مسار /api/(chat|watch|diag) ومن أي CDN/وكيل أمامه" % (times[0], spread))

    s.req("POST", "/api/logout", dict(CSRF, Cookie=cookie))


# ----------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("url")
    ap.add_argument("--user")
    ap.add_argument("--password", default=os.environ.get("SMOKE_PASSWORD"))
    ap.add_argument("--insecure", action="store_true", help="لا تتحقق من الشهادة (شهادة staging)")
    ap.add_argument("--app-port", type=int, default=8000)
    ap.add_argument("--timeout", type=float, default=10)
    a = ap.parse_args(argv)

    s = Site(a.url, a.timeout, a.insecure)
    print("فحص %s\n" % a.url)
    try:
        if s.https:
            check_redirect(s)
            check_tls(s)
        else:
            skip("رابط http: تخطّي فحوص التحويل وTLS وHSTS")
        check_basics(s)
        check_auth_gates(s)
        if s.https:
            check_app_port(s, a.app_port)
        if a.user and a.password:
            check_session_and_sse(s, a.user, a.password)
        else:
            print("• الجلسة والبث الحيّ")
            skip("تخطّي — مرّر --user و--password (أو SMOKE_PASSWORD) لفحص البث الحيّ، وهو أهم فحص")
    except (OSError, http.client.HTTPException) as e:
        bad("تعذّر الاتصال: %s" % e)

    fails = results.count(False)
    print("\n%s — %d نجح، %d فشل" % ("✅ سليم" if not fails else "❌ توجد مشاكل", results.count(True), fails))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
