# -*- coding: utf-8 -*-
"""
اختبار أدوات النشر (المرحلة 5) — مكتبة بايثون القياسية فقط، بلا شبكة وبلا صلاحيات root:

    python3 dev/test_deploy.py

يغطي:
  1) render.py وقوالب nginx/systemd (لا متغيّر ناقص/زائد، بنية nginx، أهم التوجيهات في مسار البث)
  2) preflight.py (إعدادات سليمة/خطرة)
  3) backup.py (نسخة متسقة أثناء كتابة متزامنة، التدوير، الصلاحيات، الفحص)
  4) smoke_test.py ضد خادم وهمي: بث حيّ ← ينجح، بث مخزَّن مؤقتاً ← يفشل
  5) install.sh في بيئة وهمية (PREFIX + أوامر نظام وهمية): توليد الملفات وإعادة التشغيل idempotent

لا يختبر nginx/certbot/systemd الحقيقية — لهذا استخدم deploy/smoke_test.py على الخادم بعد النشر.
"""
import gzip
import http.server
import json
import os
import re
import shutil
import sqlite3
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEPLOY = os.path.join(ROOT, "deploy")
sys.path.insert(0, DEPLOY)

import render as render_mod      # noqa: E402
import preflight                 # noqa: E402

n_ok = 0


def check(cond, msg):
    global n_ok
    if not cond:
        print("✗ FAIL:", msg)
        sys.exit(1)
    n_ok += 1
    print("✓", msg)


def read(*p):
    with open(os.path.join(*p), encoding="utf-8") as f:
        return f.read()


# ======================================================================
print("\n— 1) القوالب")
HTTPS_VARS = dict(DOMAIN="agent.mysite.org", PORT="8000", MAX_BODY_MB="26", H2_LISTEN=" http2", H2_DIRECTIVE="")
tpl = read(DEPLOY, "nginx", "agent-web.https.conf.tpl")
conf = render_mod.render(tpl, HTTPS_VARS)
check(not re.search(r"@[A-Z][A-Z0-9_]*@", conf), "nginx: لا متغيرات غير مستبدلة")
check(conf.count("{") == conf.count("}"), "nginx: الأقواس متوازنة")
try:
    render_mod.render(tpl, {k: v for k, v in HTTPS_VARS.items() if k != "PORT"})
    check(False, "render يجب أن يرفض متغيراً ناقصاً")
except KeyError:
    check(True, "render يرفض متغيراً ناقصاً")
try:
    render_mod.render(tpl, dict(HTTPS_VARS, EXTRA="x"))
    check(False, "render يجب أن يرفض متغيراً زائداً")
except KeyError:
    check(True, "render يرفض متغيراً زائداً (يكشف خطأ إملائي)")


def location_block(text, header):
    i = text.index(header)
    j = text.index("{", i)
    depth, k = 0, j
    while True:
        depth += text[k] == "{"
        depth -= text[k] == "}"
        if depth == 0:
            return text[i:k + 1]
        k += 1


sse = location_block(conf, "location ~ ^/api/(chat|watch/|diag/sse)")
check("proxy_buffering off" in sse, "مسار البث: proxy_buffering off")
check(re.search(r"proxy_read_timeout\s+3[0-9]{3}s", sse) is not None, "مسار البث: مهلة قراءة طويلة")
check("gzip off" in sse and "proxy_cache off" in sse, "مسار البث: لا ضغط ولا كاش")
up = location_block(conf, "location = /api/upload")
check("proxy_request_buffering off" in up and "client_max_body_size 26m" in up, "الرفع: دفق مباشر وحد 26m")
check("X-Real-IP         $remote_addr" in conf and "X-Forwarded-Proto $scheme" in conf,
      "تمرير X-Real-IP وX-Forwarded-Proto (يلزمهما TRUST_PROXY وHSTS/الكوكي الآمن)")
check("X-Forwarded-For   $remote_addr" in conf and "$proxy_add_x_forwarded_for" not in conf,
      "لا نثق بسلسلة X-Forwarded-For من العميل")
check("add_header Content-Security-Policy" not in conf and "Strict-Transport-Security" not in conf,
      "لا ترويسات أمان مكرّرة في nginx (يضيفها التطبيق)")
check("ssl_stapling" not in conf.replace("(لا OCSP stapling", ""), "لا OCSP stapling (Let's Encrypt أوقفته)")
check(conf.count("location ~ ^/api/(login|register)$") == 1 and "agent_auth" in conf, "حدّ صارم لمسار الدخول")
for ver_vars, expect in (
        (dict(H2_LISTEN=" http2", H2_DIRECTIVE=""), "listen 443 ssl http2;"),
        (dict(H2_LISTEN="", H2_DIRECTIVE="http2 on;"), "http2 on;")):
    c = render_mod.render(tpl, dict(HTTPS_VARS, **ver_vars))
    check(expect in c, "نسخة nginx: " + expect)
http_conf = render_mod.render(read(DEPLOY, "nginx", "agent-web.http.conf.tpl"), {"DOMAIN": "agent.mysite.org"})
check("acme-challenge" in http_conf and "ssl_certificate" not in http_conf, "قالب الإقلاع: HTTP فقط بلا شهادة")

svc = render_mod.render(read(DEPLOY, "systemd", "agent-web.service.tpl"),
                        dict(SVC_USER="agentweb", APP_DIR="/opt/agent-web", ENV_FILE="/etc/agent-web/agent-web.env", PORT="8000"))
check("--workers 1" in svc and "--host 127.0.0.1" in svc, "systemd: عملية واحدة وعلى loopback فقط")
check("ExecStartPre=" in svc and "preflight.py" in svc and "NoNewPrivileges=yes" in svc, "systemd: preflight وتحصين")
check("--timeout-graceful-shutdown" in svc and "StartLimitBurst" in svc, "systemd: إيقاف لطيف وحدّ إعادة المحاولة")

if shutil.which("systemd-analyze"):
    with tempfile.TemporaryDirectory() as d:
        app = os.path.join(d, "app")
        os.makedirs(os.path.join(app, "venv", "bin"))
        os.makedirs(os.path.join(app, "deploy"))
        for exe in ("python", "uvicorn"):
            p = os.path.join(app, "venv", "bin", exe)
            open(p, "w").write("#!/bin/sh\n")
            os.chmod(p, 0o755)
        env = os.path.join(d, "env")
        open(env, "w").close()
        open(os.path.join(app, "deploy", "preflight.py"), "w").close()
        files = []
        for name, extra in (("agent-web.service", dict(PORT="8000")),
                            ("agent-web-backup.service", dict(BACKUP_DIR=d, BACKUP_KEEP="14", STATE_DIR=d))):
            out = os.path.join(d, name)
            render_mod_text = render_mod.render(read(DEPLOY, "systemd", name + ".tpl"),
                                                dict(SVC_USER="root", APP_DIR=app, ENV_FILE=env, **extra))
            open(out, "w").write(render_mod_text)
            files.append(out)
        files.append(os.path.join(DEPLOY, "systemd", "agent-web-backup.timer"))
        r = subprocess.run(["systemd-analyze", "verify"] + files, capture_output=True, text=True)
        bad = [l for l in (r.stdout + r.stderr).splitlines()
               if re.search(r"Unknown (key|section)|Failed to parse|Invalid|not executable|Unknown lvalue", l)]
        check(not bad, "systemd-analyze verify: الوحدات الثلاث بلا أخطاء " + (str(bad) if bad else ""))
else:
    print("– تخطّي systemd-analyze (غير متوفر)")

# ======================================================================
print("\n— 2) preflight")
GOOD = dict(APP_ENV="production", SITE_ORIGIN="https://agent.mysite.org", TRUST_PROXY="1",
            DATA_KEY="k" * 40, ACCESS_CODE="Invite-Code-123", DB_PATH=os.path.join(tempfile.gettempdir(), "x.db"))
e, w = preflight.check(GOOD)
check(not e, "إعداد إنتاجي سليم يمرّ " + str(e))
cases = [
    ("SITE_ORIGIN http في الإنتاج", dict(SITE_ORIGIN="http://agent.mysite.org"), "https://"),
    ("بلا TRUST_PROXY", dict(TRUST_PROXY="0"), "TRUST_PROXY"),
    ("COOKIE_SECURE=0", dict(COOKIE_SECURE="0"), "COOKIE_SECURE"),
    ("DATA_KEY قصير", dict(DATA_KEY="short"), "DATA_KEY"),
    ("ACCESS_CODE افتراضي", dict(ACCESS_CODE="CHANGE-ME"), "ACCESS_CODE"),
    ("دومين نموذجي", dict(SITE_ORIGIN="https://agent.example.com"), "النموذجية"),
    ("مجلد قاعدة غير موجود", dict(DB_PATH="/no/such/dir/x.db"), "مجلد القاعدة"),
]
for name, patch, needle in cases:
    e, w = preflight.check(dict(GOOD, **patch))
    check(any(needle in x for x in e), "يرفض: " + name)
e, w = preflight.check(dict(GOOD, ACCESS_CODE="", ALLOW_SIGNUP="0"))
check(not e and not w, "التسجيل مغلق → لا حاجة لرمز دعوة")
e, w = preflight.check(dict(GOOD, ACCESS_CODE=""))
check(not e and any("ACCESS_CODE" in x for x in w), "تسجيل مفتوح بلا رمز → تحذير فقط")
e, w = preflight.check(dict(GOOD, APP_ENV="dev", SITE_ORIGIN="http://localhost:8000", TRUST_PROXY="0"))
check(not e and w, "خارج production تتحول الأخطاء إلى تحذيرات")
r = subprocess.run([sys.executable, os.path.join(DEPLOY, "preflight.py")], env={"PATH": os.environ["PATH"], "APP_ENV": "production"},
                   capture_output=True, text=True)
check(r.returncode == 1 and "رُفض الإقلاع" in r.stdout, "preflight كسكربت: كود خروج 1 عند الخطأ")

# ======================================================================
print("\n— 3) النسخ الاحتياطي")
with tempfile.TemporaryDirectory() as d:
    dbp = os.path.join(d, "agent.db")
    senv = dict(os.environ, DB_PATH=dbp)
    subprocess.run([sys.executable, "-c",
                    "import sys; sys.path.insert(0, %r); import store; store.init(); "
                    "[store.create_user('user%%d' %% i, 'pass-word-%%d' %% i) for i in range(5)]" % ROOT],
                   check=True, env=senv)
    stop = threading.Event()
    written = [0]

    def writer():                       # كتابة متزامنة أثناء النسخ (WAL)
        c = sqlite3.connect(dbp, timeout=30)
        i = 0
        while not stop.is_set():
            c.execute("INSERT INTO convs(cid,user_id,title,created,updated) VALUES(?,?,?,?,?)",
                      ("cid%07d" % i, 1, "t", 0, 0))
            c.commit()
            i += 1
            written[0] = i
        c.close()
    th = threading.Thread(target=writer)
    th.start()
    time.sleep(0.2)
    dest = os.path.join(d, "bk")
    outs = []
    for _ in range(3):
        r = subprocess.run([sys.executable, os.path.join(DEPLOY, "backup.py"), "--db", dbp, "--dest", dest, "--keep", "2"],
                           capture_output=True, text=True)
        check(r.returncode == 0 and "backup ✓" in r.stdout, "نسخة ناجحة: " + r.stdout.strip()[-60:])
        time.sleep(1.1)                 # اسم الملف بالثانية
    stop.set()
    th.join()
    files = sorted(os.listdir(dest))
    check(len(files) == 2 and all(f.endswith(".db.gz") for f in files), "التدوير يبقي آخر 2 فقط: %s" % files)
    check(stat.S_IMODE(os.stat(dest).st_mode) == 0o700, "مجلد النسخ 700")
    check(all(stat.S_IMODE(os.stat(os.path.join(dest, f)).st_mode) == 0o600 for f in files), "ملفات النسخ 600")
    check(not any(f.startswith(".bk-") for f in os.listdir(dest)), "لا مخلّفات مؤقتة")
    r = subprocess.run([sys.executable, os.path.join(DEPLOY, "backup.py"), "--verify", os.path.join(dest, files[-1])],
                       capture_output=True, text=True)
    check(r.returncode == 0 and "integrity=ok" in r.stdout and "users=5" in r.stdout, "فحص النسخة: " + r.stdout.strip())
    check(written[0] > 0, "حدثت كتابات متزامنة أثناء النسخ (%d)" % written[0])
    bad = os.path.join(d, "bad.db.gz")
    with gzip.open(bad, "wb") as f:
        f.write(b"not a database" * 100)
    r = subprocess.run([sys.executable, os.path.join(DEPLOY, "backup.py"), "--verify", bad], capture_output=True, text=True)
    check(r.returncode != 0, "نسخة تالفة تُكتشف")
    r = subprocess.run([sys.executable, os.path.join(DEPLOY, "backup.py"), "--db", os.path.join(d, "none.db"), "--dest", dest],
                       capture_output=True, text=True)
    check(r.returncode != 0, "قاعدة غير موجودة → فشل صريح")

# ======================================================================
print("\n— 3b) الاستعادة (restore.sh)")
if shutil.which("bash"):
    with tempfile.TemporaryDirectory() as d:
        state = os.path.join(d, "state")
        os.makedirs(state)
        dbp = os.path.join(state, "agent.db")
        senv = dict(os.environ, DB_PATH=dbp)
        subprocess.run([sys.executable, "-c",
                        "import sys; sys.path.insert(0, %r); import store; store.init(); "
                        "[store.create_user('user%%d' %% i, 'pass-word-%%d' %% i) for i in range(5)]" % ROOT],
                       check=True, env=senv)
        bk = os.path.join(d, "bk")
        subprocess.run([sys.executable, os.path.join(DEPLOY, "backup.py"), "--db", dbp, "--dest", bk], check=True,
                       capture_output=True)
        good = os.path.join(bk, os.listdir(bk)[0])
        c = sqlite3.connect(dbp)
        c.execute("DELETE FROM users WHERE id > 1")          # "كارثة": فقدان حسابات
        c.commit()
        c.close()
        open(dbp + "-wal", "wb").write(b"junk-from-old-db")     # بقايا WAL يجب أن تُحذف
        sb = os.path.join(d, "bin")
        os.makedirs(sb)
        for name in ("systemctl",):
            open(os.path.join(sb, name), "w").write('#!/bin/sh\necho "$@" >> %s/sc.log\n' % d)
            os.chmod(os.path.join(sb, name), 0o755)
        renv = dict(os.environ, PATH=sb + os.pathsep + os.environ["PATH"], STATE_DIR=state, SKIP_CHOWN="1",
                    YES="1", PYTHON=sys.executable)
        r = subprocess.run(["bash", os.path.join(DEPLOY, "restore.sh"), good], env=renv, capture_output=True, text=True)
        check(r.returncode == 0 and "تمت الاستعادة" in r.stdout, "الاستعادة تنجح: " + r.stderr[-200:])
        c = sqlite3.connect(dbp)
        check(c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 5, "عاد الحسابات الخمسة")
        c.close()
        check(not os.path.exists(dbp + "-wal"), "حُذفت بقايا WAL القديمة")
        check(stat.S_IMODE(os.stat(dbp).st_mode) == 0o600, "القاعدة المستعادة 600")
        check(any(".before-restore." in f for f in os.listdir(state)), "حُفظت القاعدة السابقة بجانبها")
        log_ = read(d, "sc.log").split("\n")
        check(log_[:2] == ["stop agent-web", "start agent-web"], "أُوقفت الخدمة ثم شُغّلت: %s" % log_[:2])
        bad = os.path.join(d, "bad.db.gz")
        with gzip.open(bad, "wb") as f:
            f.write(b"garbage" * 200)
        before = open(dbp, "rb").read()
        r = subprocess.run(["bash", os.path.join(DEPLOY, "restore.sh"), bad], env=renv, capture_output=True, text=True)
        check(r.returncode != 0 and open(dbp, "rb").read() == before, "نسخة تالفة تُرفض دون المساس بالقاعدة")

# ======================================================================
print("\n— 4) smoke_test.py ضد خادم وهمي")
import smoke_test   # noqa: E402


class Stub(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version, sys_version = "stub", ""          # لا يكشف إصدار بايثون في ترويسة Server
    buffered = False
    sec = {"Content-Security-Policy": "default-src 'self'", "X-Content-Type-Options": "nosniff",
           "X-Frame-Options": "DENY"}

    def log_message(self, *a):
        pass

    def send_json(self, code, obj, extra=None):
        b = json.dumps(obj).encode()
        self.send_response(code)
        for k, v in dict(self.sec, **(extra or {})).items():
            self.send_header(k, v)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/":
            b = b"<html><body>hi</body></html>"
            self.send_response(200)
            for k, v in self.sec.items():
                self.send_header(k, v)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        elif self.path == "/static/app.js":
            self.send_json(200, {})
        elif self.path == "/healthz":
            self.send_json(200, {"ok": True})
        elif self.path == "/api/me":
            self.send_json(200, {"ok": True, "authed": False})
        elif self.path == "/api/convs":
            self.send_json(401, {"detail": "auth"})
        elif self.path == "/api/diag/sse":
            if "sid=good" not in (self.headers.get("Cookie") or ""):
                return self.send_json(401, {"detail": "auth"})
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            pending = b""
            for i in range(7):
                ev = {"t": "tick", "i": i} if i < 6 else {"t": "done"}
                chunk = ("data: %s\n\n" % json.dumps(ev)).encode()
                if type(self).buffered:
                    pending += chunk                       # يحاكي proxy_buffering on
                else:
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                    self.wfile.flush()
                if i < 6:
                    time.sleep(1)
            if pending:
                self.wfile.write(b"%x\r\n%s\r\n" % (len(pending), pending))
            self.wfile.write(b"0\r\n\r\n")
        else:
            self.send_json(404, {})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n)
        if self.headers.get("X-Requested-With") != "agent-web":
            return self.send_json(403, {"detail": "csrf"})
        if self.path == "/api/login":
            d = json.loads(body or b"{}")
            if d.get("username") == "alice" and d.get("password") == "pw":
                return self.send_json(200, {"ok": True}, {"Set-Cookie": "sid=good; HttpOnly; SameSite=Lax; Path=/"})
            return self.send_json(403, {"detail": "bad"})
        self.send_json(200, {"ok": True})


class TS(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def run_smoke(buffered, creds=True):
    Stub.buffered = buffered
    srv = TS(("127.0.0.1", 0), Stub)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    args = ["http://127.0.0.1:%d" % srv.server_address[1]] + (["--user", "alice", "--password", "pw"] if creds else [])
    smoke_test.results.clear()
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = smoke_test.main(args)
    srv.shutdown()
    return rc, buf.getvalue()


rc, out = run_smoke(buffered=False)
check(rc == 0 and "البث حيّ" in out, "بث حيّ → الفحص ينجح")
rc, out = run_smoke(buffered=True)
check(rc == 1 and "البث مخزَّن مؤقتاً" in out, "بث مخزَّن → الفحص يفشل ويشرح السبب")
rc, out = run_smoke(buffered=False, creds=False)
check(rc == 0 and "تخطّي" in out, "بلا حساب: يتخطى فحص البث ولا يفشل")

# ======================================================================
print("\n— 5) install.sh في بيئة وهمية")
bash = shutil.which("bash")
if not bash:
    print("– تخطّي (bash غير متوفر)")
else:
    class Health(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

    hs = http.server.HTTPServer(("127.0.0.1", 0), Health)
    threading.Thread(target=hs.serve_forever, daemon=True).start()
    port = hs.server_address[1]

    with tempfile.TemporaryDirectory() as d:
        prefix = os.path.join(d, "root")
        bindir = os.path.join(d, "bin")
        os.makedirs(bindir)
        log = os.path.join(d, "calls.log")

        def stub(name, body):
            p = os.path.join(bindir, name)
            open(p, "w").write("#!/bin/sh\n" + body + "\n")
            os.chmod(p, 0o755)

        stub("nginx", 'echo "nginx $@" >> %s\n'
                      'if [ "$1" = "-v" ]; then echo "nginx version: nginx/$(cat %s/nginx_version)" >&2; fi' % (log, d))
        stub("systemctl", 'echo "systemctl $@" >> %s' % log)
        stub("journalctl", "true")
        stub("certbot", 'echo "certbot $@" >> %s\n'
                        'mkdir -p "%s/etc/letsencrypt/live/agent.mysite.org"\n'
                        'touch "%s/etc/letsencrypt/live/agent.mysite.org/fullchain.pem"' % (log, prefix, prefix))
        # الكود المصدر: نسخة من المشروع (لتجنّب لمس الأصل) مع قالب يمرّ
        src = os.path.join(d, "src")
        shutil.copytree(ROOT, src, ignore=shutil.ignore_patterns("data", "__pycache__", ".git"))
        open(os.path.join(d, "nginx_version"), "w").write("1.24.0")

        envp = dict(os.environ, PATH=bindir + os.pathsep + os.environ["PATH"], PREFIX=prefix, SKIP_VENV="1",
                    DOMAIN="agent.mysite.org", EMAIL="me@mysite.org", PORT=str(port), APP_DIR="/opt/agent-web-t")
        envp.pop("ACCESS_CODE", None)

        def run_install():
            return subprocess.run([bash, os.path.join(src, "deploy", "install.sh")], env=envp, capture_output=True, text=True)

        r = run_install()
        check(r.returncode == 0, "install.sh ينتهي بنجاح (أول تثبيت)\n" + (r.stderr[-800:] if r.returncode else ""))
        P = lambda p: prefix + p       # noqa: E731
        envf = P("/etc/agent-web/agent-web.env")
        check(os.path.isfile(envf) and stat.S_IMODE(os.stat(envf).st_mode) == 0o600, "ملف البيئة بصلاحيات 600")
        env1 = read(envf)
        m = re.search(r"^ACCESS_CODE=(\S+)$", env1, re.M)
        check(m and m.group(1) in r.stdout, "رمز الدعوة المولّد يُعرض مرة واحدة")
        gen_env = dict(l.split("=", 1) for l in env1.splitlines() if "=" in l and not l.startswith("#"))
        check(gen_env["DB_PATH"] == "/var/lib/agent-web/agent.db", "مسار القاعدة الإنتاجي")
        gen_env["DB_PATH"] = os.path.join(d, "agent.db")        # المسار الحقيقي غير موجود في البيئة الوهمية
        e, w = preflight.check(gen_env)
        check(not e and not w, "الإعداد المولّد يجتاز preflight الإنتاجي بلا تحذيرات " + str(e + w))
        ngx = read(P("/etc/nginx/conf.d/agent-web.conf"))
        check("proxy_buffering off" in ngx and "listen 443 ssl http2;" in ngx and "agent.mysite.org" in ngx,
              "nginx الكامل مولَّد (إصدار 1.24 → http2 في listen)")
        check(os.path.isfile(P("/etc/nginx/conf.d/00-agent-web-catchall.conf")), "ملف رفض الطلبات الغريبة")
        calls = read(log)
        check("certbot certonly --webroot" in calls and "--staging" not in calls, "certbot استُدعي (بدون staging)")
        check(os.path.isfile(P("/etc/letsencrypt/renewal-hooks/deploy/agent-web-reload-nginx.sh")), "hook إعادة تحميل nginx بعد التجديد")
        unit = read(P("/etc/systemd/system/agent-web.service"))
        check("User=agentweb" in unit and "WorkingDirectory=/opt/agent-web-t" in unit and "--port %d" % port in unit,
              "وحدة systemd مولَّدة بالمسارات الصحيحة")
        check(os.path.isfile(P("/etc/systemd/system/agent-web-backup.timer")), "مؤقّت النسخ الاحتياطي")
        check("systemctl restart agent-web.service" in calls and "enable agent-web.service agent-web-backup.timer" in calls,
              "تفعيل وإعادة تشغيل الخدمة")
        check(os.path.isfile(P("/opt/agent-web-t/server.py")) and not os.path.exists(P("/opt/agent-web-t/dev")),
              "الكود نُسخ دون مجلد dev")

        # إعادة التشغيل: يحافظ على الإعدادات ويحدّث الكود، ويستعمل صيغة nginx الجديدة
        open(os.path.join(d, "nginx_version"), "w").write("1.26.1")
        open(os.path.join(src, "NEWFILE"), "w").write("x")
        r = run_install()
        check(r.returncode == 0, "إعادة التشغيل (تحديث) تنجح")
        check(read(envf) == env1, "ملف البيئة لم يتغيّر (نفس DATA_KEY والرمز)")
        check(m.group(1) not in r.stdout, "الرمز لا يُعرض ثانية")
        ngx2 = read(P("/etc/nginx/conf.d/agent-web.conf"))
        check("http2 on;" in ngx2 and "listen 443 ssl http2;" not in ngx2, "nginx 1.26 → توجيه http2 on")
        check(os.path.isfile(P("/opt/agent-web-t/NEWFILE")), "الكود حُدّث")
        check("setup in progress" not in read(P("/etc/nginx/conf.d/agent-web.conf")), "التحديث لا يمرّ ببوابة HTTP المؤقتة")
        check("certbot certonly" not in read(log).split("systemctl restart agent-web.service")[-1],
              "لا إعادة إصدار للشهادة الموجودة")

        # مدخلات خاطئة
        for bad_env, needle in ((dict(DOMAIN="agent.example.com"), "النموذجية"), (dict(DOMAIN="Bad_Domain"), "DOMAIN"),
                                (dict(EMAIL="nope"), "EMAIL"), (dict(APP_DIR="/"), "APP_DIR")):
            r = subprocess.run([bash, os.path.join(src, "deploy", "install.sh")], env=dict(envp, **bad_env),
                               capture_output=True, text=True)
            check(r.returncode != 0 and needle in r.stderr, "يرفض مدخلاً خاطئاً: %s" % list(bad_env.values())[0])
        # حماية من حذف مجلد غريب
        stranger = P("/opt/stranger")
        os.makedirs(stranger)
        open(os.path.join(stranger, "precious.txt"), "w").write("keep")
        r = subprocess.run([bash, os.path.join(src, "deploy", "install.sh")], env=dict(envp, APP_DIR="/opt/stranger"),
                           capture_output=True, text=True)
        check(r.returncode != 0 and os.path.exists(os.path.join(stranger, "precious.txt")),
              "لا يحذف APP_DIR غير فارغ لا يخصّه")
    hs.shutdown()

print("\n✅ كل الفحوص نجحت (%d)" % n_ok)
