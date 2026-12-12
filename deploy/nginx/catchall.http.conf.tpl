# يرفض أي طلب لا يطابق دومينك (مسح عناوين IP، Host مزوّر). اختياري: CATCHALL=0 عند مشاركة الخادم مع مواقع أخرى.
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name _;
    return 444;
}
