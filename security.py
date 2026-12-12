# -*- coding: utf-8 -*-
"""
security.py — أدوات الأمان (بدون مكتبات خارجية):
  • RateLimiter  : نافذة منزلقة في الذاكرة (عملية واحدة؛ للتوسّع لعدة عمليات استبدله بـ Redis)
  • hash_password / verify_password : scrypt مع ملح عشوائي
  • valid_username / valid_password
"""
import hashlib
import hmac
import re
import secrets
import threading
import time
from collections import defaultdict, deque


# ----------------------------------------------------------------------
# تحديد المعدل
# ----------------------------------------------------------------------
class RateLimiter:
    def __init__(self):
        self._h = defaultdict(deque)
        self._lock = threading.Lock()
        self._last_gc = time.time()

    def _prune(self, dq, window, now):
        while dq and now - dq[0] >= window:
            dq.popleft()

    def peek(self, key, limit, window):
        """ثوانٍ للانتظار لو تجاوز الحد، وإلا 0. لا يسجّل شيئاً."""
        now = time.time()
        with self._lock:
            dq = self._h[key]
            self._prune(dq, window, now)
            if len(dq) >= limit:
                return max(1, int(window - (now - dq[0])) + 1)
            return 0

    def record(self, key, window=None):
        with self._lock:
            self._h[key].append(time.time())
        self._gc()

    def hit(self, key, limit, window):
        """يسجّل المحاولة لو مسموحة. يرجع 0 (مسموح) أو ثوانٍ للانتظار."""
        now = time.time()
        with self._lock:
            dq = self._h[key]
            self._prune(dq, window, now)
            if len(dq) >= limit:
                return max(1, int(window - (now - dq[0])) + 1)
            dq.append(now)
        self._gc()
        return 0

    def clear(self, key):
        with self._lock:
            self._h.pop(key, None)

    def _gc(self, every=300, max_age=86400):
        now = time.time()
        if now - self._last_gc < every:
            return
        with self._lock:
            self._last_gc = now
            for k in [k for k, dq in self._h.items() if not dq or now - dq[-1] > max_age]:
                del self._h[k]


# ----------------------------------------------------------------------
# كلمات السر (scrypt)
# ----------------------------------------------------------------------
_N, _R, _P = 2 ** 14, 8, 1


def hash_password(password):
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return "scrypt$%d$%d$%d$%s$%s" % (_N, _R, _P, salt.hex(), h.hex())


def verify_password(password, stored):
    try:
        algo, n, r, p, salt, h = stored.split("$")
        if algo != "scrypt":
            return False
        calc = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt),
                              n=int(n), r=int(r), p=int(p), dklen=len(h) // 2)
        return hmac.compare_digest(calc.hex(), h)
    except Exception:
        return False


# يُستخدم لمطابقة زمن الرد عندما لا يوجد المستخدم (منع تعداد أسماء المستخدمين بالتوقيت)
DUMMY_HASH = hash_password(secrets.token_hex(8))


# ----------------------------------------------------------------------
# تحقق من المدخلات
# ----------------------------------------------------------------------
_USER_RE = re.compile(r"^[a-z0-9][a-z0-9_.\-]{2,31}$")


def norm_username(u):
    return str(u or "").strip().lower()


def valid_username(u):
    return bool(_USER_RE.match(u))


def password_problem(p):
    """نص المشكلة بالعربي، أو None لو صالحة."""
    p = str(p or "")
    if len(p) < 8:
        return "كلمة السر أقصر من 8 أحرف"
    if len(p) > 128:
        return "كلمة السر طويلة جداً"
    if p.strip() != p:
        return "كلمة السر لا يجب أن تبدأ أو تنتهي بمسافة"
    if len(set(p)) < 4:
        return "كلمة السر ضعيفة جداً"
    return None
