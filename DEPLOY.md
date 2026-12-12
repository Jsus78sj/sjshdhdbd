# نشر الوكيل على VPS (المرحلة 5)

```
المتصفح ⇄ Nginx :443 (HTTPS، حدود، بلا تخزين مؤقت للبث) ⇄ uvicorn 127.0.0.1:8000 ⇄ الخدمة الأصلية
```

## المتطلبات
- VPS بنظام Ubuntu 22.04/24.04 أو Debian 12+ (1 vCPU وذاكرة 1GB تكفي)، وصلاحية root.
- دومين يشير (سجل A/AAAA) إلى الخادم، والمنفذان **80 و443** مفتوحان.
- لشراكة الخادم مع مواقع أخرى: انظر `CATCHALL` و`REMOVE_DEFAULT_SITE` أدناه.

## النشر بأمر واحد
```bash
unzip agent-web-phase5.zip && cd agent-web
sudo DOMAIN=agent.mysite.org EMAIL=you@mysite.org ./deploy/install.sh
```
جرّب أولاً بـ `STAGING=1` (شهادة تجريبية لا تستهلك حدود Let's Encrypt)، ثم أعد التشغيل بدونها.

ما يفعله السكربت بالترتيب:
1. يثبّت `nginx` و`certbot` و`python3-venv`.
2. ينشئ مستخدماً بلا صلاحيات (`agentweb`)؛ **الكود ملك root للقراءة فقط**، والكتابة فقط في `/var/lib/agent-web`.
3. ينسخ الكود إلى `/opt/agent-web` ويبني `venv`.
4. ينشئ `/etc/agent-web/agent-web.env` (600) بـ `ACCESS_CODE` و`DATA_KEY` عشوائيين — **يُعرض رمز الدعوة مرة واحدة في نهاية التثبيت، احفظه**.
5. nginx: بوابة HTTP ← شهادة Let's Encrypt (webroot) ← الإعداد الكامل. يتحقق بـ `nginx -t` ويتراجع تلقائياً عند الفشل.
6. وحدة systemd (`agent-web`) + مؤقّت نسخ احتياطي يومي (03:30، يُبقي آخر 14).
7. ينتظر `/healthz` ثم يشغّل اختبار الدخان.

متغيرات اختيارية: `ACCESS_CODE` · `STAGING=1` · `SKIP_CERT=1` · `CATCHALL=0` · `REMOVE_DEFAULT_SITE=0` · `SETUP_UFW=1` (يسمح بمنفذ SSH المكتشف و80 و443 — تأكد من منفذ SSH أولاً) · `APP_DIR` · `PORT` · `SVC_USER` · `BACKUP_KEEP`.

## بعد النشر
1. افتح `https://الدومين` وأنشئ حسابك الأول برمز الدعوة (الحسابات العادية؛ لا تستخدم حساباً حقيقياً للاختبار الآلي).
2. **اختبار البث الحيّ** (أهم فحص):
   ```bash
   SMOKE_PASSWORD='...' python3 /opt/agent-web/deploy/smoke_test.py https://agent.mysite.org --user NAME
   ```
   يتحقق من: التحويل لـ HTTPS، الشهادة (≥14 يوماً)، ترويسات الأمان مرة واحدة، حماية CSRF، إغلاق المنفذ 8000 من الخارج، كوكي الجلسة، و**وصول البث نبضة نبضة** عبر `/api/diag/sse`. إن وصلت النبضات دفعة واحدة فالتخزين المؤقت ما زال مفعلاً في مكان ما.
3. جرّب مهمة حقيقية قصيرة، ثم أعد تشغيل الخدمة أثناء بث (`sudo systemctl restart agent-web`) وتأكد أن الواجهة تعيد الاتصال وتكمل.

## ما هو مضبوط لك
| الجانب | الإعداد |
|---|---|
| البث | `proxy_buffering off` + مهلة قراءة 3700ث + لا ضغط ولا كاش على `/api/chat` و`/api/watch`؛ التطبيق يرسل نبضة كل 15ث |
| انقطاع البث | الواجهة تتابع بـ `/api/watch` بتأخير 3,5,8,12,20,30,30,30ث (يتصفّر مع كل بيانات)، وتستأنف فوراً عند عودة الشبكة، و«إيقاف» يلغيها. أثناء إعادة التشغيل يردّ Nginx بـ 503 JSON مع `Retry-After` |
| الرفع | دفق مباشر بلا تخزين على القرص، حدّ `MAX_UPLOAD_MB+1`MB، مهلة 120ث |
| الحدود | طبقة Nginx (10 طلب/ث، دخول 1/ث، 50 اتصالاً لكل IP) خلفها حدود التطبيق |
| الشبكة | uvicorn على `127.0.0.1` فقط؛ `X-Real-IP=$remote_addr`؛ لا نثق بـ `X-Forwarded-For` من العميل |
| TLS | 1.2/1.3 فقط، شهادة تتجدد تلقائياً مع إعادة تحميل nginx، وHSTS من التطبيق |
| العملية | `--workers 1`، `Restart=always`، إيقاف لطيف 20ث، وتحصين systemd (NoNewPrivileges، ProtectSystem=strict، PrivateTmp…) |
| الإقلاع | `preflight.py` يرفض الإقلاع على إعداد خطر (بلا https أو TRUST_PROXY، `DATA_KEY` قصير، رمز دعوة افتراضي…) ويكتب السبب في `journalctl -u agent-web` |

## التحديث
أعد تشغيل `install.sh` من المجلد الجديد: يحدّث الكود والتبعيات ويعيد التشغيل، ويحافظ على ملف البيئة والقاعدة، ولا يمرّ ببوابة HTTP المؤقتة (لا انقطاع للموقع). المحادثات الجارية تستمر عند الخدمة والواجهة تتابعها بعد الإعادة.

## النسخ الاحتياطي والاستعادة
- النسخ في `/var/backups/agent-web/agent-YYYYMMDD-HHMMSS.db.gz` (صلاحيات 600). نسخة متسقة حتى أثناء العمل (واجهة backup في SQLite) وتُفحص قبل الحفظ.
- **انسخها خارج الخادم** (مثلاً `rsync`/`rclone` يومياً)؛ نسخ على نفس القرص لا تحميك من فقدان الخادم.
- **احفظ `DATA_KEY` منفصلاً** (من `/etc/agent-web/agent-web.env`): بدونه لا يُفكّ تشفير اعتماد حساب الخدمة داخل النسخ، ولا تغيّره بعد أول استخدام.
- نسخة فورية: `sudo -u agentweb /opt/agent-web/venv/bin/python /opt/agent-web/deploy/backup.py --db /var/lib/agent-web/agent.db --dest /var/backups/agent-web`
- فحص نسخة: `python3 deploy/backup.py --verify FILE.db.gz`
- استعادة: `sudo /opt/agent-web/deploy/restore.sh /var/backups/agent-web/agent-….db.gz` (تفحص، توقف الخدمة، تحفظ القاعدة الحالية بجانبها، تستبدل، تشغّل). **جرّب الاستعادة مرة على نسخة تجريبية قبل أن تحتاجها.**

## تشغيل ومراقبة
```bash
systemctl status agent-web          # الحالة
journalctl -fu agent-web            # السجل الحي (يشمل preflight)
systemctl list-timers 'agent-web*' certbot.timer
sudo certbot renew --dry-run        # تأكد من التجديد التلقائي
sudo nano /etc/agent-web/agent-web.env && sudo systemctl restart agent-web   # تعديل الإعدادات
```
لتغيير رمز الدعوة أو إغلاق التسجيل (`ALLOW_SIGNUP=0`) عدّل ملف البيئة وأعد التشغيل؛ الحسابات الحالية لا تتأثر.

## استكشاف الأخطاء
| العَرَض | السبب/الحل |
|---|---|
| 502/503 فور التثبيت | `journalctl -u agent-web -n 50`: غالباً `preflight ✗` يذكر المتغير الناقص |
| الأحداث تصل دفعة واحدة/متأخرة | شغّل `smoke_test.py` بحساب. إن فشل: تأكد من `proxy_buffering off` في مسار البث، وأن لا CDN/وكيلاً أمام Nginx يخزّن (Cloudflare: عطّل التخزين لـ `/api/*`) |
| الجميع يشتركون في حدّ واحد/429 للكل | `TRUST_PROXY=1` ناقص أو Nginx لا يرسل `X-Real-IP`. خلف Cloudflare استخدم وحدة `real_ip` لاستعادة IP الزائر |
| 413 عند الرفع | `MAX_UPLOAD_MB` في ملف البيئة؛ أعد تشغيل `install.sh` ليتحدّث حدّ nginx تلقائياً |
| فشل الشهادة | DNS لا يشير للخادم أو المنفذ 80 مغلق؛ السجل: `/var/log/letsencrypt/letsencrypt.log` |
| `nginx -t` يفشل على default_server | موقع آخر يعرّفه: أعد بـ `CATCHALL=0` |
| الحساب التلقائي يصل لـ `ip_limit` عند الخدمة الأصلية | كل الزوار يخرجون بـ IP الخادم؛ استخدم حساب خدمة لكل مستخدم (`PER_USER_ACCOUNTS`) كما في المرحلة 4 |

## حدود معروفة
- **عملية واحدة**: الحدود في الذاكرة؛ للتوسع انقل `RateLimiter` إلى Redis.
- **الاتصال من الخادم إلى الخدمة الأصلية `http://107.172.78.104` غير مشفّر** (خارج سيطرتنا): يمرّ الـ JWT بنص صريح بين VPS والخدمة. HTTPS يحمي ما بين المتصفح وموقعك فقط.
- مؤقّت Let's Encrypt/certbot يعتمد على حزمة النظام (`certbot.timer`)؛ تأكد منه مرة بـ `certbot renew --dry-run`.

## ما اختُبر وما لم يُختبر
اختُبر آلياً (`python dev/test_deploy.py`، 78 فحصاً): توليد القوالب وبنيتها، `preflight`، النسخ الاحتياطي أثناء كتابة متزامنة والتدوير، الاستعادة، `smoke_test` ضد خادم يبثّ حيّاً وآخر يخزّن، تحليل وحدات systemd بـ `systemd-analyze verify`، و`install.sh` كاملاً في بيئة وهمية (تثبيت أول، تحديث، مدخلات خاطئة). ومنطق إعادة الاتصال في الواجهة اختُبر في Chromium.
**لم يُشغَّل على خادم حقيقي**: nginx وcertbot وsystemd الفعلية وuvicorn الفعلي (لم تتوفر في بيئة التطوير). لذلك شغّل `STAGING=1` أولاً ثم `smoke_test.py` بحساب.

## نشر يدوي (توزيعة غير Debian)
اتبع ما في `install.sh` بالترتيب: مستخدم خدمي ← الكود في `/opt/agent-web` + venv ← `agent-web.env.example` إلى `/etc/agent-web/agent-web.env` (600) ← `deploy/render.py` لملء قوالب `deploy/nginx/*.tpl` و`deploy/systemd/*.tpl` (`@NAME@` ← قيمة) ← شهادة ← `systemctl enable --now agent-web agent-web-backup.timer`.
