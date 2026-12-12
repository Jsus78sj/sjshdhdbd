#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
preflight.py — فحص الإعداد قبل إقلاع الخدمة (يعمل كـ ExecStartPre في systemd).

  • في APP_ENV=production: أي خطأ → خروج بكود 1 فيمتنع الإقلاع ويظهر السبب في journalctl.
  • خارج production: الأخطاء تُطبع كتحذيرات فقط.

لا يستورد server.py (لا يحتاج fastapi) ويقرأ البيئة كما يراها التطبيق.
"""
import os
import stat
import sys

PLACEHOLDERS = {"", "change-me", "changeme", "غيّر-هذا-الرمز", "غيّرني", "example", "password"}


def check(environ=None):
    """يرجع (errors, warnings) كقوائم نصوص. `environ` اختياري (للاختبار)."""
    environ = os.environ if environ is None else environ

    def env(name, default=""):
        return environ.get(name, default)

    def flag(name, default):
        v = environ.get(name)
        return default if v is None else v.strip().lower() in ("1", "true", "yes", "on")

    errors, warns = [], []
    prod = env("APP_ENV").lower() == "production"

    # --- العنوان وHTTPS ---
    origin = env("SITE_ORIGIN").rstrip("/")
    if not origin:
        errors.append("SITE_ORIGIN غير محدد (مثال: https://agent.example.com) — يلزم لفحص Origin ضد CSRF")
    elif prod and not origin.startswith("https://"):
        errors.append("SITE_ORIGIN يجب أن يبدأ بـ https:// في الإنتاج (الحالي: %s)" % origin)
    if origin and origin.split("//", 1)[-1].split("/")[0].endswith("example.com"):
        errors.append("SITE_ORIGIN ما زال القيمة النموذجية (%s) — ضع دومينك الحقيقي" % origin)

    if not flag("TRUST_PROXY", False):
        errors.append("TRUST_PROXY=1 مطلوب خلف Nginx — وإلا يرى التطبيق IP الجميع 127.0.0.1 "
                      "فتتشارك كل الزوار حدود المعدل وحدود الدخول")
    if env("COOKIE_SECURE", "auto").strip().lower() in ("0", "false"):
        errors.append("COOKIE_SECURE=0 يعطّل علامة Secure على كوكي الجلسة — لا يصح في الإنتاج")

    # --- الأسرار ---
    key = env("DATA_KEY")
    if not key:
        warns.append("DATA_KEY فارغ: اعتماد حساب الخدمة (JWT) سيُخزَّن في القاعدة كنص عادي")
    elif len(key) < 16:
        errors.append("DATA_KEY قصير (أقل من 16 حرفاً)")
    else:
        try:
            import cryptography  # noqa: F401
        except ImportError:
            errors.append("DATA_KEY محدد لكن مكتبة cryptography غير مثبتة في الـ venv")

    code = env("ACCESS_CODE")
    signup = flag("ALLOW_SIGNUP", True)
    if signup and code.strip().lower() in PLACEHOLDERS:
        (errors if code else warns).append(
            "ACCESS_CODE %s والتسجيل مفتوح: أي زائر سيُنشئ حساباً ويستهلك حصة الخدمة"
            % ("ما زال القيمة الافتراضية" if code else "فارغ"))
    elif signup and 0 < len(code) < 8:
        warns.append("ACCESS_CODE قصير (أقل من 8 أحرف)")

    # --- القاعدة ---
    db = env("DB_PATH")
    if not db:
        warns.append("DB_PATH غير محدد: ستُنشأ القاعدة داخل مجلد التطبيق (قد يكون للقراءة فقط في systemd)")
    else:
        d = os.path.dirname(os.path.abspath(db))
        if not os.path.isdir(d):
            errors.append("مجلد القاعدة غير موجود: " + d)
        elif not os.access(d, os.W_OK):
            errors.append("لا صلاحية كتابة في مجلد القاعدة: " + d)
        if os.path.exists(db):
            mode = stat.S_IMODE(os.stat(db).st_mode)
            if mode & 0o077:
                warns.append("صلاحيات ملف القاعدة %s أوسع من 600" % oct(mode))

    # --- حد الرفع ---
    try:
        if int(env("MAX_UPLOAD_MB", "25")) < 1:
            errors.append("MAX_UPLOAD_MB يجب أن يكون ≥ 1")
    except ValueError:
        errors.append("MAX_UPLOAD_MB ليس رقماً")

    if not prod:
        warns = ["[تجاوز: ليس production] " + e for e in errors] + warns
        errors = []
    return errors, warns


def main():
    errors, warns = check()
    for w in warns:
        print("preflight ⚠ " + w, flush=True)
    for e in errors:
        print("preflight ✗ " + e, flush=True)
    if errors:
        print("preflight: رُفض الإقلاع (%d خطأ). عدّل /etc/agent-web/agent-web.env ثم: systemctl restart agent-web"
              % len(errors), flush=True)
        return 1
    print("preflight ✓ الإعداد سليم", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
