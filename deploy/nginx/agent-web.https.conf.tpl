# Nginx → uvicorn (127.0.0.1:@PORT@) لموقع @DOMAIN@
# يُنسخ إلى /etc/nginx/conf.d/agent-web.conf (هذا الملف يُدرج داخل سياق http).
#
# النقاط الحرجة (لا تحذفها):
#   • مسارات البث (/api/chat و/api/watch) : proxy_buffering off  وإلا يتأخر ظهور الأحداث
#   • proxy_read_timeout طويل للبث (البناء قد يستغرق دقائق؛ التطبيق يرسل نبضة كل 15 ثانية)
#   • X-Real-IP = $remote_addr (يلزمه TRUST_PROXY=1 في التطبيق) وإلا يرى الجميع IP واحداً
#   • لا نكرّر ترويسات الأمان (CSP/HSTS…) هنا — يضيفها التطبيق

# ---------- حدود الطبقة الأولى (التطبيق عنده حدوده الخاصة خلفها) ----------
limit_req_zone  $binary_remote_addr zone=agent_api:10m  rate=10r/s;
limit_req_zone  $binary_remote_addr zone=agent_auth:10m rate=1r/s;
limit_conn_zone $binary_remote_addr zone=agent_conn:10m;
limit_req_status  429;
limit_conn_status 429;

upstream agent_web {
    server 127.0.0.1:@PORT@;
    keepalive 16;
}

# ---------- HTTP: تحويل إلى HTTPS + مسار إثبات الدومين ----------
server {
    listen 80;
    listen [::]:80;
    server_name @DOMAIN@;
    server_tokens off;

    location ^~ /.well-known/acme-challenge/ {
        root /var/www/certbot;
        default_type text/plain;
    }
    location / {
        return 301 https://@DOMAIN@$request_uri;
    }
}

# ---------- HTTPS ----------
server {
    listen 443 ssl@H2_LISTEN@;
    listen [::]:443 ssl@H2_LISTEN@;
    @H2_DIRECTIVE@
    server_name @DOMAIN@;
    server_tokens off;

    ssl_certificate     /etc/letsencrypt/live/@DOMAIN@/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/@DOMAIN@/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_ciphers ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384:ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-CHACHA20-POLY1305;
    ssl_prefer_server_ciphers off;
    ssl_session_cache shared:agent_ssl:10m;
    ssl_session_timeout 1d;
    ssl_session_tickets off;
    # (لا OCSP stapling: Let's Encrypt أوقفت خدمة OCSP ولا تضع عنوانها في الشهادات)

    # ----- مهل وأحجام عامة -----
    client_max_body_size  1m;            # طلبات JSON فقط؛ الرفع له موقعه أدناه
    client_header_timeout 15s;
    client_body_timeout   30s;
    keepalive_timeout     75s;
    send_timeout          120s;          # المهلة بين كتابتين للعميل (البث يرسل نبضة كل 15 ث)
    limit_conn agent_conn 50;            # اتصالات متزامنة لكل IP (شبكات NAT تشارك IP)

    # ----- تمرير إلى التطبيق -----
    proxy_http_version 1.1;
    proxy_set_header Connection        "";
    proxy_set_header Host              $host;
    proxy_set_header X-Real-IP         $remote_addr;
    proxy_set_header X-Forwarded-For   $remote_addr;      # لا نثق بسلسلة يرسلها العميل
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-Host  $host;
    proxy_redirect off;
    proxy_connect_timeout 5s;
    proxy_send_timeout    120s;
    proxy_read_timeout    120s;

    # أثناء إعادة تشغيل التطبيق: رد JSON مفهوم تعيد الواجهة المحاولة عنده تلقائياً
    error_page 502 503 504 = @app_down;
    location @app_down {
        default_type application/json;
        charset utf-8;
        add_header Retry-After 5 always;
        add_header Cache-Control no-store always;
        return 503 '{"detail":"الخدمة تُعاد تشغيلها — حاول بعد لحظات"}';
    }

    # ----- البث (SSE): بلا تخزين مؤقت وبمهلة طويلة -----
    location ~ ^/api/(chat|watch/|diag/sse) {
        proxy_pass http://agent_web;
        proxy_buffering off;
        proxy_cache off;
        gzip off;
        proxy_read_timeout 3700s;        # أطول قليلاً من أقصى مدة متابعة في core.py (1800 ث) × هامش
        limit_req zone=agent_api burst=20 nodelay;
    }

    # ----- الرفع: يُمرَّر دفقاً بلا تخزين مؤقت على القرص -----
    location = /api/upload {
        client_max_body_size @MAX_BODY_MB@m;      # أكبر بميغابايت من MAX_UPLOAD_MB
        client_body_timeout  120s;
        proxy_request_buffering off;
        proxy_pass http://agent_web;
        proxy_read_timeout 300s;
        limit_req zone=agent_api burst=5 nodelay;
    }

    # ----- الدخول/التسجيل: حد صارم (التطبيق يطبّق قفلاً إضافياً بعد المحاولات الخاطئة) -----
    location ~ ^/api/(login|register)$ {
        proxy_pass http://agent_web;
        limit_req zone=agent_auth burst=5 nodelay;
    }

    # ----- تحميل الملفات الجاهزة (APK…) دفقاً -----
    location ^~ /api/download/ {
        proxy_pass http://agent_web;
        proxy_buffering off;
        proxy_read_timeout 300s;
        limit_req zone=agent_api burst=10 nodelay;
    }

    location = /healthz {
        access_log off;
        proxy_pass http://agent_web;
    }

    location / {
        proxy_pass http://agent_web;
        limit_req zone=agent_api burst=40 nodelay;
    }
}
