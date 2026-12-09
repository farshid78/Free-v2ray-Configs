# ─────────────────────────────────────────────────────────────────────────────
# ایمیجِ ربات برای اجرای ۲۴/۷ روی سرور.
#
# چرا `git` هم نصب می‌شود: `scripts.status.publish()` وضعیت را روی شاخهٔ
# `state` با git plumbing می‌نویسد. بدونِ git، ربات کار می‌کند ولی داشبورد
# «آفلاین» می‌ماند.
#
# ساخت (از ریشهٔ مخزن):
#   docker build -f deploy/docker/Dockerfile -t jojo-bot .
# اجرا:
#   docker run -d --name jojo-bot --restart unless-stopped \
#     --env-file .env -v "$PWD/data:/app/data" jojo-bot
# ─────────────────────────────────────────────────────────────────────────────
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    BOT_RUN_MINUTES=0 \
    TZ=UTC

RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates tzdata \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# وابستگی‌ها اول: کشِ لایه با تغییرِ کد باطل نمی‌شود.
COPY requirements-bot.txt ./
RUN pip install --no-cache-dir -r requirements-bot.txt

COPY . .

# پوشهٔ داده (دیتابیس/صف/وضعیت) باید ماندگار باشد؛ volume در compose.
RUN mkdir -p /app/data

# کاربرِ غیرِ root: ربات به root نیازی ندارد.
RUN useradd --create-home --uid 10001 bot \
 && chown -R bot:bot /app
USER bot

# healthcheck: پروسهٔ زنده کافی نیست؛ فایلِ وضعیت باید تازه باشد.
HEALTHCHECK --interval=60s --timeout=10s --start-period=90s --retries=3 \
  CMD python -c "import json,time,pathlib,sys; p=pathlib.Path('data/runtime/status.json'); \
d=json.loads(p.read_text()) if p.exists() else {}; \
hb=(d.get('bot') or {}).get('last_heartbeat'); \
age=1e9 if not hb else time.time()-time.mktime(time.strptime(hb,'%Y-%m-%dT%H:%M:%SZ'))+time.timezone; \
sys.exit(0 if age < 300 else 1)"

CMD ["python", "-m", "bot.main"]
