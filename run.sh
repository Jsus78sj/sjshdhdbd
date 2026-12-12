#!/usr/bin/env bash
# تشغيل الموقع:  ./run.sh   (ثم افتح http://localhost:8000)
# للإنتاج خلف Nginx:  TRUST_PROXY=1 SITE_ORIGIN=https://example.com ACCESS_CODE=... DATA_KEY=... ./run.sh
cd "$(dirname "$0")"
pip install -q -r requirements.txt
umask 077   # ملف قاعدة البيانات يُنشأ بصلاحيات المالك فقط
# --workers 1 مقصود: حدود المعدل والبثوث تُحفظ في ذاكرة العملية
exec uvicorn server:app --host "${HOST:-127.0.0.1}" --port "${PORT:-8000}" --proxy-headers --forwarded-allow-ips="127.0.0.1"
