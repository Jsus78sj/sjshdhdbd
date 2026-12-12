#!/usr/bin/env bash
# =====================================================================
# install.sh — نشر agent-web على VPS (Debian / Ubuntu) بأمر واحد:
#   Nginx + HTTPS (Let's Encrypt) + uvicorn تحت systemd + نسخ احتياطي يومي.
#
#   sudo DOMAIN=agent.example.com EMAIL=you@example.com ./deploy/install.sh
#
# شروط مسبقة: الدومين يشير (سجل A/AAAA) إلى هذا الخادم، والمنفذان 80 و443 مفتوحان.
# السكربت idempotent: إعادة تشغيله = تحديث الكود + إعادة التشغيل، ويحافظ على /etc/agent-web/agent-web.env.
#
# متغيرات اختيارية:
#   ACCESS_CODE=...        رمز الدعوة (يُولَّد عشوائياً في أول تثبيت إن لم تحدده)
#   STAGING=1              شهادة تجريبية من Let's Encrypt (لتجنّب حدود الإصدار أثناء التجربة)
#   SKIP_CERT=1            لا تُصدر شهادة (استخدم شهادة موجودة في /etc/letsencrypt/live/$DOMAIN)
#   CATCHALL=0             لا ترفض الطلبات لدومين غير دومينك (عند مشاركة الخادم مع مواقع أخرى)
#   REMOVE_DEFAULT_SITE=0  لا تعطّل موقع nginx الافتراضي
#   SETUP_UFW=1            اضبط الجدار الناري (SSH المكتشف + 80 + 443)؛ تأكد أن منفذ SSH صحيح أولاً
#   APP_DIR PORT SVC_USER BACKUP_KEEP  مسارات/منفذ/مستخدم/عدد النسخ (انظر الأعلى)
# =====================================================================
set -Eeuo pipefail

DOMAIN="${DOMAIN:-}"
EMAIL="${EMAIL:-}"
APP_DIR="${APP_DIR:-/opt/agent-web}"
SVC_USER="${SVC_USER:-agentweb}"
PORT="${PORT:-8000}"
STAGING="${STAGING:-0}"
SKIP_CERT="${SKIP_CERT:-0}"
CATCHALL="${CATCHALL:-1}"
REMOVE_DEFAULT_SITE="${REMOVE_DEFAULT_SITE:-1}"
SETUP_UFW="${SETUP_UFW:-0}"
BACKUP_KEEP="${BACKUP_KEEP:-14}"
INVITE="${ACCESS_CODE:-}"
# للاختبار الآلي فقط (بيئة وهمية بلا تثبيت حقيقي). لا تستخدمهما في الإنتاج.
PREFIX="${PREFIX:-}"
SKIP_VENV="${SKIP_VENV:-0}"

ENV_DIR=/etc/agent-web
ENV_FILE=$ENV_DIR/agent-web.env
STATE_DIR=/var/lib/agent-web
BACKUP_DIR=/var/backups/agent-web
NGINX_CONF_DIR=/etc/nginx/conf.d
SYSTEMD_DIR=/etc/systemd/system
LE_LIVE=/etc/letsencrypt/live
WEBROOT=/var/www/certbot

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
render() { python3 "$SRC/deploy/render.py" "$@"; }
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
trap 'echo "✗ فشل السكربت عند السطر $LINENO (الأمر: $BASH_COMMAND)" >&2' ERR

log()  { printf '\n\033[1;34m▶ %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m⚠ %s\033[0m\n' "$*" >&2; }
die()  { printf '\033[1;31m✗ %s\033[0m\n' "$*" >&2; exit 1; }
P()    { printf '%s%s' "$PREFIX" "$1"; }                 # مسار تحت PREFIX (فارغ في الإنتاج)
own()  { [ -n "$PREFIX" ] || chown "$@"; }
ver_ge() { [ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -n1)" = "$2" ]; }   # $1 >= $2 ؟

# ---------------------------------------------------------------- فحوص أولية
[ -z "$PREFIX" ] && [ "$(id -u)" -ne 0 ] && die "شغّله بصلاحية root:  sudo DOMAIN=... EMAIL=... $0"
[[ "$DOMAIN" =~ ^([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$ ]] || die "DOMAIN مطلوب وبصيغة صحيحة (حروف صغيرة)، مثال: DOMAIN=agent.example.com"
[[ "$DOMAIN" == example.com || "$DOMAIN" == *.example.com ]] && die "DOMAIN ما زال القيمة النموذجية"
if [ "$SKIP_CERT" != 1 ]; then
  [[ "$EMAIL" =~ ^[^@\ ]+@[^@\ ]+\.[^@\ ]+$ ]] || die "EMAIL مطلوب لإشعارات Let's Encrypt (أو SKIP_CERT=1)"
fi
[[ "$PORT" =~ ^[0-9]+$ ]] || die "PORT غير صالح"
[[ "$APP_DIR" == /?* && "$APP_DIR" != "/" ]] || die "APP_DIR غير صالح"
[ -f "$SRC/server.py" ] || die "شغّل السكربت من داخل مجلد المشروع (لم أجد server.py في $SRC)"
if [ -z "$PREFIX" ]; then
  command -v apt-get >/dev/null || die "هذا السكربت لـ Debian/Ubuntu. على توزيعة أخرى اتبع الخطوات اليدوية في DEPLOY.md"
  getent hosts "$DOMAIN" >/dev/null || warn "الدومين $DOMAIN لا يُحلّ إلى IP بعد — أصلح سجل DNS وإلا ستفشل الشهادة"
fi

# ---------------------------------------------------------------- الحزم
log "تثبيت الحزم (nginx, certbot, python3-venv)"
if [ -z "$PREFIX" ]; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq nginx certbot python3 python3-venv ca-certificates
fi

# ---------------------------------------------------------------- المستخدم والمجلدات
log "مستخدم الخدمة والمجلدات"
if ! id "$SVC_USER" >/dev/null 2>&1; then
  [ -n "$PREFIX" ] || useradd --system --home-dir "$STATE_DIR" --no-create-home --shell /usr/sbin/nologin "$SVC_USER"
fi
install -d -m 700 "$(P $STATE_DIR)" "$(P $BACKUP_DIR)"
own "$SVC_USER:$SVC_USER" "$(P $STATE_DIR)" "$(P $BACKUP_DIR)"
install -d -m 700 "$(P $ENV_DIR)"
install -d -m 755 "$(P $WEBROOT)" "$(P $APP_DIR)"

# ---------------------------------------------------------------- الكود + venv
log "نسخ الكود إلى $APP_DIR"
if [ "$(cd "$(P $APP_DIR)" && pwd)" != "$SRC" ]; then
  if [ -n "$(ls -A "$(P $APP_DIR)" | grep -vx venv || true)" ] && [ ! -f "$(P $APP_DIR)/server.py" ]; then
    die "APP_DIR=$APP_DIR ليس فارغاً وليس تثبيتاً سابقاً — اختر مساراً آخر (لن أحذف شيئاً لا أعرفه)"
  fi
  find "$(P $APP_DIR)" -mindepth 1 -maxdepth 1 ! -name venv -exec rm -rf {} +
  tar -C "$SRC" --exclude=./venv --exclude=./data --exclude=./dev --exclude=__pycache__ --exclude=.git --exclude='*.pyc' -cf - . \
    | tar -C "$(P $APP_DIR)" -xf -
fi
chmod -R u=rwX,go=rX "$(P $APP_DIR)"          # الكود للقراءة فقط على المستخدم الخدمي
own -R root:root "$(P $APP_DIR)"

if [ "$SKIP_VENV" != 1 ]; then
  log "بيئة بايثون ومتطلباتها"
  [ -x "$APP_DIR/venv/bin/python" ] || python3 -m venv "$APP_DIR/venv"
  "$APP_DIR/venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"
  chmod -R go-w "$APP_DIR/venv"
fi

# ---------------------------------------------------------------- ملف البيئة
NEW_ACCESS=""
if [ -f "$(P $ENV_FILE)" ]; then
  log "ملف البيئة موجود — لن أغيّره ($ENV_FILE)"
  grep -q "^SITE_ORIGIN=https://$DOMAIN\$" "$(P $ENV_FILE)" || warn "SITE_ORIGIN في $ENV_FILE لا يطابق https://$DOMAIN — عدّله يدوياً"
else
  log "إنشاء $ENV_FILE"
  gen() { python3 -c 'import secrets; print(secrets.token_urlsafe(24))'; }
  NEW_ACCESS="${INVITE:-$(gen)}"
  [[ "$NEW_ACCESS" =~ ^[A-Za-z0-9._~+-]{8,64}$ ]] || die "ACCESS_CODE: 8–64 حرفاً من A-Z a-z 0-9 . _ ~ + -"
  ( umask 077
    cat > "$(P $ENV_FILE)" <<EOF
APP_ENV=production
SITE_ORIGIN=https://$DOMAIN
TRUST_PROXY=1
DB_PATH=$STATE_DIR/agent.db
ACCESS_CODE=$NEW_ACCESS
ALLOW_SIGNUP=1
DATA_KEY=$(gen)$(gen)
MAX_UPLOAD_MB=25
EOF
  )
fi
chmod 600 "$(P $ENV_FILE)"
own root:root "$(P $ENV_FILE)"
MAX_UP="$(sed -n 's/^MAX_UPLOAD_MB=\([0-9]\{1,4\}\).*/\1/p' "$(P $ENV_FILE)" | tail -n1)"
MAX_BODY=$(( ${MAX_UP:-25} + 1 ))

# ---------------------------------------------------------------- nginx
NGX_VER=""
if command -v nginx >/dev/null 2>&1; then
  NGX_VER="$(nginx -v 2>&1 | sed -n 's|.*nginx/\([0-9][0-9.]*\).*|\1|p')"
fi
[ -n "$NGX_VER" ] || die "لم أستطع تحديد إصدار nginx"
if ver_ge "$NGX_VER" 1.25.1; then H2_LISTEN=""; H2_DIRECTIVE="http2 on;"; else H2_LISTEN=" http2"; H2_DIRECTIVE=""; fi

install -d -m 755 "$(P $NGINX_CONF_DIR)"

apply_nginx() {   # apply_nginx اسم_الملف مسار_المولَّد — يتحقق بـ nginx -t ويتراجع عند الفشل
  local dst bak=""
  dst="$(P $NGINX_CONF_DIR)/$1"
  if [ -f "$dst" ]; then bak="$TMP/bak.$1"; cp -p "$dst" "$bak"; fi
  install -m 644 "$2" "$dst"
  if nginx -t 2>"$TMP/nginx.err"; then return 0; fi
  cat "$TMP/nginx.err" >&2
  if [ -n "$bak" ]; then cp -p "$bak" "$dst"; else rm -f "$dst"; fi
  return 1
}
reload_nginx() { systemctl enable nginx >/dev/null 2>&1 || true; systemctl reload nginx 2>/dev/null || systemctl restart nginx; }

if [ "$REMOVE_DEFAULT_SITE" = 1 ] && [ -L "$(P /etc/nginx/sites-enabled/default)" ]; then
  log "تعطيل موقع nginx الافتراضي (الرابط فقط؛ الملف الأصلي باقٍ في sites-available)"
  rm -f "$(P /etc/nginx/sites-enabled/default)"
fi

# بوابة HTTP المؤقتة تلزم فقط قبل وجود الشهادة؛ عند التحديث نتخطاها حتى لا ينقطع الموقع لحظة
if [ ! -e "$(P $LE_LIVE)/$DOMAIN/fullchain.pem" ]; then
  log "nginx: بوابة HTTP لإثبات الدومين"
  render "$SRC/deploy/nginx/agent-web.http.conf.tpl" "$TMP/http.conf" "DOMAIN=$DOMAIN"
  apply_nginx agent-web.conf "$TMP/http.conf" || die "إعداد nginx الأولي فشل (الرسالة أعلاه)"
fi

if [ "$CATCHALL" = 1 ]; then
  cp "$SRC/deploy/nginx/catchall.http.conf.tpl" "$TMP/catchall.conf"
  if ver_ge "$NGX_VER" 1.19.4; then
    printf '\n' >> "$TMP/catchall.conf"; cat "$SRC/deploy/nginx/catchall.https.conf.tpl" >> "$TMP/catchall.conf"
  fi
  apply_nginx 00-agent-web-catchall.conf "$TMP/catchall.conf" \
    || warn "تعذّر تفعيل رفض الطلبات الغريبة (غالباً default_server موجود في موقع آخر). غير حرج — أو شغّل بـ CATCHALL=0"
fi
reload_nginx

# ---------------------------------------------------------------- الشهادة
HTTPS_READY=0
if [ -e "$(P $LE_LIVE)/$DOMAIN/fullchain.pem" ]; then
  log "الشهادة موجودة مسبقاً لـ $DOMAIN"
  HTTPS_READY=1
elif [ "$SKIP_CERT" = 1 ]; then
  warn "SKIP_CERT=1 ولا توجد شهادة في $LE_LIVE/$DOMAIN — سيبقى الموقع على HTTP مؤقتاً"
else
  log "إصدار شهادة Let's Encrypt"
  extra=(); [ "$STAGING" = 1 ] && extra+=(--staging)
  certbot certonly --webroot -w "$WEBROOT" -d "$DOMAIN" -m "$EMAIL" --agree-tos --no-eff-email \
      --non-interactive ${extra[@]+"${extra[@]}"} \
    || die "فشل إصدار الشهادة. تحقق: DNS يشير لهذا الخادم؟ المنفذ 80 مفتوح؟ (journalctl / /var/log/letsencrypt/letsencrypt.log)"
  HTTPS_READY=1
fi
if [ "$HTTPS_READY" = 1 ]; then
  # تجديد تلقائي (certbot.timer يأتي مع الحزمة) + إعادة تحميل nginx بعد كل تجديد
  install -d -m 755 "$(P /etc/letsencrypt/renewal-hooks/deploy)"
  printf '#!/bin/sh\nsystemctl reload nginx\n' > "$(P /etc/letsencrypt/renewal-hooks/deploy/agent-web-reload-nginx.sh)"
  chmod 755 "$(P /etc/letsencrypt/renewal-hooks/deploy/agent-web-reload-nginx.sh)"

  log "nginx: الإعداد الكامل (HTTPS + بث بلا تخزين مؤقت)"
  render "$SRC/deploy/nginx/agent-web.https.conf.tpl" "$TMP/https.conf" \
      "DOMAIN=$DOMAIN" "PORT=$PORT" "MAX_BODY_MB=$MAX_BODY" "H2_LISTEN=$H2_LISTEN" "H2_DIRECTIVE=$H2_DIRECTIVE"
  apply_nginx agent-web.conf "$TMP/https.conf" || die "إعداد nginx الكامل فشل؛ أُعيدت بوابة HTTP المؤقتة. راجع الرسالة أعلاه"
  reload_nginx
fi

# ---------------------------------------------------------------- systemd
log "خدمة systemd والنسخ الاحتياطي اليومي"
install -d -m 755 "$(P $SYSTEMD_DIR)"
render "$SRC/deploy/systemd/agent-web.service.tpl" "$(P $SYSTEMD_DIR)/agent-web.service" \
    "SVC_USER=$SVC_USER" "APP_DIR=$APP_DIR" "ENV_FILE=$ENV_FILE" "PORT=$PORT"
render "$SRC/deploy/systemd/agent-web-backup.service.tpl" "$(P $SYSTEMD_DIR)/agent-web-backup.service" \
    "SVC_USER=$SVC_USER" "APP_DIR=$APP_DIR" "ENV_FILE=$ENV_FILE" "BACKUP_DIR=$BACKUP_DIR" \
    "BACKUP_KEEP=$BACKUP_KEEP" "STATE_DIR=$STATE_DIR"
install -m 644 "$SRC/deploy/systemd/agent-web-backup.timer" "$(P $SYSTEMD_DIR)/agent-web-backup.timer"
systemctl daemon-reload
systemctl enable agent-web.service agent-web-backup.timer >/dev/null 2>&1
systemctl restart agent-web.service
systemctl start agent-web-backup.timer

log "انتظار جاهزية التطبيق على 127.0.0.1:$PORT"
up=0
for _ in $(seq 1 30); do
  if python3 - "$PORT" <<'PY' 2>/dev/null
import sys, urllib.request
sys.exit(0 if urllib.request.urlopen("http://127.0.0.1:%s/healthz" % sys.argv[1], timeout=2).status == 200 else 1)
PY
  then up=1; break; fi
  sleep 1
done
if [ "$up" != 1 ]; then
  journalctl -u agent-web -n 40 --no-pager 2>/dev/null || true
  die "التطبيق لم يعمل خلال 30 ثانية (السبب غالباً في سطور preflight أعلاه)"
fi

# ---------------------------------------------------------------- جدار ناري (اختياري)
if [ "$SETUP_UFW" = 1 ] && [ -z "$PREFIX" ]; then
  log "الجدار الناري (ufw)"
  apt-get install -y -qq ufw
  ssh_ports="$(ss -tlnp 2>/dev/null | awk '/sshd/ { n = split($4, a, ":"); print a[n] }' | sort -u)"
  for p in ${ssh_ports:-22}; do ufw allow "$p/tcp" >/dev/null; done
  ufw allow 80/tcp >/dev/null; ufw allow 443/tcp >/dev/null
  ufw --force enable >/dev/null
fi

# ---------------------------------------------------------------- فحص دخان + ملخص
if [ "$HTTPS_READY" = 1 ] && [ -z "$PREFIX" ]; then
  log "اختبار دخان"
  flags=(); [ "$STAGING" = 1 ] && flags+=(--insecure)
  python3 "$SRC/deploy/smoke_test.py" "https://$DOMAIN" ${flags[@]+"${flags[@]}"} --app-port "$PORT" \
    || warn "بعض الفحوص فشلت — راجع الأعلى (فحص البث الحيّ يحتاج حساباً: انظر الأسفل)"
fi

cat <<EOF

════════════════════════════════════════════════════════════
 ✅ تم النشر:  https://$DOMAIN
════════════════════════════════════════════════════════════
EOF
if [ -n "$NEW_ACCESS" ]; then
  cat <<EOF
 رمز الدعوة (يُطلب عند إنشاء حساب — يُعرض مرة واحدة، احفظه):
     $NEW_ACCESS
 مفتاح التشفير DATA_KEY داخل $ENV_FILE — خذ نسخة منه خارج الخادم.

EOF
fi
cat <<EOF
 الحالة والسجلات :  systemctl status agent-web   |   journalctl -fu agent-web
 اختبار البث الحيّ:  SMOKE_PASSWORD=... python3 $APP_DIR/deploy/smoke_test.py https://$DOMAIN --user NAME
                    (أنشئ أولاً حساباً عادياً من الموقع برمز الدعوة)
 النسخ الاحتياطي  :  $BACKUP_DIR  (يومياً 03:30، آخر $BACKUP_KEEP) — انسخها خارج الخادم
 التحديث           :  أعد تشغيل هذا السكربت من المجلد الجديد (يحافظ على الإعدادات والقاعدة)
EOF
if [ "$HTTPS_READY" != 1 ]; then
  echo " ⚠ لا تزال على HTTP فقط — أصدر الشهادة ثم أعد تشغيل السكربت."
fi
