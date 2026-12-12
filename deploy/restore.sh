#!/usr/bin/env bash
# =====================================================================
# restore.sh — استعادة قاعدة البيانات من نسخة احتياطية.
#
#   sudo ./deploy/restore.sh /var/backups/agent-web/agent-20261212-033000.db.gz
#
# يفحص النسخة أولاً، يوقف الخدمة، يحتفظ بنسخة من القاعدة الحالية بجانبها
# (agent.db.before-restore.<وقت>)، يستبدلها، ثم يشغّل الخدمة. YES=1 لتخطي السؤال.
# =====================================================================
set -Eeuo pipefail

FILE="${1:-}"
[ -f "$FILE" ] || { echo "الاستخدام: sudo $0 /var/backups/agent-web/agent-YYYYMMDD-HHMMSS.db.gz" >&2; exit 2; }

APP_DIR="${APP_DIR:-/opt/agent-web}"
STATE_DIR="${STATE_DIR:-/var/lib/agent-web}"
SVC_USER="${SVC_USER:-agentweb}"
PY="${PYTHON:-$APP_DIR/venv/bin/python}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DB="$STATE_DIR/agent.db"

echo "▶ فحص النسخة"
"$PY" "$HERE/backup.py" --verify "$FILE" || { echo "✗ النسخة تالفة — لم يُغيَّر شيء" >&2; exit 1; }

if [ "${YES:-0}" != 1 ]; then
  read -r -p "سيُستبدل $DB بهذه النسخة (تُحفظ الحالية بجانبها). متابعة؟ [y/N] " a
  [ "$a" = y ] || [ "$a" = Y ] || { echo "أُلغي"; exit 1; }
fi

echo "▶ إيقاف الخدمة"
systemctl stop agent-web

stamp="$(date +%s)"
for ext in "" -wal -shm; do
  [ -f "$DB$ext" ] && cp -p "$DB$ext" "$DB.before-restore.$stamp$ext"
done

tmp="$DB.restore.$$"
( umask 077; gunzip -c "$FILE" > "$tmp" )
rm -f "$DB-wal" "$DB-shm"                     # بقايا WAL للقاعدة القديمة تُفسد الجديدة
mv "$tmp" "$DB"
chmod 600 "$DB"
[ -n "${SKIP_CHOWN:-}" ] || chown "$SVC_USER:$SVC_USER" "$DB"

echo "▶ تشغيل الخدمة"
systemctl start agent-web
echo "✅ تمت الاستعادة. القاعدة السابقة: $DB.before-restore.$stamp"
echo "   تذكير: المحادثات والحسابات ترجع كما كانت وقت النسخة؛ ما بعدها يُفقد."
