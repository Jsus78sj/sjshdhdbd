#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
backup.py — نسخة احتياطية متسقة لقاعدة SQLite (آمنة أثناء عمل الموقع، حتى بوضع WAL).

    python3 deploy/backup.py [--db PATH] [--dest DIR] [--keep N]
    python3 deploy/backup.py --verify FILE.db.gz        # فحص نسخة موجودة

يستخدم واجهة backup في SQLite (لا نسخ ملف خام قد يكون نصف مكتوب)، ثم يفحص النسخة
(PRAGMA integrity_check)، يضغطها بصلاحيات 600، ويحذف الأقدم ويبقي آخر N.
⚠ النسخة تحوي اعتماد حساب الخدمة مشفّراً بـ DATA_KEY: احفظ المفتاح بشكل منفصل.
"""
import argparse
import gzip
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time

NAME_RE = re.compile(r"^agent-\d{8}-\d{6}\.db\.gz$")


def integrity(path):
    c = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    try:
        r = c.execute("PRAGMA integrity_check").fetchone()[0]
        users = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    finally:
        c.close()
    return r, users


def backup(db, dest, keep):
    if not os.path.isfile(db):
        raise SystemExit("backup: القاعدة غير موجودة: " + db)
    os.makedirs(dest, mode=0o700, exist_ok=True)
    os.chmod(dest, 0o700)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = os.path.join(dest, "agent-%s.db.gz" % stamp)
    tmpdir = tempfile.mkdtemp(prefix=".bk-", dir=dest)       # على نفس القرص → os.replace ذرّي
    try:
        raw = os.path.join(tmpdir, "copy.db")
        src = sqlite3.connect(db, timeout=30)
        dst = sqlite3.connect(raw)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        res, users = integrity(raw)
        if res != "ok":
            raise SystemExit("backup: فشل فحص سلامة النسخة: " + res)
        part = out + ".part"
        with open(raw, "rb") as fi, open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as fo:
            with gzip.GzipFile(fileobj=fo, mode="wb", compresslevel=6, mtime=0) as gz:
                shutil.copyfileobj(fi, gz)
        os.replace(part, out)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    old = sorted(f for f in os.listdir(dest) if NAME_RE.match(f))
    for f in old[:-keep] if keep > 0 else []:
        os.remove(os.path.join(dest, f))
    print("backup ✓ %s (%d مستخدم، %d KB) — محفوظ %d نسخة"
          % (out, users, os.path.getsize(out) // 1024, min(len(old), keep)))
    return out


def verify(path):
    tmp = tempfile.mkdtemp(prefix="bkv-")
    try:
        raw = os.path.join(tmp, "v.db")
        with gzip.open(path, "rb") as fi, open(raw, "wb") as fo:
            shutil.copyfileobj(fi, fo)
        res, users = integrity(raw)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("verify %s: integrity=%s, users=%d" % (path, res, users))
    return res == "ok"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=os.environ.get("DB_PATH", ""))
    ap.add_argument("--dest", default="/var/backups/agent-web")
    ap.add_argument("--keep", type=int, default=14)
    ap.add_argument("--verify", metavar="FILE")
    a = ap.parse_args()
    if a.verify:
        return 0 if verify(a.verify) else 1
    if not a.db:
        ap.error("حدّد --db أو متغير DB_PATH")
    os.umask(0o077)
    backup(a.db, a.dest, a.keep)
    return 0


if __name__ == "__main__":
    sys.exit(main())
