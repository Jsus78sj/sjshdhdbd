# -*- coding: utf-8 -*-
"""
اختبار تكاملي للمرحلة 4 — يعمل على سيرفرين شغّالين:

    # طرفية 1 — الخدمة الوهمية
    uvicorn dev.mock_upstream:app --port 9001
    # طرفية 2 — الموقع (حدود صغيرة ليسهل الاختبار؛ ثم احذف قاعدة البيانات المؤقتة)
    AGENT_BASE=http://127.0.0.1:9001 DB_PATH=/tmp/t.db MAX_UPLOAD_MB=1 ./run.sh
    # طرفية 3
    python dev/test_phase4.py            # أو: BASE_URL=http://127.0.0.1:8000 python dev/test_phase4.py

يحتاج:  pip install requests
لا تشغّله على سيرفر إنتاج (ينشئ مستخدمين ويستهلك حدود المعدل).
"""
import json
import os
import sys
import uuid

import requests

BASE = os.environ.get("BASE_URL", "http://127.0.0.1:8000").rstrip("/")
H = {"X-Requested-With": "agent-web"}
ok_count = 0


def check(cond, msg):
    global ok_count
    if not cond:
        print("✗ FAIL:", msg)
        sys.exit(1)
    ok_count += 1
    print("✓", msg)


def session():
    s = requests.Session()
    s.headers.update(H)
    return s


def register(s, name, pw="pass-word-123", **extra):
    return s.post(BASE + "/api/register", json=dict(username=name, password=pw, **extra))


def events(resp):
    out = []
    for line in resp.iter_lines(decode_unicode=True):
        if line and line.startswith("data:"):
            out.append(json.loads(line[5:]))
    return out


tag = uuid.uuid4().hex[:6]
alice, bob = "alice" + tag, "bob" + tag

# ---------- بوابة الدخول ----------
anon = session()
check(anon.get(BASE + "/api/convs").status_code == 401, "بدون دخول → 401")
check(anon.get(BASE + "/api/me").json()["authed"] is False, "/api/me يخبر أنك غير مسجّل")

# ---------- CSRF ----------
r = requests.post(BASE + "/api/login", json={"username": alice, "password": "x"})      # بدون الترويسة
check(r.status_code == 403, "POST بدون X-Requested-With → 403 (CSRF)")
r = requests.post(BASE + "/api/login", json={"username": alice, "password": "x"},
                  headers=dict(H, Origin="https://evil.example"))
check(r.status_code == 403, "POST من Origin غريب → 403")

# ---------- تسجيل ----------
a = session()
r = register(a, alice)
check(r.status_code == 200 and r.json()["ok"], "تسجيل alice")
ck = [c for c in a.cookies if c.name in ("sid", "__Host-sid")]
check(len(ck) == 1, "كوكي الجلسة موجود")
set_cookie = r.headers.get("set-cookie", "")
check("httponly" in set_cookie.lower() and "samesite=lax" in set_cookie.lower(), "الكوكي HttpOnly + SameSite=Lax")
check("jwt" not in r.text.lower() and "jwt" not in json.dumps(dict(r.headers)).lower(), "لا JWT في رد التسجيل")
check(register(session(), alice).status_code == 409, "اسم مكرر → 409")
check(register(session(), "x").status_code == 400, "اسم قصير → 400")
check(register(session(), "okname" + tag, "short").status_code == 400, "كلمة سر ضعيفة → 400")
check(a.get(BASE + "/api/me").json()["user"] == alice, "/api/me يرجع المستخدم")

# ---------- محادثة + بث ----------
r = a.post(BASE + "/api/new")
check(r.status_code == 200 and r.json()["ok"], "إنشاء محادثة")
cid = r.json()["cid"]
r = a.post(BASE + "/api/chat", json={"cid": cid, "text": "مرحبا"}, stream=True)
ev = events(r)
check(any(e["t"] == "done" for e in ev) and any(e["t"] == "file" for e in ev), "بث الرد والملف يعمل")
check(any(c["cid"] == cid for c in a.get(BASE + "/api/convs").json()["convs"]), "المحادثة في قائمة alice")

# ---------- عزل المستخدمين ----------
b = session()
check(register(b, bob).status_code == 200, "تسجيل bob")
check(not b.get(BASE + "/api/convs").json()["convs"], "bob لا يرى محادثات alice")
for method, url, kw in [
    ("get", "/api/history/" + cid, {}),
    ("get", "/api/watch/" + cid, {}),
    ("get", "/api/download/%s/art-apk-1" % cid, {}),
    ("post", "/api/chat", {"json": {"cid": cid, "text": "x"}}),
    ("post", "/api/clarify", {"json": {"cid": cid, "requestId": "r", "answers": {}}}),
    ("post", "/api/upload?cid=%s&name=a.txt" % cid, {"data": b"hi"}),
    ("delete", "/api/convs/" + cid, {}),
]:
    r = getattr(b, method)(BASE + url, **kw)
    check(r.status_code == 404, "bob → %s %s يرجع 404" % (method.upper(), url.split("?")[0]))
check(a.get(BASE + "/api/history/" + cid).status_code == 200, "alice ما زالت ترى محادثتها")

# ---------- تحميل مُحصَّن ----------
r = a.get(BASE + "/api/download/%s/art-apk-1" % cid)
check(r.status_code == 200 and r.headers.get("content-disposition", "").lower().startswith("attachment"),
      "التحميل كمرفق")
check("sandbox" in r.headers.get("content-security-policy", ""), "CSP sandbox على التحميل")

# ---------- رفع: حد الحجم ----------
r = a.post(BASE + "/api/upload?cid=%s&name=big.bin" % cid, data=b"0" * (2 * 1024 * 1024))
check(r.status_code == 413, "رفع 2MB مع MAX_UPLOAD_MB=1 → 413")
r = a.post(BASE + "/api/upload?cid=%s&name=ok.txt" % cid, data=b"hello")
check(r.status_code == 200 and r.json()["ok"], "رفع ملف صغير يعمل")

# ---------- ترويسات الأمان ----------
r = a.get(BASE + "/")
check("content-security-policy" in r.headers and r.headers.get("x-frame-options") == "DENY", "ترويسات الأمان")

# ---------- دخول خاطئ → قفل ----------
c = session()
codes = [c.post(BASE + "/api/login", json={"username": alice, "password": "wrong-pass"}).status_code for _ in range(6)]
check(codes[:5] == [403] * 5 and codes[5] == 429, "5 محاولات خاطئة ثم 429: %s" % codes)
c2 = session()
r = c2.post(BASE + "/api/login", json={"username": alice, "password": "pass-word-123"})
check(r.status_code == 429, "القفل يشمل نفس (المستخدم+IP) حتى بكلمة صحيحة")

# ---------- معدل الرسائل ----------
n429 = 0
for i in range(12):
    r = b.post(BASE + "/api/new")
    if r.status_code == 429:
        n429 += 1
check(n429 == 0, "12 محادثة جديدة تحت حد الساعة (20)")
# chat_user = 10/دقيقة
cid_b = b.get(BASE + "/api/convs").json()["convs"][0]["cid"]
codes = []
for i in range(12):
    rr = b.post(BASE + "/api/chat", json={"cid": cid_b, "text": "رسالة %d" % i}, stream=True)
    if rr.status_code == 200:
        events(rr)
    codes.append(rr.status_code)
check(429 in codes, "حد الرسائل يعمل: %s" % codes)

# ---------- خروج ----------
r = a.post(BASE + "/api/logout")
check(r.status_code == 200, "logout")
check(a.get(BASE + "/api/convs").status_code == 401, "بعد الخروج الجلسة لا تعمل")

print("\nنجحت %d فحصاً" % ok_count)
