# اجرای ۲۴/۷ روی سرور

این پوشه هر چیزی را دارد که برای بیرون‌آوردنِ ربات از GitHub Actions لازم است.
GitHub Actions برای «چند برشِ کوتاه» خوب است، برای «همیشه روشن» نه: cron آن
روی این مخزن هر ۹ تا ۱۲ ساعت اجرا می‌شود و هر job حداکثر ۶ ساعت زنده می‌ماند.

## ۱) سریع‌ترین راه: یک سرور Ubuntu

```bash
curl -fsSL https://raw.githubusercontent.com/farshid78/Free-v2ray-Configs/main/deploy/install.sh | sudo bash
sudo nano /etc/jojo-bot.env      # BOT_TOKEN, OWNER_ID, GITHUB_TOKEN
sudo systemctl restart jojo-bot
journalctl -u jojo-bot -f
```

اسکریپت این کارها را می‌کند: نصبِ python/git، ساختِ کاربرِ `jojo`، کپیِ مخزن در
`/opt/jojo`، ساختِ venv، نصبِ وابستگی‌ها، ساختِ `/etc/jojo-bot.env` با دسترسی
`600`، ذخیرهٔ credential گیت، و نصبِ دو واحدِ systemd.

| واحد | کار |
|---|---|
| `jojo-bot.service` | خودِ ربات؛ `Restart=always` |
| `jojo-wake.timer` | هر ۵ دقیقه: اگر heartbeat کهنه بود، یک برشِ Actions بفرست |

## ۲) راه Docker

```bash
cp .env.example .env    # پر کنید
docker compose -f deploy/docker/docker-compose.yml up -d --build
docker compose -f deploy/docker/docker-compose.yml logs -f
```

## ۳) متغیرهای مهم

| متغیر | معنی |
|---|---|
| `BOT_TOKEN` | توکنِ BotFather |
| `OWNER_ID` | آیدیِ عددیِ مالک؛ پنل ادمین و دستورهای مدیریتی |
| `GITHUB_TOKEN` | توکن با `Actions: write` و `Contents: write` |
| `BOT_RUN_MINUTES` | `0` = بی‌نهایت (سرور). روی Actions مقدار دارد. |
| `BOT_LEADER` | `1` (پیش‌فرض): انتخابِ تنها نمونهٔ poll‌کننده. `0` = خاموش |
| `CHANNEL_PUBLISH` | `live` = ارسالِ واقعی به کانال؛ هر چیزِ دیگر = dry-run |

## ۴) چند سرور، بدونِ تداخل

همه‌جا یک فایلِ تنظیمات و یک توکن کافی است. ربات‌ها خودشان هماهنگ می‌شوند:

- **ربات:** `bot/leader.py` یک lease در شاخهٔ `state` می‌گیرد. تنها دارندهٔ lease
  `getUpdates` می‌زند؛ بقیه `standby` می‌مانند و اگر رهبر افتاد، تا ۱۵ دقیقه
  جایش را می‌گیرند. تلگرام هم داورِ نهایی است (۴۰۹).
- **استخراج:** `scripts/status.py begin-distributed` پیش از شروع، قفلِ منتشرشده
  را می‌خواند. پس دو ماشین هم‌زمان aggregate را اجرا نمی‌کنند و دو force-pushِ
  رقیب روی `main` ساخته نمی‌شود.
- **ارسال به کانال:** صف و ledger مشترک است؛ یک کانفیگ دو بار نمی‌رود.

## ۵) بیدارکننده با یک کلیک

لینک: `https://farshid78.github.io/Free-v2ray-Configs/wake.html`

- بار اول: توکن را در صفحه وارد و ذخیره کنید (فقط در همان مرورگر می‌ماند).
- بارهای بعد: همان لینک، یک کلیک.
- لینکِ خودکار: `wake.html?auto=live` — به‌محضِ باز شدن dispatch می‌کند.

همین کار از سرور هم انجام می‌شود: `deploy/wake.sh` با timer هر ۵ دقیقه.

## ۶) عیب‌یابی

```bash
systemctl status jojo-bot --no-pager
journalctl -u jojo-bot -n 100 --no-pager
systemctl list-timers jojo-wake.timer
/opt/jojo/.venv/bin/python scripts/status.py show
python scripts/status.py leader-claim          # چه کسی رهبر است
```

| نشانه | علتِ محتمل | کار |
|---|---|---|
| `409 Conflict` در لاگ | نمونهٔ دیگر همان توکن | طبیعی است؛ برشِ دوم کنار می‌رود |
| `standby` در لاگ | رهبری دستِ ماشینِ دیگر است | همان را روشن بگذارید |
| داشبورد «آفلاین» ولی سرویس سبز | credential گیت نیست | `GITHUB_TOKEN` را بگذارید |
| `telegram API unreachable` | فیلترِ شبکه | `HTTPS_PROXY` را تنظیم کنید |
