#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# بیدارکنندهٔ بیرونی — بدونِ هیچ cron گیت‌هابی.
#
# چرا لازم است: زمان‌بندیِ cron در GitHub Actions روی این مخزن سنجیده شد و
# به‌جای هر ۱۰ دقیقه، هر ۹ تا ۱۲ ساعت اجرا می‌شود. پس «همیشه آنلاین» نمی‌تواند
# به cron تکیه کند. این اسکریپت هر ۵ دقیقه (با systemd timer) وضعیتِ منتشرشده
# را می‌خواند و اگر ربات کهنه بود، یک برشِ تازه dispatch می‌کند.
#
# استفاده:
#   GITHUB_TOKEN=ghp_... ./deploy/wake.sh
#   GITHUB_TOKEN=ghp_... ./deploy/wake.sh --force
#
# env:
#   GITHUB_TOKEN  توکن با Actions: write و Contents: write (لازم)
#   GH_OWNER      پیش‌فرض farshid78
#   GH_REPO       پیش‌فرض Free-v2ray-Configs
#   STALE_S       آستانهٔ کهنگی (پیش‌فرض ۲۴۰ ثانیه)
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

OWNER="${GH_OWNER:-farshid78}"
REPO_NAME="${GH_REPO:-Free-v2ray-Configs}"
STALE_S="${STALE_S:-240}"
FORCE=0
[ "${1:-}" = "--force" ] && FORCE=1

if [ -z "${GITHUB_TOKEN:-}" ]; then
  echo "[wake] GITHUB_TOKEN نیست — کاری انجام نشد" >&2
  exit 2
fi

REPO="$OWNER/$REPO_NAME"

# ── ۱) وضعیتِ منتشرشده را بخوان (بدونِ git؛ یک GET سبک) ─────────────────────
AGE=""
BODY="$(curl -fsS --max-time 12 "https://raw.githubusercontent.com/$REPO/state/status.json?t=$(date +%s)" || true)"
if [ -n "$BODY" ]; then
  AGE="$(printf '%s' "$BODY" | python3 -c '
import json,sys,time,datetime
try:
    d=json.load(sys.stdin)
except Exception:
    print(""); raise SystemExit
hb=(d.get("bot") or {}).get("last_heartbeat")
if not hb:
    print(""); raise SystemExit
try:
    t=datetime.datetime.strptime(hb,"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc).timestamp()
    print(int(time.time()-t))
except Exception:
    print("")
' 2>/dev/null || true)"
fi

if [ "$FORCE" != "1" ] && [ -n "$AGE" ] && [ "$AGE" -lt "$STALE_S" ] 2>/dev/null; then
  echo "[wake] ربات ${AGE}s پیش heartbeat داده — بیدارکردن لازم نیست"
  exit 0
fi

echo "[wake] ربات کهنه است (age=${AGE:-unknown}s) — dispatch می‌شود"

# ── ۲) یک برشِ تازه بفرست ───────────────────────────────────────────────────
CODE="$(curl -sS -o /tmp/wake.out -w '%{http_code}' --max-time 20 \
  -X POST "https://api.github.com/repos/$REPO/dispatches" \
  -H "Authorization: Bearer $GITHUB_TOKEN" \
  -H "Accept: application/vnd.github+json" \
  -H "X-GitHub-Api-Version: 2022-11-28" \
  -H "Content-Type: application/json" \
  -d '{"event_type":"live-now","client_payload":{"reason":"wake-timer"}}' || echo 000)"

if [ "$CODE" = "204" ]; then
  echo "[wake] ✅ برشِ تازه در صف قرار گرفت"
  exit 0
fi
echo "[wake] ✗ dispatch رد شد (HTTP $CODE): $(cat /tmp/wake.out 2>/dev/null | head -c 300)" >&2
exit 1
