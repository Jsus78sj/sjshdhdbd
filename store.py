# -*- coding: utf-8 -*-
"""
store.py — قاعدة بيانات الموقع (SQLite، ملف واحد).

الجداول:
  users     حسابات الموقع + اعتماد حساب الخدمة (jwt…) — لا يخرج أبداً للمتصفح
  sessions  جلسات الدخول (نخزّن بصمة التوكن فقط، لا التوكن نفسه)
  convs     مالك كل محادثة → أساس عزل المستخدمين

تشفير اعتماد الخدمة: عيّن DATA_KEY (عبارة سر طويلة) وثبّت `cryptography`،
وإلا يُخزَّن كنص عادي في ملف صلاحياته 0600.
"""
import base64
import hashlib
import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager

import security

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DB_PATH", os.path.join(HERE, "data", "agent.db"))
SESSION_DAYS = int(os.environ.get("SESSION_DAYS", "30"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,
  pw_hash TEXT NOT NULL,
  created INTEGER NOT NULL,
  up_kind TEXT,
  up_creds TEXT
);
CREATE TABLE IF NOT EXISTS sessions(
  sid_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created INTEGER NOT NULL,
  expires INTEGER NOT NULL,
  last_seen INTEGER NOT NULL,
  ip TEXT, ua TEXT
);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
CREATE TABLE IF NOT EXISTS convs(
  cid TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  title TEXT NOT NULL DEFAULT '',
  created INTEGER NOT NULL,
  updated INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS convs_user ON convs(user_id, updated DESC);
"""


# ----------------------------------------------------------------------
# تشفير اعتماد الخدمة (اختياري)
# ----------------------------------------------------------------------
class Vault:
    def __init__(self, passphrase):
        self.f = None
        if passphrase:
            try:
                from cryptography.fernet import Fernet
            except ImportError:
                raise RuntimeError("DATA_KEY محدد لكن مكتبة cryptography غير مثبتة (pip install cryptography)")
            k = hashlib.pbkdf2_hmac("sha256", passphrase.encode(), b"agent-web/vault/v1", 200_000)
            self.f = Fernet(base64.urlsafe_b64encode(k))

    def seal(self, obj):
        raw = json.dumps(obj, ensure_ascii=False).encode()
        return ("f:" + self.f.encrypt(raw).decode()) if self.f else ("p:" + raw.decode())

    def open(self, s):
        if not s:
            return None
        if s.startswith("f:"):
            if not self.f:
                raise RuntimeError("البيانات مشفّرة لكن DATA_KEY غير محدد")
            return json.loads(self.f.decrypt(s[2:].encode()))
        return json.loads(s[2:])


vault = Vault(os.environ.get("DATA_KEY", ""))


# ----------------------------------------------------------------------
# الاتصال
# ----------------------------------------------------------------------
def init():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    raw = sqlite3.connect(DB_PATH, timeout=15)
    try:
        raw.execute("PRAGMA journal_mode=WAL")     # خارج أي معاملة
        raw.executescript(SCHEMA)
    finally:
        raw.close()
    try:
        os.chmod(DB_PATH, 0o600)
    except OSError:
        pass
    purge_expired()


@contextmanager
def db():
    c = sqlite3.connect(DB_PATH, timeout=15, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    try:
        c.execute("BEGIN IMMEDIATE")
        yield c
        c.execute("COMMIT")
    except Exception:
        try:
            c.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        c.close()


def now():
    return int(time.time())


def _sid_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


# ----------------------------------------------------------------------
# المستخدمون
# ----------------------------------------------------------------------
class UsernameTaken(Exception):
    pass


def create_user(username, password):
    h = security.hash_password(password)
    try:
        with db() as c:
            cur = c.execute("INSERT INTO users(username,pw_hash,created) VALUES(?,?,?)",
                            (username, h, now()))
            return cur.lastrowid
    except sqlite3.IntegrityError:
        raise UsernameTaken()


def check_login(username, password):
    """user dict لو صحيحة، وإلا None. يستهلك نفس الزمن حتى لو المستخدم غير موجود."""
    with db() as c:
        row = c.execute("SELECT id,username,pw_hash FROM users WHERE username=?", (username,)).fetchone()
    if not row:
        security.verify_password(password, security.DUMMY_HASH)
        return None
    if not security.verify_password(password, row["pw_hash"]):
        return None
    return {"id": row["id"], "username": row["username"]}


def user_count():
    with db() as c:
        return c.execute("SELECT COUNT(*) FROM users").fetchone()[0]


# ----------------------------------------------------------------------
# الجلسات
# ----------------------------------------------------------------------
def create_session(user_id, ip="", ua=""):
    token = secrets.token_urlsafe(32)
    t = now()
    with db() as c:
        c.execute("INSERT INTO sessions(sid_hash,user_id,created,expires,last_seen,ip,ua) VALUES(?,?,?,?,?,?,?)",
                  (_sid_hash(token), user_id, t, t + SESSION_DAYS * 86400, t, ip[:64], ua[:200]))
    return token


def session_user(token):
    """user dict للتوكن الصالح (ويجدّد الصلاحية إن مضى يوم)، وإلا None."""
    if not token or len(token) > 100:
        return None
    t = now()
    with db() as c:
        row = c.execute(
            "SELECT s.sid_hash, s.expires, s.last_seen, u.id, u.username FROM sessions s "
            "JOIN users u ON u.id=s.user_id WHERE s.sid_hash=?", (_sid_hash(token),)).fetchone()
        if not row or row["expires"] < t:
            return None
        if t - row["last_seen"] > 86400:
            c.execute("UPDATE sessions SET last_seen=?, expires=? WHERE sid_hash=?",
                      (t, t + SESSION_DAYS * 86400, row["sid_hash"]))
    return {"id": row["id"], "username": row["username"]}


def delete_session(token):
    if token:
        with db() as c:
            c.execute("DELETE FROM sessions WHERE sid_hash=?", (_sid_hash(token),))


def delete_user_sessions(user_id):
    with db() as c:
        c.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))


def purge_expired():
    with db() as c:
        c.execute("DELETE FROM sessions WHERE expires<?", (now(),))


# ----------------------------------------------------------------------
# حساب الخدمة لكل مستخدم
# ----------------------------------------------------------------------
def get_upstream(user_id):
    """(kind, creds) — kind: None | 'own' | 'shared'"""
    with db() as c:
        row = c.execute("SELECT up_kind, up_creds FROM users WHERE id=?", (user_id,)).fetchone()
    if not row:
        return None, None
    return row["up_kind"], vault.open(row["up_creds"])


def set_upstream(user_id, kind, creds=None):
    with db() as c:
        c.execute("UPDATE users SET up_kind=?, up_creds=? WHERE id=?",
                  (kind, vault.seal(creds) if creds else None, user_id))


# ----------------------------------------------------------------------
# المحادثات (الملكية)
# ----------------------------------------------------------------------
def conv_add(user_id, cid, title=""):
    t = now()
    with db() as c:
        c.execute("INSERT OR IGNORE INTO convs(cid,user_id,title,created,updated) VALUES(?,?,?,?,?)",
                  (cid, user_id, title[:80], t, t))


def conv_owner(cid):
    with db() as c:
        row = c.execute("SELECT user_id FROM convs WHERE cid=?", (cid,)).fetchone()
    return row["user_id"] if row else None


def conv_count(user_id):
    with db() as c:
        return c.execute("SELECT COUNT(*) FROM convs WHERE user_id=?", (user_id,)).fetchone()[0]


def conv_list(user_id, limit=200):
    with db() as c:
        rows = c.execute("SELECT cid,title,updated FROM convs WHERE user_id=? ORDER BY updated DESC LIMIT ?",
                         (user_id, limit)).fetchall()
    return [{"cid": r["cid"], "title": r["title"], "ts": r["updated"] * 1000} for r in rows]


def conv_title(cid):
    with db() as c:
        row = c.execute("SELECT title FROM convs WHERE cid=?", (cid,)).fetchone()
    return row["title"] if row else ""


def conv_set_title(cid, title):
    with db() as c:
        c.execute("UPDATE convs SET title=?, updated=? WHERE cid=?", (title[:80], now(), cid))


def conv_touch(cid):
    with db() as c:
        c.execute("UPDATE convs SET updated=? WHERE cid=?", (now(), cid))


def conv_delete(user_id, cid):
    with db() as c:
        c.execute("DELETE FROM convs WHERE cid=? AND user_id=?", (cid, user_id))
