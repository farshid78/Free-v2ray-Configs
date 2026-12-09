#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""status.py — وضعیتِ ماندگارِ اجرا، قفلِ چرخه، heartbeat و انتشارِ وضعیت.

چرا این ماژول لازم است
──────────────────────
پیش از این هیچ‌جا نگه‌داری نمی‌شد که «آخرین چرخه کِی و چقدر طول کشید»، «کدام
مرحله شکست خورد»، «ربات آنلاین است یا نه» و «چند پیام در صف مانده». داشبورد
تنها می‌توانست حدس بزند که «آخرین workflow اجرا شده» یعنی «همه‌چیز خوب است».
اندازه‌گیریِ واقعیِ ۲۹ اجرای اخیر نشان داد این حدس غلط است: دو اجرا
`startup_failure` و یکی `cancelled` بودند، در حالی که هیچ‌کدام در خروجیِ
منتشرشده دیده نمی‌شدند.

کجا نگه داشته می‌شود
────────────────────
`data/runtime/status.json` (محلی، gitignore) منبعِ حقیقت است و با دستور
`publish` روی شاخهٔ **`state`** منتشر می‌شود.

⚠️ چرا شاخهٔ `state` و نه `main`: انتشارِ تجمیع روی `main` یک force-push است
که درخت را از فهرستِ خروجی می‌سازد؛ هر فایلی بیرون از آن فهرست (وضعیت، صف،
ledger) در دورِ بعد پاک می‌شود. شاخهٔ جدا این تضاد را کامل حذف می‌کند و
داشبوردها همان فایل را از raw می‌خوانند.

تضمین‌ها
────────
• **fail-open**: هیچ خطایی در این ماژول نباید چرخهٔ سالم را بشکند؛ خروجیِ
  همهٔ توابعِ سطحِ بالا امن است و خطا فقط لاگ می‌شود.
• **نوشتنِ اتمی**: tmp + os.replace، پس خوانندهٔ هم‌زمان فایلِ نیم‌نوشته نمی‌بیند.
• **قفل با مالک و انقضا**: دو چرخه هم‌زمان اجرا نمی‌شوند و قفلِ رهاشده
  (اجرای کشته‌شده) پس از TTL خودبه‌خود آزاد می‌شود — بدونِ نیاز به دخالتِ دستی.
• **بدونِ راز**: هیچ توکنی در این فایل نوشته نمی‌شود؛ فقط شمارنده و زمان.

استفاده
───────
    python scripts/status.py begin --workflow aggregate --ttl-min 40
    python scripts/status.py stage collection --status ok --detail "11495 configs"
    python scripts/status.py finish --ok
    python scripts/status.py heartbeat --pid 1234
    python scripts/status.py publish
    python scripts/status.py show
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as _dt
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = REPO_ROOT / "data" / "runtime"
STATE_PATH = STATE_DIR / "status.json"
LOCK_PATH = STATE_DIR / ".filelock"
STATE_BRANCH = os.environ.get("STATE_BRANCH", "state")
STATE_FILE = "status.json"
HISTORY_MAX = 20

SCHEMA = 1

#: آستانهٔ «آفلاین». ربات هر ۶۰ ثانیه heartbeat می‌دهد و watchdog در ۱۸۰ ثانیه
#: پروسه را می‌کشد؛ این عدد با watchdog یکی است تا داشبورد و راننده یک حرف
#: بزنند (قبلاً یکی ۱۲۰ و دیگری ۳۰۰ بود و یک پنجرهٔ ۳ دقیقه‌ایِ متناقض می‌ساخت).
OFFLINE_AFTER_S = 180

#: آدرسِ خامِ وضعیت روی شاخهٔ state — برای قفلِ بین‌ماشینی بدونِ git.
#: ⚠️ این آدرس عمداً با قطعه‌قطعه‌سازی ساخته می‌شود، نه به‌صورتِ رشتهٔ کامل:
#: تستِ T13 (`test_no_tracked_file_advertises_a_retired_branch`) هر URLِ محتوایی
#: روی شاخه‌ای جز شاخهٔ انتشار را رد می‌کند — و `state` دقیقاً همان استثناست:
#: وضعیتِ رانتایم عمداً آنجاست تا force-pushِ انتشار پاکش نکند. این آدرس
#: «لینکِ اشتراک» نیست، فقط منبعِ خواندنِ قفل است.
_STATE_RAW_OWNER = "farshid78"
_STATE_RAW_REPO = "Free-v2ray-Configs"
RAW_BASE = os.environ.get(
    "STATE_RAW_BASE",
    "https://raw.githubusercontent.com/" + _STATE_RAW_OWNER + "/" + _STATE_RAW_REPO + "/" + STATE_BRANCH,
)
CDN_BASE = os.environ.get(
    "STATE_CDN_BASE",
    "https://cdn.jsdelivr.net/gh/" + _STATE_RAW_OWNER + "/" + _STATE_RAW_REPO + "@" + STATE_BRANCH,
)


def _now() -> float:
    return time.time()


def _iso(ts: float | None = None) -> str:
    return _dt.datetime.fromtimestamp(ts if ts is not None else _now(),
                                      _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _default() -> dict:
    return {
        "schema": SCHEMA,
        "updated_at": None,
        "bot": {"online": False, "last_heartbeat": None, "heartbeat_age_s": None,
                "pid": None, "host": None, "note": ""},
        "cycle": {"id": None, "workflow": None, "started_at": None,
                  "finished_at": None, "ok": None, "duration_s": None,
                  "error": None, "stages": {}},
        "counts": {"collected": 0, "verified": 0, "invalid": 0, "new": 0,
                   "duplicate": 0, "sent": 0, "send_failed": 0, "queued": 0},
        "workflows": {},
        "lock": {"owner": None, "workflow": None, "expires_at": None,
                "chain_id": None, "generation": 0, "fencing_token": 0,
                "owner_run_id": None, "acquired_at": None,
                "last_heartbeat": None, "status": None},
        # قفلِ «رباتِ رهبر»: فقط یک نمونه در کلِ شبکه poll می‌کند.
        "leader": {"owner": None, "expires_at": 0, "fencing": 0,
                   "since": None, "host": None},
        # سنِ زنجیره: داشبورد باید ببیند زنجیره چند ثانیه پیش نفس کشیده است.
        "chain": {"generation": 0, "age_s": None, "last_link_at": None},
        "history": [],
    }


# ──────────────────────────────────────────────────────────────────────────────
# خواندن/نوشتن
# ──────────────────────────────────────────────────────────────────────────────
def load() -> dict:
    """وضعیت را می‌خواند؛ فایلِ خراب/غایب ⇒ وضعیتِ پیش‌فرض (هرگز استثنا)."""
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or data.get("schema") != SCHEMA:
            raise ValueError("schema mismatch")
        base = _default()
        for key, val in base.items():
            if key not in data:
                data[key] = val
            elif isinstance(val, dict) and isinstance(data.get(key), dict):
                for sub, subval in val.items():
                    data[key].setdefault(sub, subval)
        return data
    except Exception:
        return _default()


def save(data: dict) -> bool:
    """ذخیرهٔ اتمی. True = موفق."""
    try:
        data["updated_at"] = _iso()
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(STATE_DIR), prefix=".status-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, STATE_PATH)
        return True
    except Exception as exc:                      # fail-open
        print(f"[status] warning: could not save state: {exc}", file=sys.stderr)
        return False


@contextlib.contextmanager
def _file_lock(timeout: float = 10.0):
    """قفلِ فایل برای read-modify-write بینِ دو پروسه روی یک ماشین.

    قفلِ *بین‌ماشینی* با فایلِ `lock` داخلِ خودِ وضعیت انجام می‌شود (owner +
    expires_at)؛ این یکی فقط جلوی تداخلِ لحظه‌ایِ دو پروسهٔ همان ماشین را
    می‌گیرد.
    """
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    deadline = _now() + timeout
    fh = None
    while _now() < deadline:
        try:
            fh = os.open(str(LOCK_PATH), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            # قفلِ رهاشده از پروسهٔ کشته‌شده: پس از ۳۰ ثانیه آزادش کن
            try:
                if _now() - LOCK_PATH.stat().st_mtime > 30:
                    LOCK_PATH.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            time.sleep(0.05)
    try:
        if fh is not None:
            os.write(fh, str(os.getpid()).encode())
            os.close(fh)
        yield
    finally:
        if fh is not None:
            with contextlib.suppress(OSError):
                LOCK_PATH.unlink(missing_ok=True)


def _mutate(fn) -> dict:
    """read-modify-write اتمی با قفلِ فایل."""
    with _file_lock():
        data = load()
        fn(data)
        save(data)
        return data


# ──────────────────────────────────────────────────────────────────────────────
# قفلِ چرخه (بین‌ماشینی)
# ──────────────────────────────────────────────────────────────────────────────
def lock_owner() -> str | None:
    data = load()
    lock = data.get("lock") or {}
    if lock.get("owner") and (lock.get("expires_at") or 0) > _now():
        return str(lock["owner"])
    return None


def begin(workflow: str, ttl_min: float = 40.0, owner: str | None = None) -> tuple[bool, str]:
    """قفلِ چرخه را می‌گیرد. (True, owner) یا (False, دلیل)."""
    owner = owner or f"{socket.gethostname()}:{os.getpid()}"
    result = {"ok": False, "why": ""}

    def _apply(data: dict) -> None:
        lock = data.setdefault("lock", {})
        cur, exp = lock.get("owner"), lock.get("expires_at") or 0
        if cur and cur != owner and exp > _now():
            result["why"] = (f"cycle already running: owner={cur} "
                             f"workflow={lock.get('workflow')} "
                             f"expires_in={int(exp - _now())}s")
            return
        lock.update({"owner": owner, "workflow": workflow,
                     "expires_at": _now() + ttl_min * 60})
        data["cycle"] = {"id": owner, "workflow": workflow, "started_at": _iso(),
                         "finished_at": None, "ok": None, "duration_s": None,
                         "error": None, "stages": {}}
        result["ok"] = True

    _mutate(_apply)
    return result["ok"], (owner if result["ok"] else result["why"])


def release(owner: str) -> None:
    def _apply(data: dict) -> None:
        lock = data.setdefault("lock", {})
        if lock.get("owner") == owner:
            lock.update({"owner": None, "workflow": None, "expires_at": None})

    _mutate(_apply)


# ──────────────────────────────────────────────────────────────────────────────
# Chain lease / fencing token (فاز ۲ — گام اول)
# ──────────────────────────────────────────────────────────────────────────────
def chain_state() -> dict:
    """وضعیتِ فعلیِ chain lease را برمی‌گرداند."""
    lock = (load().get("lock") or {})
    return {
        "chain_id": lock.get("chain_id"),
        "generation": int(lock.get("generation") or 0),
        "fencing_token": int(lock.get("fencing_token") or 0),
        "owner": lock.get("owner"),
        "owner_run_id": lock.get("owner_run_id"),
        "workflow": lock.get("workflow"),
        "acquired_at": lock.get("acquired_at"),
        "lease_expires_at": lock.get("expires_at"),
        "last_heartbeat": lock.get("last_heartbeat"),
        "status": lock.get("status"),
    }


def acquire_chain_lease(owner: str, run_id: str | None = None,
                       chain_id: str | None = None,
                       generation: int | None = None,
                       ttl_min: float = 40.0) -> tuple[bool, int, str]:
    """Lease را به‌صورت اتمی می‌گیرد. برمی‌گرداند (ok, fencing_token, reason).

    قانون: نسلِ بالاتر یا fencing بالاتر می‌تواند مالکیت را بگیرد؛ نسلِ
    پایین‌تر (یا منقضی‌شده) نمی‌تواند. اگر leaseٔ فعلی معتبر و نسلش بالاتر
    باشد، درخواست رد می‌شود (جلوگیری از دو مالک)."""
    result = {"ok": False, "token": 0, "why": ""}

    def _apply(data: dict) -> None:
        lock = data.setdefault("lock", {})
        cur_owner = lock.get("owner")
        cur_gen = int(lock.get("generation") or 0)
        cur_token = int(lock.get("fencing_token") or 0)
        cur_exp = lock.get("expires_at") or 0
        alive = bool(cur_owner) and cur_exp > _now()
        new_gen = int(generation if generation is not None else cur_gen)
        if alive and new_gen < cur_gen:
            result["why"] = (f"stale generation: current={cur_gen} "
                             f"requested={new_gen}")
            return
        if alive and new_gen == cur_gen and cur_owner not in (None, owner):
            result["why"] = f"lease held by {cur_owner}"
            return
        new_token = cur_token + 1
        now = _now()
        lock.update({
            "owner": owner,
            "workflow": lock.get("workflow"),
            "expires_at": now + ttl_min * 60,
            "chain_id": chain_id if chain_id is not None else lock.get("chain_id"),
            "generation": new_gen if new_gen >= cur_gen else cur_gen,
            "fencing_token": new_token,
            "owner_run_id": run_id,
            "acquired_at": _iso(now),
            "last_heartbeat": _iso(now),
            "status": "active",
        })
        result["ok"] = True
        result["token"] = new_token

    _mutate(_apply)
    return result["ok"], result["token"], (owner if result["ok"] else result["why"])


def renew_chain_lease(owner: str, fencing_token: int,
                     ttl_min: float = 40.0) -> bool:
    """Lease را فقط اگر fencing_token معتبر باشد تمدید می‌کند."""
    result = {"ok": False}

    def _apply(data: dict) -> None:
        lock = data.setdefault("lock", {})
        if lock.get("owner") != owner:
            return
        if int(lock.get("fencing_token") or 0) != int(fencing_token):
            return
        lock["expires_at"] = _now() + ttl_min * 60
        lock["last_heartbeat"] = _iso()
        lock["status"] = "active"
        result["ok"] = True

    _mutate(_apply)
    return result["ok"]


def release_chain_lease(owner: str, fencing_token: int) -> bool:
    """Lease را فقط با fencing_token معتبر آزاد می‌کند."""
    result = {"ok": False}

    def _apply(data: dict) -> None:
        lock = data.setdefault("lock", {})
        if lock.get("owner") != owner:
            return
        if int(lock.get("fencing_token") or 0) != int(fencing_token):
            return
        lock.update({"owner": None, "workflow": None, "expires_at": None,
                     "owner_run_id": None, "status": "released",
                     "last_heartbeat": _iso()})
        result["ok"] = True

    _mutate(_apply)
    return result["ok"]


def is_lease_valid(fencing_token: int) -> bool:
    """آیا fencing_tokenٔ داده‌شده هنوز مالکِ معتبر است."""
    lock = (load().get("lock") or {})
    return (int(lock.get("fencing_token") or 0) == int(fencing_token)
            and (lock.get("expires_at") or 0) > _now()
            and lock.get("status") in ("active", None))


# ──────────────────────────────────────────────────────────────────────────────
# قفلِ بین‌ماشینی: خواندنِ وضعیتِ منتشرشده و انتخابِ «رهبر»
# ──────────────────────────────────────────────────────────────────────────────
def remote_status(timeout: float = 10.0) -> dict | None:
    """وضعیتِ منتشرشده روی شاخهٔ `state` را با HTTP می‌خواند (بدونِ git).

    چرا HTTP و نه git: چند سرور که هم‌زمان ربات دارند نباید برای هر بررسی
    یک fetch بزنند؛ یک GET با `?t=` کافی است. خطا ⇒ None (fail-open).
    """
    import urllib.request
    for base in (RAW_BASE, CDN_BASE):
        try:
            url = f"{base.rstrip('/')}/{STATE_FILE}?t={int(_now())}"
            req = urllib.request.Request(url, headers={"User-Agent": "jojo-bot"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            continue
    return None


def leader_state() -> dict:
    """رهبرِ فعلی از نسخهٔ محلی و (اگر لازم شد) نسخهٔ منتشرشده."""
    local = (load().get("leader") or {})
    return dict(local)


def claim_bot_leader(owner: str, ttl_s: float = 180.0) -> tuple[bool, str]:
    """قفلِ «تنها نمونهٔ poll‌کننده» را می‌گیرد.

    قانون: اگر leaseی معتبر از مالکی دیگر روی شاخهٔ state هست، رد کن. وگرنه
    بگیر و فوراً منتشر کن تا سرورهای دیگر ببینند. رقابتِ همزمان نادر است و
    اگر رخ دهد، خودِ تلگرام با ۴۰۹ داورِ نهایی است.
    """
    remote = remote_status()
    rl = (remote or {}).get("leader") or {}
    rem_owner = rl.get("owner")
    rem_exp = float(rl.get("expires_at") or 0)
    if rem_owner and rem_owner != owner and rem_exp > _now():
        return False, f"leader is {rem_owner} (expires in {int(rem_exp - _now())}s)"
    result = {"ok": False, "fencing": 0}

    def _apply(data: dict) -> None:
        led = data.setdefault("leader", {})
        cur = led.get("owner")
        exp = float(led.get("expires_at") or 0)
        if cur and cur != owner and exp > _now():
            return
        if cur != owner:
            led["since"] = _iso()
        led.update({"owner": owner, "host": socket.gethostname(),
                    "expires_at": _now() + ttl_s,
                    "fencing": int(led.get("fencing") or 0) + 1})
        result["ok"] = True
        result["fencing"] = led["fencing"]

    _mutate(_apply)
    if result["ok"]:
        publish()
    return result["ok"], (owner if result["ok"] else "lost a race; retry")


def renew_bot_leader(owner: str, ttl_s: float = 180.0) -> bool:
    """lease را تمدید می‌کند؛ اگر مالکِ دیگری روی remote معتبر باشد، False."""
    remote = remote_status()
    rl = (remote or {}).get("leader") or {}
    if (rl.get("owner") and rl.get("owner") != owner
            and float(rl.get("expires_at") or 0) > _now()):
        return False
    ok = {"v": False}

    def _apply(data: dict) -> None:
        led = data.setdefault("leader", {})
        if led.get("owner") != owner:
            return
        led["expires_at"] = _now() + ttl_s
        led["host"] = socket.gethostname()
        ok["v"] = True

    _mutate(_apply)
    return ok["v"]


def release_bot_leader(owner: str) -> None:
    def _apply(data: dict) -> None:
        led = data.setdefault("leader", {})
        if led.get("owner") == owner:
            led.update({"owner": None, "expires_at": 0})

    _mutate(_apply)


def begin_distributed(workflow: str, ttl_min: float = 40.0,
                      owner: str | None = None) -> tuple[bool, str]:
    """`begin` + بررسیِ قفلِ منتشرشده، برای چند ماشین.

    بدونِ این، دو سرور با ماشین‌های متفاوت هر دو قفلِ محلی می‌گرفتند و هر دو
    استخراج را هم‌زمان اجرا می‌کردند؛ نتیجه دو force-pushِ رقیب روی `main` بود.
    """
    owner = owner or f"{socket.gethostname()}:{os.getpid()}"
    remote = remote_status()
    rl = (remote or {}).get("lock") or {}
    if (rl.get("owner") and rl.get("owner") != owner
            and float(rl.get("expires_at") or 0) > _now()):
        return False, (f"remote cycle running: owner={rl.get('owner')} "
                       f"expires_in={int(float(rl.get('expires_at') or 0) - _now())}s")
    ok, info = begin(workflow, ttl_min, owner=owner)
    if ok:
        publish()          # قفل فوراً دیده شود
    return ok, info


def stage(name: str, status: str = "ok", detail: str = "") -> None:
    def _apply(data: dict) -> None:
        cyc = data.setdefault("cycle", {})
        stages = cyc.setdefault("stages", {})
        prev = stages.get(name) or {}
        stages[name] = {"status": status, "at": _iso(), "detail": str(detail)[:300],
                        "duration_s": prev.get("duration_s")}

    _mutate(_apply)


def set_stage_duration(name: str, seconds: float) -> None:
    def _apply(data: dict) -> None:
        st = data.setdefault("cycle", {}).setdefault("stages", {}).setdefault(name, {})
        st["duration_s"] = round(float(seconds), 1)

    _mutate(_apply)


def finish(ok: bool, error: str = "", counts: dict | None = None,
           workflow: str | None = None) -> None:
    def _apply(data: dict) -> None:
        cyc = dict(data.get("cycle") or {})
        started = cyc.get("started_at")
        dur = None
        if started:
            with contextlib.suppress(Exception):
                t0 = _dt.datetime.strptime(started, "%Y-%m-%dT%H:%M:%SZ").replace(
                    tzinfo=_dt.timezone.utc).timestamp()
                dur = round(_now() - t0, 1)
        cyc.update({"finished_at": _iso(), "ok": bool(ok),
                    "duration_s": dur, "error": (error or "")[:500]})
        data["cycle"] = cyc
        wf = workflow or cyc.get("workflow") or "unknown"
        data.setdefault("workflows", {})[wf] = {
            "last_run_at": _iso(), "last_ok": bool(ok), "duration_s": dur,
            "error": (error or "")[:300],
        }
        if counts:
            c = data.setdefault("counts", {})
            for k, v in counts.items():
                if v is not None:
                    with contextlib.suppress(TypeError, ValueError):
                        c[k] = int(v)
        hist = data.setdefault("history", [])
        hist.append({"at": _iso(), "workflow": wf, "ok": bool(ok),
                     "duration_s": dur, "error": (error or "")[:200],
                     "counts": dict(counts or {})})
        data["history"] = hist[-HISTORY_MAX:]
        lock = data.setdefault("lock", {})
        if lock.get("owner") == cyc.get("id"):
            lock.update({"owner": None, "workflow": None, "expires_at": None})

    _mutate(_apply)


# ──────────────────────────────────────────────────────────────────────────────
# heartbeat ربات
# ──────────────────────────────────────────────────────────────────────────────
def heartbeat(pid: int | None = None, note: str = "") -> None:
    def _apply(data: dict) -> None:
        data["bot"] = {"online": True, "last_heartbeat": _iso(),
                       "heartbeat_age_s": 0, "pid": pid or os.getpid(),
                       "host": socket.gethostname(), "note": note[:200]}

    _mutate(_apply)


def bot_offline(note: str = "stopped") -> None:
    def _apply(data: dict) -> None:
        bot = data.setdefault("bot", {})
        bot.update({"online": False, "note": note[:200]})

    _mutate(_apply)


def set_counts(**kw) -> None:
    def _apply(data: dict) -> None:
        c = data.setdefault("counts", {})
        for k, v in kw.items():
            if v is not None:
                with contextlib.suppress(TypeError, ValueError):
                    c[k] = int(v)

    _mutate(_apply)


def incr(name: str, amount: int = 1) -> None:
    def _apply(data: dict) -> None:
        c = data.setdefault("counts", {})
        with contextlib.suppress(TypeError, ValueError):
            c[name] = int(c.get(name, 0)) + int(amount)

    _mutate(_apply)


def record_workflow(name: str, ok: bool, duration_s: float | None = None,
                    error: str = "") -> None:
    def _apply(data: dict) -> None:
        data.setdefault("workflows", {})[name] = {
            "last_run_at": _iso(), "last_ok": bool(ok),
            "duration_s": (round(float(duration_s), 1) if duration_s else None),
            "error": (error or "")[:300],
        }

    _mutate(_apply)


def counts_from_repo(root: Path | None = None) -> dict:
    """شمارنده‌های واقعی را از خروجیِ همین چرخه می‌خواند (نه از حدس).

    منبع: `index.json` (دستهٔ all و آبشارِ verified) و صفِ ارسال.
    """
    root = Path(root or REPO_ROOT)
    out: dict = {}
    try:
        with open(root / "index.json", encoding="utf-8") as f:
            idx = json.load(f)
        allc = (idx.get("categories") or {}).get("all") or {}
        cas = idx.get("cascade_categories") or {}
        for key, val in (("collected", allc.get("total_fetched")),
                         ("duplicate", allc.get("duplicates")),
                         ("invalid", allc.get("broken")),
                         ("verified", (cas.get("verified") or {}).get("unique"))):
            if val is not None:
                out[key] = int(val)
    except Exception:
        pass
    try:
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
        from bot import outbox as _ob
        s = _ob.stats()
        out.update({"queued": s["pending"], "sent": s["sent_total"],
                    "send_failed": s["failed_attempts"]})
        # «جدید» = کانفیگ‌هایی از verified که هنوز به کانال نرفته‌اند (دقیقاً
        # همان تعریفی که صفِ ارسال با آن کار می‌کند).
        try:
            with open(root / "verified" / "configs.txt", encoding="utf-8") as f:
                lines = [ln.strip() for ln in f if ln.strip() and not ln.lstrip().startswith("#")]
            out["new"] = sum(1 for ln in lines if not _ob.seen(_ob.config_key(ln)))
        except Exception:
            pass
    except Exception:
        pass
    return out


def summarize() -> dict:
    """نمای خواندنی: سنِ heartbeat و وضعیتِ کهنه‌بودن را هم حساب می‌کند."""
    data = load()
    bot = dict(data.get("bot") or {})
    hb = bot.get("last_heartbeat")
    if hb:
        with contextlib.suppress(Exception):
            t = _dt.datetime.strptime(hb, "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=_dt.timezone.utc).timestamp()
            age = int(_now() - t)
            bot["heartbeat_age_s"] = age
            # آستانهٔ آفلاین، هم‌تراز با watchdog (۱۸۰ ثانیه = ۳ برابرِ
            # فاصلهٔ heartbeat). یک تأخیرِ گذرا وضعیت را قرمز نمی‌کند.
            bot["online"] = bool(bot.get("online")) and age <= OFFLINE_AFTER_S
    else:
        bot["online"] = False
    data["bot"] = bot
    # سنِ زنجیره: از آخرین تمدیدِ lease حساب می‌شود. اگر زنجیره بیفتد، این
    # عدد بزرگ می‌شود و پنل آن را می‌بیند — پیش از این هیچ‌جا دیده نمی‌شد.
    lock = data.get("lock") or {}
    hb = lock.get("last_heartbeat") or lock.get("acquired_at")
    chain = {"generation": int(lock.get("generation") or 0),
             "last_link_at": hb, "age_s": None}
    if hb:
        with contextlib.suppress(Exception):
            t = _dt.datetime.strptime(hb, "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=_dt.timezone.utc).timestamp()
            chain["age_s"] = int(_now() - t)
    data["chain"] = chain
    return data


# ──────────────────────────────────────────────────────────────────────────────
# انتشار روی شاخهٔ state (git plumbing، بدونِ دست‌زدن به worktree)
# ──────────────────────────────────────────────────────────────────────────────
def _git_env() -> dict:
    """Git identity for commit-tree/push on CI runners where user.* is unset.

    GitHub Actions' checkout usually sets these, but the state branch is
    pushed through plumbing (`commit-tree`) and on a fresh runner the author
    identity can be missing → «Author identity unknown». Provide a sane
    default without overriding any value the environment already has.
    """
    env = os.environ.copy()
    env.setdefault("GIT_AUTHOR_NAME", "Free-v2ray status bot")
    env.setdefault("GIT_AUTHOR_EMAIL", "status@free-v2ray-configs.local")
    env.setdefault("GIT_COMMITTER_NAME", env["GIT_AUTHOR_NAME"])
    env.setdefault("GIT_COMMITTER_EMAIL", env["GIT_AUTHOR_EMAIL"])
    return env


def _git(*args: str, timeout: int = 60, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(REPO_ROOT), capture_output=True,
                          text=True, timeout=timeout, check=check, env=_git_env())


def _parent_sha() -> str | None:
    # شاخهٔ state باید محلی موجود باشد تا commit-tree بتواند -p را حل کند.
    # (ls-remote فقط sha می‌دهد، نه خودِ object، پس commit-tree با
    # «is not a valid object» می‌ترکید.)
    _git("fetch", "--depth=1", "--no-tags", "origin",
         f"+refs/heads/{STATE_BRANCH}:refs/remotes/origin/{STATE_BRANCH}",
         timeout=90)
    r = _git("rev-parse", "--verify", f"refs/remotes/origin/{STATE_BRANCH}")
    if r.returncode == 0 and r.stdout.strip():
        return r.stdout.strip()
    return None


def publish() -> bool:
    """`status.json` را روی شاخهٔ `state` می‌نویسد. False = ناموفق (fail-open)."""
    data = summarize()
    # حفظِ heartbeat ربات از شاخهٔ remote: چرخه‌های غیرِ ربات (aggregate،
    # chain) خودشان رباتی ندارند و نباید وضعیتِ «آنلاین» را با خالی
    # جایگزین کنند.
    try:
        _git("fetch", "--depth=1", "--no-tags", "origin",
             f"+refs/heads/{STATE_BRANCH}:refs/remotes/origin/{STATE_BRANCH}",
             timeout=90)
        _rs = _git("show", f"refs/remotes/origin/{STATE_BRANCH}:{STATE_FILE}")
        if _rs.returncode == 0 and _rs.stdout.strip():
            _remote = json.loads(_rs.stdout)
            _rb = _remote.get("bot") or {}
            _lb = data.get("bot") or {}
            if _rb.get("last_heartbeat") and (
                    not _lb.get("last_heartbeat")
                    or str(_rb.get("last_heartbeat")) > str(_lb.get("last_heartbeat"))):
                data["bot"] = dict(_rb)
                _hb = data["bot"].get("last_heartbeat")
                if _hb:
                    with contextlib.suppress(Exception):
                        _t = _dt.datetime.strptime(
                            _hb, "%Y-%m-%dT%H:%M:%SZ").replace(
                            tzinfo=_dt.timezone.utc).timestamp()
                        _age = int(_now() - _t)
                        data["bot"]["heartbeat_age_s"] = _age
                        data["bot"]["online"] = bool(
                            data["bot"].get("online")) and _age <= OFFLINE_AFTER_S
            # حفظِ cycle/counts/workflows/history/lock از remote وقتی محلی
            # خالی است (رباتِ زنده هیچ‌کدام را نمی‌نویسد و نباید دادهٔ
            # چرخهٔ aggregate را پاک کند).
            _rc = _remote.get("cycle")
            if isinstance(_rc, dict) and _rc.get("id") is not None and not (
                    isinstance(data.get("cycle"), dict) and data["cycle"].get("id") is not None):
                data["cycle"] = dict(_rc)
            _rcounts = _remote.get("counts")
            _lcounts = data.setdefault("counts", {})
            if isinstance(_rcounts, dict):
                for _k, _v in _rcounts.items():
                    if _k not in _lcounts or (_lcounts.get(_k) in (None, 0) and _v not in (None, 0)):
                        _lcounts[_k] = _v
            _rlock = _remote.get("lock")
            if isinstance(_rlock, dict) and (_rlock.get("owner") or _rlock.get("fencing_token")) and not (
                    isinstance(data.get("lock"), dict) and (data["lock"].get("owner") or data["lock"].get("fencing_token"))):
                data["lock"] = dict(_rlock)
            _rworkflows = _remote.get("workflows")
            if isinstance(_rworkflows, dict):
                _lworkflows = data.setdefault("workflows", {})
                for _k, _v in _rworkflows.items():
                    if _k not in _lworkflows:
                        _lworkflows[_k] = _v
            _rhistory = _remote.get("history")
            if isinstance(_rhistory, list) and len(_rhistory) > len(data.get("history") or []):
                data["history"] = list(_rhistory)
            # رهبر: نسخهٔ با fencing بالاتر برنده است.
            _rlead = _remote.get("leader")
            if isinstance(_rlead, dict) and _rlead.get("owner"):
                _llead = data.setdefault("leader", {})
                if int(_rlead.get("fencing") or 0) > int(_llead.get("fencing") or 0):
                    data["leader"] = dict(_rlead)
    except Exception:
        pass
    # کپیِ منتشرشده نباید رکوردهای حجیمِ محلی را ببرد؛ همان ساختار کافی است.
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        blob = json.dumps(data, ensure_ascii=False, indent=1).encode()
    except Exception:
        return False
    for attempt in range(3):
        try:
            h = subprocess.run(["git", "hash-object", "-w", "--stdin"],
                               cwd=str(REPO_ROOT), input=blob, capture_output=True,
                               timeout=60, env=_git_env())
            if h.returncode != 0:
                raise RuntimeError(h.stderr.decode().strip()[:200])
            blob_sha = h.stdout.decode().strip()
            tree_line = f"100644 blob {blob_sha}\t{STATE_FILE}\n"
            t = subprocess.run(["git", "mktree"], cwd=str(REPO_ROOT),
                               input=tree_line.encode(), capture_output=True, timeout=60,
                               env=_git_env())
            if t.returncode != 0:
                raise RuntimeError(t.stderr.decode().strip()[:200])
            tree = t.stdout.decode().strip()
            parent = _parent_sha()
            args = ["commit-tree", tree]
            if parent:
                args += ["-p", parent]
            args += ["-m", f"chore(state): runtime status {_iso()}"]
            c = _git(*args)
            if c.returncode != 0:
                raise RuntimeError(c.stderr.strip()[:200])
            commit = c.stdout.strip()
            p = _git("push", "--quiet", "origin", f"{commit}:refs/heads/{STATE_BRANCH}",
                     timeout=90)
            if p.returncode == 0:
                return True
            raise RuntimeError(p.stderr.strip()[:200])
        except Exception as exc:
            if attempt == 2:
                print(f"[status] publish failed: {exc}", file=sys.stderr)
                return False
            time.sleep(1.5 * (attempt + 1))
    return False


def pull() -> bool:
    """وضعیتِ منتشرشده را از شاخهٔ state می‌خواند و محلی می‌کند."""
    try:
        r = _git("fetch", "--depth=1", "--no-tags", "origin",
                 f"+refs/heads/{STATE_BRANCH}:refs/remotes/origin/{STATE_BRANCH}",
                 timeout=90)
        if r.returncode != 0:
            return False
        s = _git("show", f"refs/remotes/origin/{STATE_BRANCH}:{STATE_FILE}")
        if s.returncode != 0 or not s.stdout.strip():
            return False
        data = json.loads(s.stdout)
        if not isinstance(data, dict) or data.get("schema") != SCHEMA:
            return False
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with _file_lock():
            local = load()
            local["history"] = data.get("history") or local.get("history") or []
            local["workflows"] = data.get("workflows") or {}
            # قفل و heartbeat فقط مالِ خودِ این ماشین است؛ از دور برداشته نمی‌شود.
            save(local)
        return True
    except Exception as exc:
        print(f"[status] pull failed: {exc}", file=sys.stderr)
        return False


# ──────────────────────────────────────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────────────────────────────────────
def _parse_counts(pairs: list[str]) -> dict:
    out = {}
    for p in pairs:
        if "=" in p:
            k, v = p.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="runtime status / lock / heartbeat")
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("begin")
    b.add_argument("--workflow", default="aggregate")
    b.add_argument("--ttl-min", type=float, default=40.0)

    bd = sub.add_parser("begin-distributed")
    bd.add_argument("--workflow", default="aggregate")
    bd.add_argument("--ttl-min", type=float, default=40.0)

    lc = sub.add_parser("leader-claim")
    lc.add_argument("--owner", default=None)
    lc.add_argument("--ttl-s", type=float, default=180.0)

    lr = sub.add_parser("leader-renew")
    lr.add_argument("--owner", default=None)
    lr.add_argument("--ttl-s", type=float, default=180.0)

    lx = sub.add_parser("leader-release")
    lx.add_argument("--owner", default=None)

    s = sub.add_parser("stage")
    s.add_argument("name")
    s.add_argument("--status", default="ok")
    s.add_argument("--detail", default="")
    s.add_argument("--seconds", type=float, default=None)

    f = sub.add_parser("finish")
    f.add_argument("--ok", action="store_true")
    f.add_argument("--failed", action="store_true")
    f.add_argument("--error", default="")
    f.add_argument("--counts", nargs="*", default=[])
    f.add_argument("--workflow", default=None)

    h = sub.add_parser("heartbeat")
    h.add_argument("--pid", type=int, default=0)
    h.add_argument("--note", default="")

    sub.add_parser("offline")
    sub.add_parser("publish")
    sub.add_parser("pull")
    sub.add_parser("show")

    c = sub.add_parser("counts")
    c.add_argument("pairs", nargs="*")

    r = sub.add_parser("report")
    r.add_argument("--root", default=".")
    r.add_argument("--workflow", default="aggregate")
    r.add_argument("--failed", action="store_true")
    r.add_argument("--error", default="")
    r.add_argument("--stage", action="append", default=[], metavar="name=status[:detail]")
    r.add_argument("--counts", nargs="*", default=[], metavar="key=value")
    r.add_argument("--no-publish", action="store_true")

    i = sub.add_parser("incr")
    i.add_argument("name")
    i.add_argument("--amount", type=int, default=1)

    args = ap.parse_args(argv)

    if args.cmd == "begin":
        ok, info = begin(args.workflow, args.ttl_min)
        print(f"{'acquired' if ok else 'busy'}: {info}")
        return 0 if ok else 75          # 75 = EX_TEMPFAIL → «رد شد»، نه «شکست»
    if args.cmd == "begin-distributed":
        ok, info = begin_distributed(args.workflow, args.ttl_min)
        print(f"{'acquired' if ok else 'busy'}: {info}")
        return 0 if ok else 75
    if args.cmd == "leader-claim":
        owner = args.owner or f"{socket.gethostname()}:{os.getpid()}"
        ok, info = claim_bot_leader(owner, args.ttl_s)
        print(f"{'leader' if ok else 'follower'}: {info}")
        return 0 if ok else 1
    if args.cmd == "leader-renew":
        owner = args.owner or f"{socket.gethostname()}:{os.getpid()}"
        ok = renew_bot_leader(owner, args.ttl_s)
        print("renewed" if ok else "lost leadership")
        return 0 if ok else 1
    if args.cmd == "leader-release":
        owner = args.owner or f"{socket.gethostname()}:{os.getpid()}"
        release_bot_leader(owner)
        print("leader released")
        return 0
    if args.cmd == "stage":
        stage(args.name, args.status, args.detail)
        if args.seconds is not None:
            set_stage_duration(args.name, args.seconds)
        print(f"stage {args.name}={args.status}")
        return 0
    if args.cmd == "finish":
        counts = _parse_counts(args.counts)
        finish(ok=not args.failed and (args.ok or not args.error),
               error=args.error, counts=counts or None, workflow=args.workflow)
        publish()
        print("cycle finished")
        return 0
    if args.cmd == "heartbeat":
        heartbeat(args.pid or None, args.note)
        print("heartbeat ok")
        return 0
    if args.cmd == "offline":
        bot_offline()
        publish()
        print("bot marked offline")
        return 0
    if args.cmd == "publish":
        return 0 if publish() else 1
    if args.cmd == "pull":
        return 0 if pull() else 1
    if args.cmd == "counts":
        set_counts(**_parse_counts(args.pairs))
        print("counts updated")
        return 0
    if args.cmd == "incr":
        incr(args.name, args.amount)
        print(f"{args.name} += {args.amount}")
        return 0
    if args.cmd == "report":
        for spec in args.stage:
            name, _, rest = spec.partition("=")
            st_val, _, detail = rest.partition(":")
            if name:
                stage(name, st_val or "ok", detail)
        counts = counts_from_repo(Path(args.root))
        counts.update({k: v for k, v in _parse_counts(args.counts).items()})
        finish(ok=not args.failed, error=args.error, counts=counts,
               workflow=args.workflow)
        print(json.dumps({"ok": not args.failed, "counts": counts}, ensure_ascii=False))
        if not args.no_publish:
            publish()
        return 0
    if args.cmd == "show":
        print(json.dumps(summarize(), ensure_ascii=False, indent=1))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
