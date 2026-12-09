"""انتخابِ «رهبر» — فقط یک نمونهٔ ربات اجازهٔ poll دارد.

چرا لازم است
────────────
اگر یک ربات روی چند سرور (یا هم‌زمان روی سرور و GitHub Actions) روشن شود،
تلگرام به دومی `409 Conflict` می‌دهد. تا امروز تنها گارد، همان ۴۰۹ بود؛
نتیجه‌اش یک برشِ بی‌کار بود که تا پایانِ عمرش زنده می‌ماند و «آنلاین» هم
گزارش می‌شد. همچنین دو نمونه می‌توانستند هم‌زمان از صف به کانال بفرستند و
ترتیب/تکرار به‌هم بریزد.

مکانیزم
───────
قفلِ کوچکی داخلِ `status.json` روی شاخهٔ `state` نگه داشته می‌شود
(`leader` با owner/expires_at/fencing). هر نمونه اول با HTTP نسخهٔ منتشرشده
را می‌خواند:
  • اگر leaseی معتبر از مالکی دیگر هست ⇒ این نمونه «follower» است و poll نمی‌کند.
  • وگرنه lease را می‌گیرد، منتشر می‌کند و poll می‌کند.
در حینِ کار هر `TTL/3` یک‌بار تمدید می‌کند. اگر مالکِ دیگری با fencing
بالاتر ظاهر شود، پروسه با کدِ ۱ خارج می‌شود تا supervisor دوباره بالا بیاوردش
(این‌بار به‌عنوان follower یا رهبرِ تازه).

خاموش‌کردن: `BOT_LEADER=0` (مثلاً برای تستِ محلی با دیتابیسِ جدا).
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import time

from scripts import status as rt

#: شناسهٔ یکتای این پروسه. hostname مهم است: در داشبورد نشان می‌دهد کدام
#: ماشین رهبر است.
OWNER = os.environ.get("BOT_LEADER_OWNER") or f"{socket.gethostname()}:{os.getpid()}"
#: عمرِ lease. ربات هر ۶۰ ثانیه heartbeat می‌دهد؛ ۱۸۰ ثانیه سه برابرِ آن است.
TTL = float(os.environ.get("BOT_LEADER_TTL_S", "180") or 180)
ENABLED = (os.environ.get("BOT_LEADER", "1") or "1").strip().lower() not in (
    "0", "false", "no", "off")

#: پرچمِ خاموشیِ تمیز. حلقهٔ تمدید باید در این حالت **بی‌صدا** برگردد.
#: بدونِ این، یک تمدیدِ دیررس هنگامِ shutdown پروسه را با کدِ ۱ می‌کشت و
#: گامِ «Run bot» قرمز می‌شد، در حالی که برش سالم تمام شده بود (دیده شد).
_stopping = threading.Event()


def acquire(wait_s: float = 900.0, retry_s: float = 20.0) -> bool:
    """تلاش برای رهبرشدن. True = این نمونه باید poll کند.

    `wait_s=0` یعنی فقط یک تلاش (حالتِ برشِ کوتاهِ CI: اگر سروری رهبر است،
    برش باید فوراً کنار برود، نه ۱۵ دقیقه منتظر بماند).
    """
    if not ENABLED:
        logging.info("leader: disabled (BOT_LEADER=0) — polling anyway")
        return True
    deadline = time.time() + max(0.0, wait_s)
    while True:
        try:
            ok, why = rt.claim_bot_leader(OWNER, TTL)
        except Exception as exc:  # شبکه/فایل: fail-open، تلگرام داورِ نهایی است
            logging.warning("leader: claim failed (%s) — polling (fail-open)", exc)
            return True
        if ok:
            logging.info("leader: acquired as %s", OWNER)
            return True
        if time.time() >= deadline:
            logging.warning("leader: another instance is polling (%s) — standby", why)
            return False
        logging.info("leader: standby (%s) — retry in %.0fs", why, retry_s)
        time.sleep(retry_s)


def start_renew_loop() -> threading.Thread | None:
    """lease را تمدید می‌کند؛ اگر از دست برود پروسه را می‌بندد."""
    if not ENABLED:
        return None
    interval = max(15.0, TTL / 3.0)

    def _loop() -> None:
        misses = 0
        while not _stopping.is_set():
            if _stopping.wait(interval):
                return
            try:
                if rt.renew_bot_leader(OWNER, TTL):
                    misses = 0
                    continue
                misses += 1
                # یک تمدیدِ ناموفق می‌تواند مسابقهٔ لحظه‌ای با publish باشد؛
                # قبل از تسلیم، سه بار دیگر هم تلاش کن.
                if misses < 3:
                    logging.warning("leader: renew rejected (%d/3) — retrying", misses)
                    continue
                if _stopping.is_set():
                    return
                logging.error("leader: lease lost to another instance — exiting")
                os._exit(1)
            except Exception:
                # خطای شبکه نباید ربات را بکشد؛ lease با TTL خودش منقضی می‌شود.
                logging.warning("leader: renew failed (network?) — will retry", exc_info=True)

    t = threading.Thread(target=_loop, name="leader-renew", daemon=True)
    t.start()
    return t


def stop() -> None:
    """حلقهٔ تمدید را بی‌صدا می‌بندد (قبل از shutdown صدا بزنید)."""
    _stopping.set()


def release() -> None:
    stop()
    if not ENABLED:
        return
    try:
        rt.release_bot_leader(OWNER)
        rt.publish()
    except Exception:
        pass
