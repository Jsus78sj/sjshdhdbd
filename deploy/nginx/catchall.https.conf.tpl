# يرفض مصافحة TLS لأي اسم غير دومينك (لا تُكشف شهادتك لمن يمسح الـ IP). يتطلب nginx ≥ 1.19.4.
server {
    listen 443 ssl default_server;
    listen [::]:443 ssl default_server;
    server_name _;
    ssl_reject_handshake on;
}
