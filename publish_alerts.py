#!/usr/bin/env python3
"""Post newly discovered high-signal PC deals to Telegram and/or Discord.

Runs after fetch_deals.py + build_pages.py in the 6-hour refresh workflow.
Each deal is posted at most once; delivery state lives in data/alerts_sent.json.
PCs/laptops rejected by the personal upgrade filter are never alerted.

Environment (all optional - any unset channel is skipped):
  TELEGRAM_BOT_TOKEN   Bot API token from @BotFather (secret)
  TELEGRAM_CHAT_ID     Target channel/group id, e.g. -1001234567890 (secret)
  DISCORD_WEBHOOK_URL  Discord channel webhook URL (secret)
  DEALSIGNAL_BASE_URL  Public site URL used for deal-page links
  ALERTS_MIN_SAVINGS   Min estimated savings in $ to alert (default 15)
  ALERTS_MIN_PCT       Min estimated savings percent to alert (default 10)
  ALERTS_MAX_PER_RUN   Max alerts posted per run (default 4)

Usage:
  python publish_alerts.py            # post to configured channels
  python publish_alerts.py --dry-run  # print what would be posted, no network
  python publish_alerts.py --test     # send one test message, leave state untouched
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_FILE = ROOT / "data.json"
STATE_FILE = ROOT / "data" / "alerts_sent.json"
DEFAULT_BASE = "https://coda-uma.github.io/tech-deals-daily"
STATE_KEEP_DAYS = 30
MIN_SAVINGS_DEFAULT = 15.0
MIN_PCT_DEFAULT = 10.0
MAX_PER_RUN_DEFAULT = 4
TIMEOUT = 15


def log(msg: str) -> None:
    print(f"[alerts] {msg}", flush=True)


def env_float(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, "").strip())
        return value if value > 0 else default
    except ValueError:
        return default


def env_int(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, "").strip())
        return value if value > 0 else default
    except ValueError:
        return default


def base_url() -> str:
    raw = os.environ.get("DEALSIGNAL_BASE_URL", "").strip() or DEFAULT_BASE
    raw = raw.rstrip("/")
    return raw if raw.startswith(("http://", "https://")) else DEFAULT_BASE


def load_json(path: Path, fallback):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fallback


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def clean(text: str, limit: int = 190) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def qualifies(deal: dict, min_savings: float, min_pct: float) -> bool:
    if not deal.get("title") or not deal.get("url") or not deal.get("id"):
        return False
    if deal.get("category") == "pcs":
        # Kept PCs/laptops qualify; rejected ones are skipped via filtered_pcs.
        return True
    try:
        savings = float(deal.get("savings") or 0)
        pct = float(deal.get("savings_pct") or 0)
    except (TypeError, ValueError):
        return False
    return savings >= min_savings or pct >= min_pct


def deal_link(deal: dict, channel: str) -> str:
    did = str(deal["id"])
    return (
        f"{base_url()}/deal/{did}/"
        f"?utm_source={channel}&utm_medium=alert&utm_campaign=deal_alert"
    )


def format_message(deal: dict, channel: str) -> str:
    label = deal.get("category_label") or deal.get("category") or "PC"
    lines = [f"🔥 {label} deal: {clean(deal.get('title'))}"]

    price_bits = [str(b).strip() for b in (deal.get("price"), deal.get("discount")) if str(b or "").strip()]
    if price_bits:
        lines.append("💵 " + " · ".join(price_bits))

    try:
        savings = float(deal.get("savings") or 0)
        pct = deal.get("savings_pct") or 0
        avg = deal.get("avg_price")
    except (TypeError, ValueError):
        savings, pct, avg = 0.0, 0, None
    if savings > 0:
        extra = f" ({pct}% vs avg ${avg:,.0f})" if avg else (f" ({pct}% off)" if pct else "")
        lines.append(f"📉 Est. save ${savings:,.0f}{extra}")

    lines.append(f"🔗 {deal_link(deal, channel)}")
    return "\n".join(lines)


def post_json(url: str, payload: dict, label: str) -> bool:
    """POST JSON with a hard timeout. Never logs the URL (it may contain a secret)."""
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "DealSignalAlerts/1.0"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            if 200 <= resp.status < 300:
                return True
            log(f"{label} post failed: HTTP {resp.status}")
            return False
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            body = exc.read(4096).decode("utf-8", "replace")
            parsed = json.loads(body)
            detail = str(parsed.get("description") or parsed.get("message") or "")[:200]
        except Exception:
            detail = ""
        detail = " ".join(detail.split())
        log(f"{label} post failed: HTTP {exc.code}" + (f" ({detail})" if detail else ""))
        return False
    except Exception as exc:  # network, timeout, DNS, TLS - keep the workflow alive
        log(f"{label} post failed: {type(exc).__name__}")
        return False


def telegram_sender():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return None

    def send(text: str) -> bool:
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        return post_json(
            url,
            {"chat_id": chat_id, "text": text, "disable_web_page_preview": False},
            "telegram",
        )

    return send


def discord_sender():
    webhook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook.startswith("https://"):
        return None

    def send(text: str) -> bool:
        return post_json(
            webhook,
            {"content": text[:1990], "allowed_mentions": {"parse": []}},
            "discord",
        )

    return send


def pick_candidates(deals: list[dict], sent: dict, first_run: bool,
                    min_savings: float, min_pct: float, limit: int,
                    filtered_ids: set[str] | None = None) -> list[dict]:
    filtered_ids = filtered_ids or set()
    pool = []
    for deal in deals:
        if not isinstance(deal, dict):
            continue
        if deal.get("id") in sent or deal.get("id") in filtered_ids:
            continue
        if first_run and not deal.get("is_new"):
            continue
        if qualifies(deal, min_savings, min_pct):
            pool.append(deal)

    def rank(deal: dict):
        try:
            pct = float(deal.get("savings_pct") or 0)
            savings = float(deal.get("savings") or 0)
        except (TypeError, ValueError):
            pct, savings = 0.0, 0.0
        return (
            deal.get("category") == "pcs",
            1 if deal.get("is_new") else 0,
            pct,
            savings,
        )

    pool.sort(key=rank, reverse=True)
    return pool[:limit]


def main() -> int:
    # Emoji in log lines need UTF-8 even on a Windows cp1252 console.
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    dry_run = "--dry-run" in sys.argv[1:]
    test_mode = "--test" in sys.argv[1:]

    channels: list[tuple[str, object]] = []
    tg = telegram_sender()
    if tg:
        channels.append(("telegram", tg))
    dc = discord_sender()
    if dc:
        channels.append(("discord", dc))

    if test_mode:
        if not channels:
            log("No alert channels configured (TELEGRAM_* / DISCORD_WEBHOOK_URL).")
            return 1
        text = "✅ Deal Signal alerts are connected. New qualifying deals will post after each 6-hour refresh."
        ok = False
        for name, send in channels:
            if send(text):
                log(f"test message sent to {name}")
                ok = True
        return 0 if ok else 1

    data = load_json(DATA_FILE, {})
    deals = data.get("deals") if isinstance(data, dict) else None
    if not isinstance(deals, list) or not deals:
        log("No deals in data.json; nothing to do.")
        return 0

    state = load_json(STATE_FILE, {})
    first_run = not isinstance(state, dict) or not isinstance(state.get("sent"), dict)
    sent = dict(state.get("sent", {})) if isinstance(state, dict) and isinstance(state.get("sent"), dict) else {}

    min_savings = env_float("ALERTS_MIN_SAVINGS", MIN_SAVINGS_DEFAULT)
    min_pct = env_float("ALERTS_MIN_PCT", MIN_PCT_DEFAULT)
    limit = env_int("ALERTS_MAX_PER_RUN", MAX_PER_RUN_DEFAULT)
    filtered = data.get("filtered_pcs") if isinstance(data, dict) else None
    filtered_ids = {
        str(d.get("id")) for d in (filtered or [])
        if isinstance(d, dict) and d.get("id")
    }
    candidates = pick_candidates(deals, sent, first_run, min_savings, min_pct, limit, filtered_ids)

    if not candidates:
        log("No new qualifying deals.")
    elif dry_run:
        for deal in candidates:
            for name, _ in channels or [("(no channel configured)", None)]:
                log(f"dry-run {name}:\n{format_message(deal, name if name != '(no channel configured)' else 'site')}")
    elif not channels:
        log("No alert channels configured (TELEGRAM_* / DISCORD_WEBHOOK_URL); skipping.")
        return 0

    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    posted_any = False
    for deal in candidates:
        if dry_run or not channels:
            continue
        ok_any = False
        for name, send in channels:
            if send(format_message(deal, name)):
                ok_any = True
                log(f"posted {deal['id']} to {name}")
            time.sleep(0.4)  # stay well under channel rate limits
        if ok_any:
            sent[deal["id"]] = now
            posted_any = True

    # Prune delivery state: keep only deals still present and < STATE_KEEP_DAYS old.
    if posted_any:
        current_ids = {d.get("id") for d in deals if isinstance(d, dict)}
        cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=STATE_KEEP_DAYS)
        pruned = {}
        for did, stamp in sent.items():
            if did not in current_ids:
                continue
            try:
                when = dt.datetime.fromisoformat(str(stamp))
                if when.tzinfo is None:
                    when = when.replace(tzinfo=dt.timezone.utc)
            except ValueError:
                when = dt.datetime.now(dt.timezone.utc)
            if when >= cutoff:
                pruned[did] = stamp
        atomic_write_text(STATE_FILE, json.dumps({"sent": pruned}, ensure_ascii=False, indent=1) + "\n")
        log(f"state updated: {len(pruned)} tracked")
    return 0


if __name__ == "__main__":
    sys.exit(main())
