[Unit]
Description=Agent Web (FastAPI + SSE)
After=network-online.target
Wants=network-online.target
# فشل فحص ما قبل التشغيل (إعداد ناقص) لا يجب أن يدور في حلقة بلا نهاية
StartLimitIntervalSec=120
StartLimitBurst=5

[Service]
Type=simple
User=@SVC_USER@
Group=@SVC_USER@
WorkingDirectory=@APP_DIR@
EnvironmentFile=@ENV_FILE@
Environment=PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

# يرفض الإقلاع على إعداد خطر (بلا HTTPS/TRUST_PROXY، مفتاح ضعيف…) ويكتب السبب في journalctl
ExecStartPre=@APP_DIR@/venv/bin/python @APP_DIR@/deploy/preflight.py

# عملية واحدة فقط (--workers 1): حدود المعدل والبثوث في ذاكرة العملية
ExecStart=@APP_DIR@/venv/bin/uvicorn server:app \
    --host 127.0.0.1 --port @PORT@ --workers 1 \
    --proxy-headers --forwarded-allow-ips=127.0.0.1 \
    --no-server-header --timeout-keep-alive 75 --timeout-graceful-shutdown 20

Restart=always
RestartSec=3
TimeoutStopSec=30
UMask=0077
LimitNOFILE=4096

# ----- تحصين -----
# الكود ملك root ولا يستطيع المستخدم الخدمي تعديله؛ يكتب فقط في مجلد الحالة
StateDirectory=agent-web
StateDirectoryMode=0700
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
ProtectClock=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
RestrictNamespaces=yes
RestrictRealtime=yes
LockPersonality=yes
CapabilityBoundingSet=
AmbientCapabilities=

[Install]
WantedBy=multi-user.target
