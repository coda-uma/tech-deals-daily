#!/usr/bin/env python3
"""Daily PC deals roundup - local fetch + filter script.

Pulls deal RSS feeds (Slickdeals), keeps PC-component / PC deals (RAM, GPUs,
prebuilts & laptops, storage, CPU/mobo/PSU, monitors), grabs each deal's
thumbnail image, estimates savings vs the average/regular price, de-dupes
against data/seen.json, then writes:
    data.json               snapshot used by index.html (local preview)
    deals/YYYY-MM-DD.md     daily roundup
    data/seen.json          first-seen index (dedupe)
    data/price_history.json per-product tracked prices (avg price / savings)

Stdlib only. All network calls are guarded (timeout=15, try/except) and
writes are atomic with a backup of the previous snapshot.

Usage:
    py fetch_deals.py
"""
from __future__ import annotations

import concurrent.futures
import datetime as dt
import email.utils
import hashlib
import html
import json
import os
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
DATA_FILE = ROOT / "data.json"
SEEN_FILE = ROOT / "data" / "seen.json"
BACKUP_FILE = ROOT / "data" / "deals.backup.json"
CONFIG_FILE = ROOT / "config.json"
HISTORY_FILE = ROOT / "data" / "price_history.json"
HISTORY_BACKUP_FILE = ROOT / "data" / "price_history.backup.json"
DEALS_DIR = ROOT / "deals"

try:  # Windows may not ship the IANA tz database; fall back to fixed EST.
    TZ = ZoneInfo("America/New_York")
except Exception:  # noqa: BLE001
    TZ = dt.timezone(dt.timedelta(hours=-5), "EST")
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36 DealsRoundup/1.0"
)
MAX_BYTES = 2_000_000
MAX_AGE_HOURS = 72
SEEN_KEEP_DAYS = 45
HISTORY_KEEP_DAYS = 60
IMG_SRC_RE = re.compile(r'<img[^>]+src="([^"]+)"', re.I)
ENCODED_TAG = "{http://purl.org/rss/1.0/modules/content/}encoded"

SD = "https://slickdeals.net/newsearch.php?searchin=first&rss=1&q={q}"
FEEDS = [
    ("Slickdeals Frontpage", "https://slickdeals.net/newsearch.php?mode=frontpage&searcharea=deals&searchin=first&rss=1"),
    ("Slickdeals GPU", SD.format(q=urllib.parse.quote("gpu"))),
    ("Slickdeals Graphics Card", SD.format(q=urllib.parse.quote("graphics card"))),
    ("Slickdeals DDR5", SD.format(q=urllib.parse.quote("ddr5"))),
    ("Slickdeals DDR4", SD.format(q=urllib.parse.quote("ddr4"))),
    ("Slickdeals RAM", SD.format(q=urllib.parse.quote("ram kit"))),
    ("Slickdeals SSD", SD.format(q=urllib.parse.quote("ssd"))),
    ("Slickdeals NVMe", SD.format(q=urllib.parse.quote("nvme"))),
    ("Slickdeals Gaming PC", SD.format(q=urllib.parse.quote("gaming pc"))),
    ("Slickdeals Prebuilt", SD.format(q=urllib.parse.quote("prebuilt pc"))),
    ("Slickdeals Monitor", SD.format(q=urllib.parse.quote("monitor"))),
    ("Slickdeals Ryzen", SD.format(q=urllib.parse.quote("ryzen"))),
    ("Slickdeals Motherboard", SD.format(q=urllib.parse.quote("motherboard"))),
    ("Slickdeals PSU", SD.format(q=urllib.parse.quote("power supply"))),
]

CATEGORY_ORDER = ["ram", "gpu", "pcs", "storage", "cpu", "monitor", "other"]
CATEGORY_LABELS = {
    "ram": "RAM",
    "gpu": "GPUs",
    "pcs": "PCs & Laptops",
    "storage": "Storage",
    "cpu": "CPU / Mobo / PSU / Cooling",
    "monitor": "Monitors",
    "other": "Other PC Gear",
}

# --- classification rules (order matters: first match wins) ---------------
PC_WORDS = re.compile(
    r"\b(gaming pc|gaming desktop|desktop(?!\s+(?:cpu|processor|memory|ram|motherboard|gpu|graphics))|prebuilt|pre-built|"
    r"laptop|notebook|macbook|mac mini|mac studio|imac|chromebook|mini pc|"
    r"all-in-one|workstation|pc tower|gaming computer(?!\s+monitor)|"
    r"expertbook|ideapad|thinkcentre|thinkpad|thinkbook|legion|omnibook|"
    r"vivobook|zenbook|proobook|elitebook|aspire|swift|surface|katana|"
    r"cyborg|crosshair|raider|vector|pulse|sword|nitro\s?\d|predator|omen|"
    r"victus|pavilion|inspiron|xps|latitude|framework|tuxedo|system76|"
    r"gaming a1[68]|rog\s?(?:zephyrus|flow)|tuf gaming a1[456]|loq|yoga|"
    r"duet|chromebox|copi|kamrui|acemagic|beelink|minisforum|gmktec|trigkey|geekom)\b",
    re.I,
)
# Explicit laptop / all-in-one words: a title with these + "monitor" is still a PC.
LAPTOP_WORDS = re.compile(r"\b(laptop|notebook|macbook|chromebook|all-in-one|2-in-1)\b", re.I)
# Screen-size model names ("16\" ...", "27-inch ...") for laptops and monitors.
PC_SIZE_WORDS = re.compile(
    r"(1[3-8](\.\d)?\s?[\"”]|1[3-8](\.\d)?[- ]inch)",
    re.I,
)
GPU_CARD_WORDS = re.compile(
    r"\b(rtx\s?\d{4}|gtx\s?\d{3,4}|radeon\s?rx|rx\s?\d{3,4}|arc\s?[ab]\d{3}|"
    r"graphics card|geforce|founders edition|gpu)\b",
    re.I,
)
RAM_KIT_WORDS = re.compile(
    r"\b(ddr[345]|ddr5x|ram kit|memory kit|desktop memory|rgb ram|non-ecc|"
    r"ecc udimm|udimm|sodimm|dimm|cl\d{2}|ram\b)",
    re.I,
)
RAM_BRANDS = re.compile(
    r"\b(g\.?skill|gskill|corsair|teamgroup|team group|kingston|crucial|"
    r"patriot|silicon power|oloy|t-force|adata|xpg|lexar|sabrent|"
    r"predator|vengeance|trident|ripjaws|fury)\b",
    re.I,
)
BUNDLE_WORDS = re.compile(r"\b(bundle|combo)\b", re.I)
STORAGE_WORDS = re.compile(
    r"\b(ssd|nvme|m\.2|hdd|hard drive|microsd|sd card|flash drive|portable ssd|"
    r"external ssd|solid state|ssd enclosure)\b",
    re.I,
)
CPU_WORDS = re.compile(
    r"\b(ryzen\s?\d|ryzen\s?ai|core\s?(i[3579]|ultra)\s?\d|threadripper|"
    r"processor|cpu|motherboard|mobo|am5|am4|lga\s?\d{3,4}|"
    r"power supply|psu|atx 3|aio|cpu cooler|liquid cooler|air cooler|"
    r"b650|b850|b550|b760|b860|z690|z790|z890|x670|x870|a620|a650|h610|h770)\b",
    re.I,
)
MONITOR_WORDS = re.compile(r"\bmonitor\b", re.I)
MONITOR_ALT_WORDS = re.compile(
    r"\b(oled|qhd|uhd|1440p|1080p|4k|ips|va panel|qd-mini|freesync|g-sync|"
    r"\d{2,3}\s?hz)\b",
    re.I,
)
# Things that are PC-adjacent but we don't want to surface as "deals".
# Note: keyboard/mouse are intentionally NOT excluded so laptop listings that
# mention "backlit keyboard & mouse" in the title still classify as PCs
# (standalone keyboards/mice match no category anyway).
EXCLUDE_WORDS = re.compile(
    r"\b(phone|iphone|pixel|galaxy|tablet|ipad|apple watch|smartwatch|"
    r"earbuds|headphones|headset|chair|desk\b|"
    r"ramen|watch|tv\b|television|soundbar|camera|lens|drone|console|"
    r"ps5|ps4|xbox|switch\b|router|modem|printer|ink\b|coffee|toy|lego|"
    r"handheld|stepper|treadmill|inflator|air compressor|projector|"
    r"dock\b|docking|mount|stand\b|light bar|screen protector|wave|"
    r"purifier|thermometer|weather station|baby|fitness tracker|"
    r"microwave|fridge|vacuum|mattress|pillow|shoes|shirt|hoodie|"
    r"speaker|receiver|amplifier|turntable|guitar|piano)\b",
    re.I,
)
MONITOR_FALSE = re.compile(
    r"\b(docking|dock|stepper|mount|arm\b|stand\b|light bar|protector|"
    r"tripod|monitor\s?arm|lcd monitor|air quality|air purifier|thermometer|"
    r"temperature|humidity|weather|baby|heart rate|blood pressure|glucose|"
    r"sleep|fitness|indoor)\b",
    re.I,
)


# --- PC upgrade filter: only show PCs/laptops clearly better than config.json's
# current build, at prices that make skipping them look silly. -----------------
DEFAULT_CONFIG = {
    "current_build": {
        "label": "Ryzen 5 5600X / RTX 3070 / 24GB DDR4 / 1TB NVMe",
        "gpu": "RTX 3070", "gpu_score": 100, "cpu_score": 100,
        "ram_gb": 24, "storage_gb": 1000,
    },
    "pc_rules": {
        "min_gpu_score": 120, "min_cpu_score": 105, "laptop_gpu_factor": 0.72,
        "price_caps": [[300, 3400], [200, 2200], [160, 1700], [140, 1400], [125, 1150], [110, 950]],
    },
}
# Relative gaming performance, RTX 3070 = 100 (approximate, for tier gating).
GPU_RULES = [
    (r"rtx\s?5090", 330, "RTX 5090"), (r"rtx\s?5080", 220, "RTX 5080"),
    (r"rtx\s?5070\s?ti", 175, "RTX 5070 Ti"), (r"rtx\s?5070", 135, "RTX 5070"),
    (r"rtx\s?5060\s?ti", 110, "RTX 5060 Ti"), (r"rtx\s?5060", 90, "RTX 5060"),
    (r"rtx\s?4090", 265, "RTX 4090"), (r"rtx\s?4080\s?super", 198, "RTX 4080 Super"),
    (r"rtx\s?4080", 190, "RTX 4080"), (r"rtx\s?4070\s?ti\s?super", 165, "RTX 4070 Ti Super"),
    (r"rtx\s?4070\s?ti", 155, "RTX 4070 Ti"), (r"rtx\s?4070\s?super", 142, "RTX 4070 Super"),
    (r"rtx\s?4070", 130, "RTX 4070"), (r"rtx\s?4060\s?ti", 95, "RTX 4060 Ti"),
    (r"rtx\s?4060", 80, "RTX 4060"), (r"rtx\s?3090", 160, "RTX 3090"),
    (r"rtx\s?3080\s?ti", 150, "RTX 3080 Ti"), (r"rtx\s?3080", 135, "RTX 3080"),
    (r"rtx\s?3070\s?ti", 108, "RTX 3070 Ti"), (r"rtx\s?3070", 100, "RTX 3070"),
    (r"rtx\s?3060\s?ti", 85, "RTX 3060 Ti"), (r"rtx\s?3060", 65, "RTX 3060"),
    (r"rtx\s?2000\s?ada", 95, "RTX 2000 Ada"),
    (r"rx\s?9070\s?xt", 165, "RX 9070 XT"), (r"rx\s?9070\s?gre", 132, "RX 9070 GRE"),
    (r"rx\s?9070", 145, "RX 9070"),
    (r"rx\s?9060\s?xt", 105, "RX 9060 XT"), (r"rx\s?7900\s?xtx", 210, "RX 7900 XTX"),
    (r"rx\s?7900\s?xt", 175, "RX 7900 XT"), (r"rx\s?7900\s?gre", 150, "RX 7900 GRE"),
    (r"rx\s?7800\s?xt", 125, "RX 7800 XT"), (r"rx\s?7700\s?xt", 112, "RX 7700 XT"),
    (r"rx\s?7600", 82, "RX 7600"), (r"rx\s?6800\s?xt", 125, "RX 6800 XT"),
    (r"rx\s?6800", 112, "RX 6800"), (r"rx\s?6700\s?xt", 95, "RX 6700 XT"),
    (r"arc\s?b580", 80, "Arc B580"), (r"arc\s?b570", 68, "Arc B570"),
    (r"arc\s?a770", 100, "Arc A770"), (r"arc\s?a750", 85, "Arc A750"),
]
# CPU relative performance, Ryzen 5 5600X = 100 (approximate). First match wins.
CPU_RULES = [
    (r"9950x3d", 200), (r"9900x3d", 195), (r"9850x3d|9800x3d", 190),
    (r"7950x3d", 185), (r"7800x3d", 165), (r"5800x3d|5700x3d", 115),
    (r"9700x", 150), (r"9600x", 132), (r"7500x3d|7600x3d", 132),
    (r"7950x|7900x", 165), (r"7900(?!\d)", 155), (r"7700x?", 140),
    (r"7600x?", 126), (r"7500f", 120), (r"8700f|8700g", 112),
    (r"5700x", 110), (r"5800x", 112), (r"5700(?!\d)", 100),
    (r"5600x", 100), (r"5600", 92), (r"5500", 80), (r"3600", 75),
    (r"285k", 175), (r"265k", 160), (r"245k", 142), (r"225f", 122),
    (r"14900k|14900hx", 165), (r"14700k|14650hx", 150), (r"13700|14700", 138),
    (r"12700|13620h", 118), (r"14400f|13400f", 118), (r"12400f", 102),
    (r"11800h|11400", 85), (r"10700", 95), (r"10400", 80),
    (r"ai 9 hx|ai 9 3\d\d", 140), (r"ai 7", 120), (r"ai 5", 95),
    (r"ultra 9 2\d\d", 165), (r"ultra 7 2\d\d", 148), (r"ultra 5 2\d\d", 115),
    (r"ultra [579]\s?\d{3}[a-z]*", 95), (r"core 7|core 5", 100),
    (r"i9-1[0-4]\d{3}h", 155), (r"i7-1[0-4]\d{3}h", 125), (r"i5-1[0-4]\d{3}h", 100),
]
DESKTOP_RE = re.compile(r"\b(desktop|gaming pc|pc tower|tower|workstation|prebuilt|pre-built|mini pc|mac mini|mac studio)\b", re.I)
LAPTOP_TITLE_RE = re.compile(
    r"\b(laptop|notebook|macbook|chromebook|2-in-1|legion|cyborg|crosshair|"
    r"raider|katana|vector|sword|omen|victus|omnibook|ideapad|thinkpad|"
    r"thinkbook|expertbook|vivobook|zenbook|elitebook|proobook|aspire|swift|"
    r"loq|yoga|surface|gaming a1[68]|tuf gaming a1[456]|rog\s?(?:zephyrus|flow)|"
    r"alienware|precision|zbook)\b",
    re.I,
)
RAM_GB_RE = re.compile(r"(\d{1,3})\s?(?:[xX]\s?(\d{1,3})\s?)?GB\s?(?:DDR\d?[A-Z]*|LPDDR\d?[A-Z]*|RAM|Memory|SDRAM)\b", re.I)
RAM_BARE_RE = re.compile(r",\s*(\d{2,3})\s?gb\b", re.I)
CPU_TOKEN_RE = re.compile(
    r"(?:ryzen\s?(?:ai\s?)?[3579]\s?\d{3,4}[a-z0-9]*|ultra\s?[579]\s?\d{3}[a-z]*|"
    r"core\s?[3579]\s?\d{3}[a-z]*|i[3579]-\d{4,5}[a-z]*)",
    re.I,
)
TB_RE = re.compile(r"(\d{1,2})\s?TB\b", re.I)
SSD_GB_RE = re.compile(r"(\d{2,4})\s?GB\s?(?:SSD|NVMe|HDD|M\.2|Solid State|Storage)\b", re.I)


def load_config() -> dict:
    cfg = load_json(CONFIG_FILE, {})
    if not isinstance(cfg, dict):
        cfg = {}
    merged = {"current_build": dict(DEFAULT_CONFIG["current_build"]), "pc_rules": dict(DEFAULT_CONFIG["pc_rules"])}
    for section in merged:
        if isinstance(cfg.get(section), dict):
            merged[section].update(cfg[section])
    return merged


def price_cap(score: float, caps: list) -> float:
    for lo, cap in sorted((c for c in caps if isinstance(c, (list, tuple)) and len(c) == 2), reverse=True):
        if score >= lo:
            return float(cap)
    return 0.0


def pc_verdict(title: str, desc: str, price: float | None, cfg: dict) -> tuple[bool, str]:
    """(keep?, reason) for a PCs & Laptops deal against the current build."""
    build, rules = cfg["current_build"], cfg["pc_rules"]
    tl, dl = title.lower(), (desc or "")[:1200].lower()
    laptop = not DESKTOP_RE.search(title) and bool(LAPTOP_TITLE_RE.search(title))

    gpu_score, gpu_name = 0.0, ""
    for text in (tl, dl):
        for pat, score, name in GPU_RULES:
            if re.search(pat, text):
                gpu_score, gpu_name = float(score), name
                break
        if gpu_score:
            break
    if not gpu_score:
        return False, "no dGPU specs"
    if laptop:
        gpu_score *= float(rules.get("laptop_gpu_factor", 0.72))
    if gpu_score < float(rules.get("min_gpu_score", 120)) or gpu_score <= float(build.get("gpu_score", 100)):
        return False, f"GPU {gpu_name}{' (laptop)' if laptop else ''} not clearly better"

    # CPU: match the title first; in the description only look at explicit
    # "Ryzen 7 9800X3D" / "Ultra 7 265K" / "i7-14650HX" tokens so memory speeds
    # like "DDR5-5600" can't be mistaken for a CPU model.
    cpu_score = 0
    cpu_texts = [tl]
    tokens = " ".join(CPU_TOKEN_RE.findall(dl))
    if tokens:
        cpu_texts.append(tokens.lower())
    for text in cpu_texts:
        for pat, score in CPU_RULES:
            if re.search(pat, text):
                cpu_score = score
                break
        if cpu_score:
            break
    if cpu_score:
        if cpu_score < float(rules.get("min_cpu_score", 105)) or cpu_score <= float(build.get("cpu_score", 100)):
            return False, "CPU not better than current"
    elif gpu_score < 140:  # unknown CPU only tolerated with a big GPU jump
        return False, "CPU unknown"

    ram = 0
    for text in (tl, dl):
        m = RAM_GB_RE.search(text)
        if m:  # "32GB DDR5" -> 32, "2x16GB" -> 32
            ram = int(m.group(1)) * (int(m.group(2)) if m.group(2) else 1)
            break
        m = RAM_BARE_RE.search(text)  # "RTX 5090, 32GB, 1TB" -> 32
        if m:
            ram = int(m.group(1))
            break
    if ram < int(build.get("ram_gb", 24)) * 0.99:
        return False, f"RAM {ram or '?'}GB under {build.get('ram_gb')}GB"

    storage = 0
    for text in (tl, dl):
        found = [int(x) * 1024 for x in TB_RE.findall(text)] + [int(x) for x in SSD_GB_RE.findall(text)]
        if found:
            storage = max(found)
            break
    if storage < int(build.get("storage_gb", 1000)) * 0.98:
        return False, f"storage {storage or '?'}GB under {build.get('storage_gb')}GB"

    if not price or price <= 0:
        return False, "no price"
    cap = price_cap(gpu_score, rules.get("price_caps", []))
    if price > cap:
        return False, f"${price:,.0f} over ${cap:,.0f} cap for {gpu_name} ({gpu_score:.0f})"
    return True, f"{gpu_name} ({gpu_score:.0f}) / cpu {cpu_score or '?'} / {ram}GB / {storage}GB <= ${cap:,.0f}"


def log(msg: str) -> None:
    print(msg, flush=True)


def http_get(url: str, timeout: int = 15) -> str | None:
    """Guarded GET: returns decoded text, or None on any failure."""
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/rss+xml, application/xml, text/xml, */*",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                return None
            raw = resp.read(MAX_BYTES)
        if not raw:
            return None
        return raw.decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001 - every failure is non-fatal
        log(f"  feed failed ({type(exc).__name__}): {url[:80]}")
        return None


def strip_tags(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text or "")).strip()


def clean_title(title: str) -> str:
    t = html.unescape(title or "")
    t = re.sub(r"<!\[CDATA\[|\]\]>", "", t)
    t = strip_tags(t)
    return t.strip()


def parse_feed(xml_text: str) -> list[dict]:
    items: list[dict] = []
    try:
        root = ET.fromstring(xml_text.lstrip("\ufeff"))
    except ET.ParseError:
        return items
    for node in root.iter("item"):
        get = lambda tag: (node.findtext(tag) or "").strip()  # noqa: E731
        title = clean_title(get("title"))
        link = html.unescape(get("link"))
        raw_date = get("pubDate") or get("date")
        if not title or not link:
            continue
        try:
            pub = email.utils.parsedate_to_datetime(raw_date)
            if pub.tzinfo is None:
                pub = pub.replace(tzinfo=dt.timezone.utc)
        except (TypeError, ValueError):
            pub = None
        image = None
        img_m = IMG_SRC_RE.search(get(ENCODED_TAG))
        if img_m:
            candidate = html.unescape(img_m.group(1)).strip()
            if candidate.startswith("//"):
                candidate = "https:" + candidate
            image = candidate if candidate.startswith("https://") else None
        items.append(
            {
                "title": title,
                "link": link,
                "description": strip_tags(get("description")),
                "image": image,
                "pub": pub,
            }
        )
    return items


def canonical_link(link: str) -> str:
    try:
        p = urllib.parse.urlsplit(link)
        q = urllib.parse.parse_qsl(p.query)
        q = [(k, v) for k, v in q if not k.lower().startswith("utm_") and k.lower() != "ref"]
        return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, urllib.parse.urlencode(q), ""))
    except ValueError:
        return link


PRICE_RE = re.compile(r"\$\s?(\d[\d,]*(?:\.\d{1,2})?)")


def extract_price(title: str) -> str | None:
    """Last dollar amount in the title is usually the deal price.

    Skips shipping add-ons ("+ $14.99 shipping"), savings ("Save $50") and
    coupon/rebate amounts ("$20 off", "$30 back") so they aren't mistaken
    for the headline price.
    """
    candidates: list[str] = []
    for m in PRICE_RE.finditer(title):
        before = title[max(0, m.start() - 14):m.start()]
        after = title[m.end():m.end() + 16]
        if re.search(r"(?:\+|\bsave|\bminus|\boff|\bcode|\bcoupon)\s*$", before, re.I):
            continue
        if after.startswith("+"):  # thresholds like "$35+", not "$1249 + Free Shipping"
            continue
        if re.match(r"\s*(?:off\b|shipping|s&h|s/h|\bcoupon|\bcode|\bback\b|rebate|via\b)", after, re.I):
            continue
        candidates.append(m.group(1))
    if not candidates:
        return None
    return "$" + candidates[-1]


def extract_discount(title: str) -> str | None:
    m = re.search(r"(\d{1,2})%\s*off", title, re.I)
    return f"{m.group(1)}% off" if m else None


REG_PRICE_RE = re.compile(
    r"(?:regular(?:ly)?\s+price(?:\s+of)?|reg(?:ular)?\.?\s*(?:price)?|was|were|"
    r"list\s+price|msrp|normally|usually|originally|typically|retail(?:s)?\s+for)"
    r"[^$]{0,24}\$\s?(\d[\d,]*(?:\.\d{1,2})?)",
    re.I,
)
PCT_OFF_RE = re.compile(r"(\d{1,2})(?:\.\d+)?%\s*off\b", re.I)
ABS_OFF_RE = re.compile(r"\$\s?(\d[\d,]*(?:\.\d{1,2})?)\s*off\b", re.I)
KEY_STOPWORDS = {
    "free", "shipping", "s", "h", "w", "with", "plus", "the", "and", "for",
    "new", "lowest", "price", "ever", "prime", "ac", "after", "code", "coupon",
    "ymmv", "only", "via", "at", "in", "store", "pickup", "ships",
}


def to_money(s: str | None) -> float | None:
    try:
        return float(str(s).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return None


def extract_reg_price(desc: str, price: float | None) -> float | None:
    """Stated regular/list price from the deal description, sanity-checked."""
    if not desc or not price:
        return None
    for m in REG_PRICE_RE.finditer(desc[:1500]):
        val = to_money(m.group(1))
        if val and price * 1.02 <= val <= price * 6:
            return round(val, 2)
    return None


def product_key(title: str) -> str:
    """Stable-ish product identity: title minus prices/discounts, first 8 words."""
    t = re.sub(r"\$[\d,]+(?:\.\d+)?", " ", title.lower())
    t = re.sub(r"\b\d+(?:\.\d+)?%\s*off\b", " ", t)
    words = [w for w in re.findall(r"[a-z0-9]+", t) if w not in KEY_STOPWORDS]
    return " ".join(words[:8])


def categorize(title: str) -> str | None:
    if EXCLUDE_WORDS.search(title):
        return None
    # 1) Monitors with an explicit "monitor" word (unless it's a laptop/AIO).
    if MONITOR_WORDS.search(title) and not MONITOR_FALSE.search(title) and not LAPTOP_WORDS.search(title):
        return "monitor"
    # 2) PCs & laptops: explicit model words, or screen size + PC internals.
    if PC_WORDS.search(title):
        return "pcs"
    if PC_SIZE_WORDS.search(title) and (
        GPU_CARD_WORDS.search(title) or CPU_WORDS.search(title) or STORAGE_WORDS.search(title)
    ):
        return "pcs"
    # 3) CPU/mobo/GPU bundles go to the CPU bucket, not RAM.
    if BUNDLE_WORDS.search(title) and (CPU_WORDS.search(title) or GPU_CARD_WORDS.search(title)):
        return "cpu"
    # 4) Standalone graphics cards.
    if GPU_CARD_WORDS.search(title):
        return "gpu"
    # 5) Standalone memory kits (brand + DDR/kit wording).
    if RAM_KIT_WORDS.search(title) and RAM_BRANDS.search(title):
        return "ram"
    if STORAGE_WORDS.search(title):
        return "storage"
    if CPU_WORDS.search(title):
        return "cpu"
    # 6) Monitor caught by size/panel wording only (e.g. '27" QHD 165Hz').
    if (
        MONITOR_ALT_WORDS.search(title)
        and PC_SIZE_WORDS.search(title)
        and not MONITOR_FALSE.search(title)
    ):
        return "monitor"
    return None


def deal_id(link: str, title: str) -> str:
    key = canonical_link(link) or re.sub(r"\W+", "", title.lower())[:80]
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def load_json(path: Path, default):
    try:
        with path.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(tmp, path)


def main() -> int:
    now_utc = dt.datetime.now(dt.timezone.utc)
    now_local = now_utc.astimezone(TZ)
    today = now_local.date().isoformat()
    cutoff = now_utc - dt.timedelta(hours=MAX_AGE_HOURS)

    # 1) Fetch all feeds concurrently (each call guarded).
    raw_items: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futs = {pool.submit(http_get, url): src for src, url in FEEDS}
        for fut in concurrent.futures.as_completed(futs):
            src = futs[fut]
            try:
                body = fut.result()
            except Exception as exc:  # noqa: BLE001
                log(f"  worker error ({type(exc).__name__}) for {src}")
                continue
            if not body:
                continue
            parsed = parse_feed(body)
            for it in parsed:
                it["source"] = src
                raw_items.append(it)
            log(f"  {src}: {len(parsed)} items")

    if not raw_items:
        log("No feed data returned; keeping existing snapshot untouched.")
        return 1

    # 2) Filter / classify / de-dupe.
    seen: dict = load_json(SEEN_FILE, {})
    if not isinstance(seen, dict):
        seen = {}
    existing = load_json(DATA_FILE, {})
    existing_deals = existing.get("deals", []) if isinstance(existing, dict) else []
    first_seen_by_id = {d.get("id"): d.get("first_seen", today) for d in existing_deals if d.get("id")}

    deals: dict[str, dict] = {}
    price_info: dict[str, dict] = {}
    pc_desc: dict[str, str] = {}
    for it in raw_items:
        cat = categorize(it["title"])
        if not cat:
            continue
        pub = it["pub"]
        if pub and pub < cutoff:
            continue
        did = deal_id(it["link"], it["title"])
        if did in deals:
            continue
        first_seen = (
            seen.get(did, {}).get("first_seen")
            or first_seen_by_id.get(did)
            or today
        )
        price_str = extract_price(it["title"])
        price_val = to_money(price_str)
        desc = it.get("description", "")
        # Discount wording: title first, then the deal description.
        discount = extract_discount(it["title"])
        pct_m = PCT_OFF_RE.search(it["title"]) or PCT_OFF_RE.search(desc[:900])
        abs_m = ABS_OFF_RE.search(desc[:900])
        if not discount and pct_m:
            discount = f"{pct_m.group(1)}% off"
        elif not discount and abs_m:
            discount = f"${abs_m.group(1)} off"
        deals[did] = {
            "id": did,
            "title": it["title"],
            "url": canonical_link(it["link"]),
            "image": it.get("image"),
            "category": cat,
            "category_label": CATEGORY_LABELS[cat],
            "price": price_str,
            "discount": discount,
            "source": it["source"],
            "posted_utc": pub.astimezone(dt.timezone.utc).isoformat(timespec="seconds") if pub else None,
            "first_seen": first_seen,
            "is_new": first_seen == today,
            "avg_price": None,
            "avg_source": None,
            "savings": 0.0,
            "savings_pct": 0,
        }
        price_info[did] = {
            "price": price_val,
            "reg": extract_reg_price(desc, price_val),
            "pct": int(pct_m.group(1)) if pct_m else None,
            "abs_off": to_money(abs_m.group(1)) if abs_m else None,
        }
        if cat == "pcs":
            pc_desc[did] = desc

    if not deals:
        log("Feeds returned data but no matching PC deals; keeping existing snapshot.")
        return 1

    # 3) Update seen index (prune old entries).
    keep_after = now_local.date() - dt.timedelta(days=SEEN_KEEP_DAYS)
    new_seen: dict = {}
    for did, meta in seen.items():
        try:
            if dt.date.fromisoformat(meta.get("first_seen", "1970-01-01")) >= keep_after:
                new_seen[did] = meta
        except (ValueError, AttributeError):
            continue
    for did, d in deals.items():
        if did not in new_seen:
            new_seen[did] = {"first_seen": d["first_seen"], "title": d["title"][:140]}

    # 4) Price history -> average price + estimated savings per deal.
    #    avg = mean of tracked prices for the same product (once >= 2 seen),
    #    else stated regular/list price, else price implied by "% off".
    history = load_json(HISTORY_FILE, {})
    if not isinstance(history, dict):
        history = {}
    price_cutoff = (now_local.date() - dt.timedelta(days=HISTORY_KEEP_DAYS)).isoformat()
    new_history: dict = {}
    for key, meta in history.items():
        try:
            fresh = {p: d for p, d in (meta.get("prices") or {}).items() if d >= price_cutoff}
        except AttributeError:
            continue
        if fresh:
            new_history[key] = {"title": str(meta.get("title", ""))[:100], "prices": fresh}

    for did, d in deals.items():
        info = price_info.get(did) or {}
        p, reg = info.get("price"), info.get("reg")
        key = product_key(d["title"])
        entry = new_history.setdefault(key, {"title": d["title"][:100], "prices": {}})
        if p is not None and p > 0:
            entry["prices"][f"{p:.2f}"] = today
            entry["title"] = d["title"][:100]
        observed = [float(x) for x in entry["prices"]]
        avg, source = None, None
        if p is not None and len(observed) >= 2:
            avg, source = round(sum(observed) / len(observed), 2), "tracked"
        elif reg:
            avg, source = reg, "list"
        elif p:
            pct, abs_off = info.get("pct"), info.get("abs_off")
            if pct and 5 <= pct <= 90:
                implied = p / (1 - pct / 100.0)
                if implied <= p * 6:
                    avg, source = round(implied, 2), "discount"
            elif abs_off and abs_off >= 5:
                implied = p + abs_off
                if implied <= p * 6:
                    avg, source = round(implied, 2), "discount"
        if avg and p is not None and avg - p >= 0.5:
            save = round(avg - p, 2)
            d["avg_price"], d["avg_source"] = avg, source
            d["savings"] = save
            d["savings_pct"] = round(save / avg * 100)

    # 4b) PCs & Laptops: keep only clear upgrades over the personal build in
    #     config.json (pc_verdict()). Rejected PCs stay out of the public
    #     deals list; copies go to filtered_pcs with a reason so the owner
    #     view can still show them in its personal filtered section.
    cfg = load_config()
    pc_kept, pc_dropped, pc_reasons = 0, 0, {}
    filtered_pcs: list[dict] = []
    for did in [k for k, d in deals.items() if d["category"] == "pcs"]:
        d = deals[did]
        ok, reason = pc_verdict(d["title"], pc_desc.get(did, ""), price_info.get(did, {}).get("price"), cfg)
        if ok:
            pc_kept += 1
        else:
            pc_dropped += 1
            key = "over price cap" if " over $" in reason else re.sub(r"\d+GB|\d+", "", reason).strip()
            pc_reasons[key] = pc_reasons.get(key, 0) + 1
            rejected = dict(d)
            rejected["pc_reject"] = reason
            filtered_pcs.append(rejected)
            del deals[did]
    filtered_pcs.sort(key=lambda d: (-d["savings"], d["title"].lower()))

    # 5) Build snapshot.
    ordered = sorted(
        deals.values(),
        key=lambda d: (
            CATEGORY_ORDER.index(d["category"]),
            0 if d["is_new"] else 1,
            -d["savings"],
            d["posted_utc"] or "",
        ),
    )
    snapshot = {
        "generated_at": now_local.isoformat(timespec="seconds"),
        "generated_date": today,
        "total": len(ordered),
        "new_today": sum(1 for d in ordered if d["is_new"]),
        "total_savings": round(sum(d["savings"] for d in ordered), 2),
        "savings_count": sum(1 for d in ordered if d["savings"] > 0),
        "counts": {c: sum(1 for d in ordered if d["category"] == c) for c in CATEGORY_ORDER},
        "pc_filter": {
            "build": cfg["current_build"].get("label", ""),
            "kept": pc_kept,
            "dropped": pc_dropped,
            "min_gpu_score": cfg["pc_rules"].get("min_gpu_score"),
        },
        "deals": ordered,
        "filtered_pcs": filtered_pcs,
    }

    # Validate before replacing anything on disk.
    blob = json.dumps(snapshot, ensure_ascii=False, indent=2)
    if (
        not isinstance(json.loads(blob).get("deals"), list)
        or not snapshot["deals"]
        or not isinstance(json.loads(blob).get("filtered_pcs"), list)
    ):
        log("Snapshot failed validation; keeping existing files.")
        return 1

    # Keep a backup of the previous good snapshot and price history.
    for src, dst in ((DATA_FILE, BACKUP_FILE), (HISTORY_FILE, HISTORY_BACKUP_FILE)):
        if src.exists():
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(src.read_bytes())
            except OSError as exc:
                log(f"  backup skipped ({type(exc).__name__})")
    atomic_write_text(DATA_FILE, blob + "\n")
    atomic_write_text(SEEN_FILE, json.dumps(new_seen, ensure_ascii=False, indent=1) + "\n")
    atomic_write_text(HISTORY_FILE, json.dumps(new_history, ensure_ascii=False, indent=1) + "\n")

    # 6) Daily markdown roundup (new-today deals; falls back to full list if none).
    roundup = [d for d in ordered if d["is_new"]] or ordered
    lines = [
        f"# PC Deals Roundup - {today}",
        "",
        f"_Generated {now_local.strftime('%Y-%m-%d %I:%M %p %Z')} - {len(roundup)} deal(s), "
        f"{snapshot['total']} tracked in the last {MAX_AGE_HOURS}h. "
        f"Est. savings vs avg: ${snapshot['total_savings']:,.0f} across {snapshot['savings_count']} deal(s)._",
        "",
        f"_PC upgrade filter: only builds clearly better than {snapshot['pc_filter']['build']} at don't-skip prices "
        f"({pc_kept} kept, {pc_dropped} filtered out today; filtered PCs are listed in the owner-only view)._",
        "",
    ]
    for cat in CATEGORY_ORDER:
        bucket = [d for d in roundup if d["category"] == cat]
        if not bucket:
            continue
        lines.append(f"## {CATEGORY_LABELS[cat]} ({len(bucket)})")
        lines.append("")
        for d in bucket[:12]:
            bits = [b for b in (d["price"], d["discount"]) if b]
            if d["savings"] > 0:
                bits.append(f"save ${d['savings']:,.0f} vs avg ${d['avg_price']:,.0f} ({d['savings_pct']}%)")
            extra = f" - {' / '.join(bits)}" if bits else ""
            lines.append(f"- [{d['title']}]({d['url']}){extra} _(via {d['source'].replace('Slickdeals ', 'SD ')}; first seen {d['first_seen']})_")
        lines.append("")
    if not any(d["category"] == "pcs" for d in roundup):
        lines += ["## PCs & Laptops (0)", "",
                  "_No PC/laptop deal today beats the current build at a price worth jumping on._", ""]
    if filtered_pcs:
        lines += [f"### Personal filter — PCs & Laptops below upgrade bar ({len(filtered_pcs)})", ""]
        for d in filtered_pcs[:10]:
            bits = " / ".join(b for b in (d["price"], d["pc_reject"]) if b)
            lines.append(f"- [{d['title']}]({d['url']}) - {bits}")
        if len(filtered_pcs) > 10:
            lines.append(f"- _…and {len(filtered_pcs) - 10} more in data.json (`filtered_pcs`)._")
        lines.append("")
    if not roundup:
        lines.append("_No matching PC deals found today._")
    atomic_write_text(DEALS_DIR / f"{today}.md", "\n".join(lines).strip() + "\n")

    log(
        f"Wrote {DATA_FILE.name}: {snapshot['total']} deals ({snapshot['new_today']} new today, "
        f"${snapshot['total_savings']:,.0f} est. savings vs avg across {snapshot['savings_count']} deals; "
        f"PCs kept {pc_kept}/{pc_kept + pc_dropped})"
    )
    if pc_reasons:
        log("  PC drops: " + ", ".join(f"{k} x{v}" for k, v in sorted(pc_reasons.items(), key=lambda kv: -kv[1])[:6]))
    log(f"Wrote deals/{today}.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
