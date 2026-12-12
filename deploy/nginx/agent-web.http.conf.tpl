# مرحلة الإقلاع الأولى (قبل وجود الشهادة): بوابة HTTP فقط لإثبات ملكية الدومين لـ Let's Encrypt.
# يُستبدل لاحقاً بـ agent-web.https.conf.tpl تلقائياً بعد إصدار الشهادة.
# الدومين: @DOMAIN@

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
        return 503 "setup in progress\n";
    }
}
