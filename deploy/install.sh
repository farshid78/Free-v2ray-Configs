#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# نصبِ ۲۴/۷ روی یک سرور Ubuntu/Debian (systemd).
#
#   curl -fsSL https://raw.githubusercontent.com/farshid78/Free-v2ray-Configs/main/deploy/install.sh | sudo bash
#   # یا از داخل مخزن:
#   sudo ./deploy/install.sh
#
# کارهایی که می‌کند:
#   ۱. بسته‌های لازم (python3-venv, git, curl)
#   ۲. کاربرِ سیستمیِ jojo (بدونِ shell)
#   ۳. کپیِ مخزن در /opt/jojo (یا استفاده از همان مخزنِ فعلی)
#   ۴. venv + نصب requirements-bot.txt
#   ۵. /etc/jojo-bot.env با دسترسیِ ۶۰۰
#   ۶. git credential (برای publish وضعیت روی شاخهٔ state)
#   ۷. jojo-bot.service + jojo-wake.timer
#
# بعد از نصب:  sudo nano /etc/jojo-bot.env   →  BOT_TOKEN و OWNER_ID را بگذارید
#              sudo systemctl restart jojo-bot
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

APP_DIR="/opt/jojo"
ENV_FILE="/etc/jojo-bot.env"
SERVICE_USER="jojo"
REPO_URL="${REPO_URL:-https://github.com/farshid78/Free-v2ray-Configs.git}"

if [ "$(id -u)" -ne 0 ]; then
  echo "این اسکریپت باید با sudo اجرا شود." >&2
  exit 1
fi

say() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }

say "۱/۷ بسته‌های سیستم"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip git curl ca-certificates

say "۲/۷ کاربرِ سیستمیِ $SERVICE_USER"
if ! id "$SERVICE_USER" >/dev/null 2>&1; then
  useradd --system --create-home --shell /usr/sbin/nologin "$SERVICE_USER"
fi

say "۳/۷ کپیِ مخزن در $APP_DIR"
# اگر همین حالا داخلِ مخزن هستیم، همان را کپی می‌کنیم (سریع‌تر و بدونِ شبکه).
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ -d "$HERE/.git" ] && [ -f "$HERE/bot/main.py" ]; then
  mkdir -p "$APP_DIR"
  # بدونِ node_modules و کش‌ها
  tar -C "$HERE" --exclude='./node_modules' --exclude='./dashboard-src/node_modules' \
      --exclude='./.cache' --exclude='./data/runtime' -cf - . | tar -C "$APP_DIR" -xf -
else
  if [ -d "$APP_DIR/.git" ]; then
    git -C "$APP_DIR" fetch --depth=1 origin main && git -C "$APP_DIR" reset --hard origin/main
  else
    git clone --depth=1 "$REPO_URL" "$APP_DIR"
  fi
fi

say "۴/۷ محیطِ پایتون و وابستگی‌ها"
python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install --quiet --upgrade pip
"$APP_DIR/.venv/bin/pip" install --quiet -r "$APP_DIR/requirements-bot.txt"

say "۵/۷ فایلِ تنظیمات: $ENV_FILE"
if [ ! -f "$ENV_FILE" ]; then
  install -m 600 /dev/null "$ENV_FILE"
  cat > "$ENV_FILE" <<'EOF'
# ── تنظیماتِ ربات (فقط root می‌تواند بخواند) ────────────────────────────────
BOT_TOKEN=
OWNER_ID=
CHANNEL_USERNAME=jojo_config
CHANNEL_PUBLISH=live

# توکنِ گیت‌هاب: Actions: write + Contents: write (برای dispatch و publish وضعیت)
GITHUB_TOKEN=
GH_OWNER=farshid78
GH_REPO=Free-v2ray-Configs

BOT_RUN_MINUTES=0
BOT_DB=/opt/jojo/data/bot.db
BOT_LEADER=1
MINI_APP_URL=https://farshid78.github.io/Free-v2ray-Configs/miniapp.html
EOF
  chmod 600 "$ENV_FILE"
  echo "   ساخته شد — BOT_TOKEN و OWNER_ID و GITHUB_TOKEN را پر کنید."
else
  echo "   از قبل بود — دست نزدم."
fi

say "۶/۷ دسترسیِ git روی کاربرِ $SERVICE_USER"
mkdir -p "$APP_DIR/data"
chown -R "$SERVICE_USER:$SERVICE_USER" "$APP_DIR"
sudo -u "$SERVICE_USER" git config --global user.name "jojo-bot" || true
sudo -u "$SERVICE_USER" git config --global user.email "bot@jojo.local" || true
sudo -u "$SERVICE_USER" git config --global credential.helper store || true
# توکن از env خوانده می‌شود تا در تاریخچهٔ shell نماند.
if grep -q '^GITHUB_TOKEN=.\+' "$ENV_FILE" 2>/dev/null; then
  TOKEN="$(grep '^GITHUB_TOKEN=' "$ENV_FILE" | cut -d= -f2-)"
  printf 'https://x-access-token:%s@github.com\n' "$TOKEN" \
    > "$APP_DIR/.git-credentials"
  chown "$SERVICE_USER:$SERVICE_USER" "$APP_DIR/.git-credentials"
  chmod 600 "$APP_DIR/.git-credentials"
  sudo -u "$SERVICE_USER" git config --global credential.helper \
    "store --file=$APP_DIR/.git-credentials" || true
  echo "   credential ذخیره شد (فقط برای کاربرِ jojo)."
else
  echo "   GITHUB_TOKEN خالی است — publish وضعیت کار نمی‌کند تا پرش کنید."
fi

say "۷/۷ نصبِ systemd"
install -m 644 "$APP_DIR/deploy/systemd/jojo-bot.service" /etc/systemd/system/jojo-bot.service
install -m 644 "$APP_DIR/deploy/systemd/jojo-wake.service" /etc/systemd/system/jojo-wake.service
install -m 644 "$APP_DIR/deploy/systemd/jojo-wake.timer" /etc/systemd/system/jojo-wake.timer
chmod +x "$APP_DIR/deploy/wake.sh"
systemctl daemon-reload
systemctl enable --now jojo-wake.timer >/dev/null 2>&1 || true
systemctl enable jojo-bot.service >/dev/null 2>&1 || true

say "تمام"
cat <<EOF
مرحله‌های بعدی:
  1) sudo nano $ENV_FILE          # BOT_TOKEN, OWNER_ID, GITHUB_TOKEN
  2) sudo systemctl restart jojo-bot
  3) systemctl status jojo-bot --no-pager
  4) journalctl -u jojo-bot -f
  5) systemctl list-timers jojo-wake.timer

اگر ربات روی چند سرور نصب شود، هر کدام خودشان «رهبر» را انتخاب می‌کنند و
فقط یکی poll می‌کند؛ بقیه standby می‌مانند. هیچ تنظیمِ اضافه‌ای لازم نیست.
EOF
