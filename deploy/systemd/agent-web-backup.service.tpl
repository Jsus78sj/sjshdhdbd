[Unit]
Description=Agent Web — نسخة احتياطية لقاعدة SQLite

[Service]
Type=oneshot
User=@SVC_USER@
Group=@SVC_USER@
WorkingDirectory=@APP_DIR@
EnvironmentFile=@ENV_FILE@
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStart=@APP_DIR@/venv/bin/python @APP_DIR@/deploy/backup.py --dest @BACKUP_DIR@ --keep @BACKUP_KEEP@
UMask=0077
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
# القاعدة بوضع WAL: القراءة تحتاج الكتابة في ملف -shm، لذا مجلد الحالة قابل للكتابة هنا أيضاً
ReadWritePaths=@BACKUP_DIR@ @STATE_DIR@
RestrictAddressFamilies=AF_UNIX
CapabilityBoundingSet=
