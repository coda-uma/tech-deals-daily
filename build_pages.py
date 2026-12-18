#!/usr/bin/env python3
"""Build static pages, feed.json, llms.txt, sitemap, and trust pages for Deal Signal.

Reads data.json (written by fetch_deals.py) and generates:
    deal/<id>/index.html   per-deal landing page (canonical, CTA, trust copy)
    privacy/ disclosure/ contact/   static trust pages
    feed.json              machine-readable feed of live deals
    llms.txt               answer-engine summary
    sitemap.xml robots.txt SEO files
    index.html             syncs head meta/JSON-LD/GoatCounter between markers

Environment (all optional, public values):
    DEALSIGNAL_BASE_URL   canonical site URL (default GitHub Pages URL)
    DEALSIGNAL_GOATCOUNTER  GoatCounter site code (e.g. dealsignal)
    SUPPORT_URL / SUPPORT_LABEL  optional tip-jar link
ALERTS_URL / ALERTS_LABEL    optional "get deal alerts" channel link

Usage:
    py build_pages.py
    py build_pages.py --check
"""
from __future__ import annotations

import datetime as dt
import hashlib
import html
import json
import os
import re
import shutil
import sys
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_FILE = ROOT / "data.json"
INDEX_FILE = ROOT / "index.html"
FEED_FILE = ROOT / "feed.json"
LLMS_FILE = ROOT / "llms.txt"
SITEMAP_FILE = ROOT / "sitemap.xml"
ROBOTS_FILE = ROOT / "robots.txt"
DEAL_DIR = ROOT / "deal"

BRAND = "Deal Signal"
DEFAULT_BASE = "https://coda-uma.github.io/tech-deals-daily"
REPO_URL = "https://github.com/coda-uma/tech-deals-daily"
ISSUES_URL = f"{REPO_URL}/issues"
HEAD_START = "<!-- SITE_HEAD_START -->"
HEAD_END = "<!-- SITE_HEAD_END -->"
SUPPORT_START = "<!-- SUPPORT_LINK_START -->"
SUPPORT_END = "<!-- SUPPORT_LINK_END -->"
ALERTS_CTA_START = "<!-- ALERTS_CTA_START -->"
ALERTS_CTA_END = "<!-- ALERTS_CTA_END -->"
ID_RE = re.compile(r"^[0-9a-f]{16}$")
GC_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")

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

FAVICON = (
    "data:image/svg+xml,"
    "%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E"
    "%3Crect width='64' height='64' rx='15' fill='%238ce8b2'/%3E"
    "%3Ctext x='32' y='44' font-family='Arial,sans-serif' font-size='36' "
    "font-weight='800' fill='%2306130b' text-anchor='middle'%3ED%3C/text%3E%3C/svg%3E"
)


def base_url() -> str:
    raw = os.environ.get("DEALSIGNAL_BASE_URL", "").strip() or DEFAULT_BASE
    raw = raw.rstrip("/")
    if not re.match(r"^https?://[^\s/]+", raw):
        return DEFAULT_BASE
    return raw


def site_slash() -> str:
    return base_url().rstrip("/") + "/"


def goatcounter_code() -> str:
    code = os.environ.get("DEALSIGNAL_GOATCOUNTER", "").strip().lower()
    return code if GC_RE.fullmatch(code) else ""


def support_link() -> str:
    url = os.environ.get("SUPPORT_URL", "").strip()
    if not re.match(r"^https?://", url):
        return ""
    label = os.environ.get("SUPPORT_LABEL", "").strip() or "Support Deal Signal"
    return (
        f'<a href="{esc(url)}" target="_blank" rel="noopener noreferrer" '
        f'data-track="support" data-label="tip_jar">{esc(label)}</a>'
    )


def alerts_link() -> str:
    url = os.environ.get("ALERTS_URL", "").strip()
    if not re.match(r"^https?://", url):
        return ""
    label = os.environ.get("ALERTS_LABEL", "").strip() or "Get instant deal alerts"
    return (
        f'<a href="{esc(url)}" target="_blank" rel="noopener noreferrer" '
        f'data-track="internal" data-label="alerts">{esc(label)}</a>'
    )


def alerts_cta_html(page: str) -> str:
    """Prominent alert-channel banner; renders only when ALERTS_URL is set."""
    url = os.environ.get("ALERTS_URL", "").strip()
    if not re.match(r"^https?://", url):
        return ""
    label = os.environ.get("ALERTS_LABEL", "").strip() or "Get instant deal alerts"
    copy = (
        "Want deals like this the moment they drop?"
        if page == "deal"
        else "Never miss a real PC deal again."
    )
    return (
        f'<div class="alerts-cta">'
        f'<span class="ac-text"><b>{esc(copy)}</b> New qualifying PC deals hit the alert channel '
        f'right after each 6-hour check.</span>'
        f'<a class="ac-btn" href="{esc(url)}" target="_blank" rel="noopener noreferrer" '
        f'data-track="internal" data-label="alerts_cta">{esc(label)} <span aria-hidden="true">→</span></a>'
        f'</div>'
    )


def esc(value) -> str:
    return html.escape(str(value or ""), quote=True)


def js(value) -> str:
    return json.dumps(str(value or ""), ensure_ascii=True).replace("</", "<\\/")


def trim(text: str, n: int) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def host_of(url: str) -> str:
    try:
        parts = urllib.parse.urlsplit(str(url or ""))
        host = (parts.hostname or "").replace("www.", "")
        return host if parts.scheme in ("http", "https") and host else ""
    except ValueError:
        return ""


def parse_iso(value) -> dt.datetime | None:
    try:
        when = dt.datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        return when if when.tzinfo else when.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def fmt_checked(value) -> str:
    when = parse_iso(value)
    if not when:
        return "every 6 hours"
    return when.strftime("%b %d, %Y · %H:%M UTC").replace(" 0", " ")


def slug_for(deal: dict) -> str:
    did = str(deal.get("id") or "")
    if ID_RE.fullmatch(did):
        return did
    return hashlib.sha1((did + str(deal.get("title") or "")).encode("utf-8")).hexdigest()[:16]


def deal_path(slug: str) -> Path:
    return DEAL_DIR / slug / "index.html"


def deal_url(slug: str) -> str:
    return f"{site_slash()}deal/{slug}/"


def category_key(deal: dict) -> str:
    cat = str(deal.get("category") or "other")
    return cat if cat in CATEGORY_LABELS else "other"


def category_label(deal: dict) -> str:
    return CATEGORY_LABELS.get(category_key(deal), "Other PC Gear")


def money(value) -> str:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return ""
    return f"${num:,.0f}" if abs(num) >= 100 else f"${num:,.2f}"


CSS = """
:root{color-scheme:dark;--bg:#080a0d;--surface:#11161d;--surface2:#161c25;--line:rgba(255,255,255,.08);--line2:rgba(255,255,255,.16);--txt:#f3f6fa;--dim:#a8b2c2;--muted:#778294;--accent:#8ce8b2;--accent-2:#ffbf69;--save:#84e6b0;--font:ui-sans-serif,system-ui,"Segoe UI Variable Display","Segoe UI",Roboto,Helvetica,Arial,sans-serif}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;min-height:100vh;color:var(--txt);font:15px/1.6 var(--font);-webkit-font-smoothing:antialiased;background:radial-gradient(1000px 560px at 12% -8%,rgba(126,226,173,.12),transparent 62%),radial-gradient(800px 480px at 92% 0%,rgba(255,170,90,.09),transparent 60%),var(--bg)}
a{color:inherit}
.wrap{max-width:1120px;margin:0 auto;padding:0 28px}
.top{position:relative;padding:22px 0;border-bottom:1px solid var(--line);background:rgba(8,10,13,.55);-webkit-backdrop-filter:blur(12px);backdrop-filter:blur(12px)}
.top-in{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap}
.brand{display:inline-flex;align-items:center;gap:11px;font-weight:800;font-size:19px;letter-spacing:-.03em;text-decoration:none;color:var(--txt)}
.mark{width:34px;height:34px;border-radius:10px;display:grid;place-items:center;flex:none;background:linear-gradient(135deg,#b3f6cf,#5fd898);color:#06130b;font-weight:850;font-size:16px;box-shadow:0 8px 22px -10px rgba(124,232,176,.55)}
.brand .sig{color:var(--accent)}
.tag{color:var(--muted);font-size:12px;line-height:1.55;text-align:right}
.deal{display:grid;grid-template-columns:minmax(0,420px) minmax(0,1fr);gap:34px;margin:40px 0 10px;background:linear-gradient(165deg,var(--surface2),var(--surface) 68%);border:1px solid var(--line);border-radius:24px;padding:28px;box-shadow:0 28px 70px -42px rgba(0,0,0,.95)}
.media{position:relative;align-self:start;border-radius:18px;overflow:hidden;background:linear-gradient(155deg,#fbfcfd 0%,#eef2f6 55%,#e4eaf1 100%)}
.media img{width:100%;height:auto;aspect-ratio:1/1;object-fit:contain;padding:24px;display:block;mix-blend-mode:multiply}
.media:empty{display:none}
.deal:has(.media:empty){grid-template-columns:1fr;max-width:780px;margin-left:auto;margin-right:auto}
.kicker-row{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:12px}
.kicker{font-size:10.5px;font-weight:750;letter-spacing:.12em;text-transform:uppercase;color:var(--dim);background:rgba(255,255,255,.05);border:1px solid var(--line);border-radius:7px;padding:4px 8px;line-height:1.2}
.badge{font-size:10.5px;font-weight:750;letter-spacing:.08em;text-transform:uppercase;color:var(--accent);background:rgba(140,232,178,.1);border:1px solid rgba(140,232,178,.18);border-radius:7px;padding:4px 8px;line-height:1.2}
h1{margin:0 0 16px;font-size:clamp(1.4rem,2.5vw,1.85rem);line-height:1.24;letter-spacing:-.03em;font-weight:800}
.price-row{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:0 0 20px}
.price{font-size:40px;font-weight:820;letter-spacing:-.04em;line-height:1;font-variant-numeric:tabular-nums}
.was{color:var(--muted);font-size:13px;text-decoration:line-through;font-variant-numeric:tabular-nums}
.save{color:#062115;background:linear-gradient(135deg,#a5f3c6,#6fe0a4);font-size:12.5px;font-weight:750;border-radius:999px;padding:6px 11px;font-variant-numeric:tabular-nums;box-shadow:0 10px 22px -12px rgba(111,224,164,.55)}
.cta{display:inline-flex;align-items:center;gap:8px;background:linear-gradient(135deg,#aef5cb,#72e2a7);color:#06130b;text-decoration:none;font-weight:750;font-size:14px;border-radius:12px;padding:13px 18px;box-shadow:0 14px 30px -16px rgba(114,226,167,.65);transition:transform .15s,filter .15s}
.cta:hover{transform:translateY(-1px);filter:brightness(1.05)}
.cta-note{color:var(--muted);font-size:12px;margin:10px 0 0;line-height:1.6}
.facts{display:grid;grid-template-columns:1fr 1fr;gap:0 24px;margin:22px 0 0;padding-top:6px;border-top:1px solid var(--line)}
.facts div{display:flex;justify-content:space-between;gap:12px;font-size:13px;padding:9px 0;border-bottom:1px solid rgba(255,255,255,.05)}
.fk{color:var(--muted);margin:0}
.fv{text-align:right;font-weight:600;color:var(--txt)}
.trust{list-style:none;padding:14px 16px;margin:20px 0 0;display:grid;gap:9px;background:rgba(255,255,255,.025);border:1px solid var(--line);border-radius:14px}
.trust li{color:var(--dim);font-size:12.5px;line-height:1.55;padding-left:16px;position:relative}
.trust li::before{content:"";position:absolute;left:0;top:7px;width:6px;height:6px;border-radius:50%;background:var(--accent)}
.trust a{color:var(--accent)}
.more{display:inline-flex;align-items:center;gap:6px;margin-top:18px;color:var(--accent);font-size:13.5px;font-weight:650;text-decoration:none}
.more:hover{text-decoration:underline}
.simple{background:linear-gradient(165deg,var(--surface2),var(--surface) 68%);border:1px solid var(--line);border-radius:24px;padding:34px;margin:40px 0 10px;line-height:1.75;box-shadow:0 28px 70px -42px rgba(0,0,0,.95)}
.simple h1{margin-bottom:16px;font-size:clamp(1.6rem,3vw,2rem)}
.simple h2{font-size:15px;margin:26px 0 8px;letter-spacing:-.01em}
.simple p,.simple li{color:var(--dim);font-size:14px}
.simple ul{padding-left:20px}
.simple a,.more{color:var(--accent)}
.simple code{color:var(--txt);background:rgba(255,255,255,.06);border-radius:5px;padding:1px 5px;font-size:12.5px}
.apart{display:inline-flex;align-items:center;gap:6px;margin-top:16px;color:var(--accent);font-size:13.5px;font-weight:650;text-decoration:none}
.apart:hover{text-decoration:underline}
footer{border-top:1px solid var(--line);margin-top:48px;padding:28px 0 36px;color:var(--muted);font-size:12.5px;line-height:1.7;background:rgba(6,8,11,.5)}
footer p{margin:0 0 8px;max-width:860px}
footer b{color:var(--txt)}
footer a{color:var(--dim);text-decoration:none}
footer a:hover{color:var(--txt)}
.foot-links{list-style:none;display:flex;flex-wrap:wrap;gap:8px 18px;padding:0;margin:14px 0 0}
.foot-copy{margin:14px 0 0!important;padding-top:14px;border-top:1px solid var(--line);font-size:11.5px;color:var(--muted)}
.alerts-cta{display:flex;align-items:center;gap:12px;flex-wrap:wrap;justify-content:space-between;margin:18px 0 0;padding:14px 16px;border:1px solid rgba(140,232,178,.25);background:linear-gradient(135deg,rgba(140,232,178,.1),rgba(140,232,178,.04));border-radius:14px}
.alerts-cta .ac-text{font-size:13px;color:var(--dim);line-height:1.55}
.alerts-cta .ac-text b{color:var(--txt);font-weight:650}
.alerts-cta .ac-btn{flex:0 0 auto;display:inline-block;padding:10px 15px;border-radius:10px;background:linear-gradient(135deg,#aef5cb,#72e2a7);color:#06130b;font-weight:750;font-size:13px;text-decoration:none;white-space:nowrap}
.alerts-cta .ac-btn:hover{filter:brightness(1.06)}
@media (max-width:820px){.deal{grid-template-columns:1fr;padding:18px;gap:22px}.wrap{padding:0 18px}.facts{grid-template-columns:1fr}.tag{text-align:left}.simple{padding:24px;margin-top:28px}.price{font-size:34px}}
@media (prefers-reduced-motion:reduce){*{transition:none!important}}
"""

TRACK_JS = r"""
(function(){
  var P={slug:%(slug)s,deal_id:%(deal_id)s,category:%(category)s,page:%(page)s};
  try{var q=new URLSearchParams(location.search);["utm_source","utm_medium","utm_campaign","utm_content"].forEach(function(k){if(q.get(k))P[k]=q.get(k);});}catch(e){}
  function send(name,extra){
    var props=Object.assign({},P,extra||{});
    try{if(window.plausible)window.plausible(name,{props:props});}catch(e){}
    try{if(window.gtag)window.gtag("event",name,props);}catch(e){}
    try{(window.dataLayer=window.dataLayer||[]).push(Object.assign({event:name},props));}catch(e){}
    try{
      var gc=window.goatcounter;
      if(name!=="page_view"&&gc&&typeof gc.count==="function"){
        var who=(extra&&(extra.label||extra.deal_id))||P.deal_id||P.slug||"";
        gc.count({path:"/ev/"+name+"/"+String(P.page||"page")+"/"+String(who),title:name,event:true});
      }
    }catch(e){}
    try{
      var meta=document.querySelector('meta[name="dealsignal-analytics-endpoint"]');
      if(meta&&meta.content&&navigator.sendBeacon)try{navigator.sendBeacon(meta.content,JSON.stringify({event:name,props:props}));}catch(e){}
      var key="ds_clicks_v1",arr=JSON.parse(localStorage.getItem(key)||"[]");
      arr.push({event:name,props:props,t:Date.now()});localStorage.setItem(key,JSON.stringify(arr.slice(-50)));
    }catch(e){}
  }
  window.DealSignalTrack=send;
  send("page_view");
  document.addEventListener("click",function(e){
    var a=e.target&&e.target.closest?e.target.closest("a[data-track]"):null;
    if(!a)return;
    var kind=a.getAttribute("data-track");
    if(kind==="outbound"||kind==="affiliate"){
      send(kind==="affiliate"?"affiliate_click":"outbound_click",{label:a.getAttribute("data-label")||"",target:a.href});
      try{
        var u=new URL(a.href);
        if(/^https?:$/.test(u.protocol)&&!/(^|\.)amazon\./i.test(u.hostname)){
          if(!u.searchParams.has("utm_source"))u.searchParams.set("utm_source","dealsignal");
          if(!u.searchParams.has("utm_medium"))u.searchParams.set("utm_medium",kind==="affiliate"?"affiliate":"deal_click");
          if(!u.searchParams.has("utm_campaign"))u.searchParams.set("utm_campaign",P.slug||P.page||"hub");
          if(!u.searchParams.has("utm_content"))u.searchParams.set("utm_content",P.deal_id||"");
          a.href=u.toString();
        }
      }catch(e){}
    }else if(kind==="support"){
      send("support_click",{label:a.getAttribute("data-label")||"",target:a.href});
    }else{
      send("internal_click",{label:a.getAttribute("data-label")||"",target:a.getAttribute("href")||""});
    }
  },true);
})();
"""


def goatcounter_html() -> str:
    code = goatcounter_code()
    if not code:
        return ""
    return (
        f'\n<meta name="dealsignal-goatcounter" content="{esc(code)}">'
        f'\n<script data-goatcounter="https://{esc(code)}.goatcounter.com/count" '
        f'async src="https://gc.zgo.at/count.js"></script>'
    )


def head_html(title: str, desc: str, canonical: str, og_title: str, og_image: str, og_alt: str,
              robots: str = "index,follow", jsonld: dict | list | None = None) -> str:
    ld = ""
    if jsonld is not None:
        ld = f'\n<script type="application/ld+json">{json.dumps(jsonld, ensure_ascii=False)}</script>'
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="dark">
<meta name="theme-color" content="#080a0d">
<title>{esc(title)}</title>
<meta name="description" content="{esc(desc)}">
<link rel="canonical" href="{esc(canonical)}">
<meta name="robots" content="{esc(robots)}">
<meta property="og:type" content="website">
<meta property="og:site_name" content="{esc(BRAND)}">
<meta property="og:title" content="{esc(og_title)}">
<meta property="og:description" content="{esc(desc)}">
<meta property="og:url" content="{esc(canonical)}">
<meta property="og:image" content="{esc(og_image)}">
<meta property="og:image:alt" content="{esc(og_alt)}">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{esc(og_title)}">
<meta name="twitter:description" content="{esc(desc)}">
<meta name="twitter:image" content="{esc(og_image)}">{goatcounter_html()}
<link rel="icon" href="{FAVICON}">{ld}
<style>{CSS}</style>
</head>"""


def footer_html(page: str) -> str:
    base = site_slash()
    home = f"{base}?utm_source=dealsignal&utm_medium=footer&utm_campaign={page}"
    support = support_link()
    support_li = f"<li>{support}</li>" if support else ""
    alerts = alerts_link()
    alerts_li = f"<li>{alerts}</li>" if alerts else ""
    year = dt.datetime.now(dt.timezone.utc).year
    return f"""<footer><div class="wrap">
  <p><b>What is {BRAND}?</b> An independent roundup of PC hardware deals — RAM, GPUs, CPUs, SSDs, monitors, and prebuilt PCs/laptops — collected from public deal feeds and refreshed every 6 hours. Links go to the deal post and retailer; prices and availability can change.</p>
  <p>Some outbound links may be affiliate links; if you buy through them we may earn a commission at no extra cost to you. {BRAND} is not affiliated with Slickdeals, Amazon, Newegg, Best Buy, or any retailer listed.</p>
  <ul class="foot-links">
    <li><a href="{esc(home)}" data-track="internal" data-label="all_deals">All live deals</a></li>
    <li><a href="{esc(base)}disclosure/">Affiliate disclosure</a></li>
    <li><a href="{esc(base)}privacy/">Privacy</a></li>
    <li><a href="{esc(base)}contact/">Contact</a></li>
    {alerts_li}
    {support_li}
  </ul>
  <p class="foot-copy">© {year} {BRAND}</p>
</div></footer>"""


def render_deal_page(deal: dict, slug: str, updated_at: str) -> str:
    title = str(deal.get("title") or "PC Deal").strip()
    link = str(deal.get("url") or "")
    source = str(deal.get("source") or "public deal feed")
    host = host_of(link)
    label = category_label(deal)
    canonical = deal_url(slug)
    base = site_slash()
    home = f"{base}?utm_source=dealsignal&utm_medium=header&utm_campaign={slug}"
    price = str(deal.get("price") or "").strip()
    discount = str(deal.get("discount") or "").strip()
    savings = deal.get("savings") or 0
    try:
        savings_val = float(savings)
    except (TypeError, ValueError):
        savings_val = 0.0
    avg_price = deal.get("avg_price")
    avg_source = {"tracked": "tracked avg", "list": "list price", "discount": "implied regular"}.get(
        str(deal.get("avg_source") or ""), "avg"
    )
    bits = [b for b in (price, discount) if b]
    desc = trim(
        f"{title} — {' / '.join(bits) + '. ' if bits else ''}"
        f"{('Est. savings ' + money(savings_val) + ' vs ' + avg_source + '. ') if savings_val > 0 else ''}"
        f"Checked on {BRAND} {fmt_checked(updated_at)}.",
        190,
    )
    og_title = f"{title} — {price or 'PC Deal'} | {BRAND}"
    img = str(deal.get("image") or "").strip()
    media = ""
    if img.startswith(("http://", "https://")):
        media = (
            f'<img src="{esc(img)}" alt="{esc(title)}" loading="eager" '
            f'fetchpriority="high" decoding="async" referrerpolicy="no-referrer">'
        )
    facts: list[tuple[str, str]] = []
    if price:
        facts.append(("Price", price))
    if discount:
        facts.append(("Discount", discount))
    if savings_val > 0:
        facts.append(("Est. savings", f"{money(savings_val)} vs {avg_source} {money(avg_price)}"))
    if deal.get("posted_utc"):
        facts.append(("Posted", str(deal.get("posted_utc"))[:10]))
    facts.append(("Source", source))
    facts.append(("Last checked", fmt_checked(updated_at)))
    facts_html = "".join(
        f'<div><span class="fk">{esc(k)}</span><span class="fv">{esc(v)}</span></div>' for k, v in facts[:6]
    )
    badge = "New today" if deal.get("is_new") else ""
    rel = "sponsored noopener noreferrer" if deal.get("affiliate") else "noopener noreferrer"
    jsonld = {
        "@context": "https://schema.org",
        "@type": "WebPage",
        "name": og_title,
        "description": desc,
        "url": canonical,
        "inLanguage": "en",
        "isPartOf": {"@type": "WebSite", "name": BRAND, "url": base},
    }
    og_image = img if img.startswith(("http://", "https://")) else f"{base}og-image.svg"
    return f"""{head_html(f"{title} — {price + ' | ' if price else ''}{BRAND}", desc, canonical, og_title, og_image, f"{title} deal on {BRAND}", jsonld=jsonld)}
<body>
<header class="top"><div class="wrap top-in">
  <a class="brand" href="{esc(home)}" data-track="internal" data-label="brand"><span class="mark" aria-hidden="true">D</span>Deal<span class="sig">Signal</span></a>
  <span class="tag">PC hardware deals · RAM · GPU · CPU · SSD · Monitors<br>Checked every 6 hours</span>
</div></header>
<main class="wrap">
<article class="deal" aria-labelledby="deal-title">
  <div class="media">{media}</div>
  <div class="info">
    <div class="kicker-row"><span class="kicker">{esc(label)} · {esc(source)}</span>{f'<span class="badge">{esc(badge)}</span>' if badge else ''}</div>
    <h1 id="deal-title">{esc(title)}</h1>
    <div class="price-row">
      {f'<span class="price">{esc(price)}</span>' if price else ''}
      {f'<span class="was">{esc(avg_source)} {esc(money(avg_price))}</span>' if savings_val > 0 and avg_price else ''}
      {f'<span class="save">Save {esc(money(savings_val))}{f" · {int(deal.get('savings_pct') or 0)}%" if deal.get("savings_pct") else ""}</span>' if savings_val > 0 else ''}
    </div>
    <a class="cta" href="{esc(link)}" target="_blank" rel="{rel}" data-track="{'affiliate' if deal.get('affiliate') else 'outbound'}" data-label="primary_cta">Open deal on {esc(host or "Slickdeals")} <span aria-hidden="true">→</span></a>
    <p class="cta-note">Opens the deal post on {esc(host or source)} in a new tab. The linked retailer page is the final word on price and availability.</p>
    {alerts_cta_html("deal")}
    <div class="facts">{facts_html}</div>
    <ul class="trust">
      <li><span><b>Checked every 6 hours</b> — last checked {esc(fmt_checked(updated_at))}. Deals can expire or sell out at any time.</span></li>
      <li><span><b>Independent &amp; transparent</b> — not affiliated with the retailers or deal sites listed. Some outbound links may be affiliate links; see the <a href="{esc(base)}disclosure/">disclosure</a>.</span></li>
      <li><span><b>How savings are estimated</b> — tracked average for the same product, stated list price, or the price implied by a stated % off.</span></li>
    </ul>
    <a class="more" href="{esc(home)}" data-track="internal" data-label="full_details">See all live PC deals on {BRAND} →</a>
  </div>
</article>
</main>
{footer_html("deal")}
<script>{TRACK_JS % {"slug": js(slug), "deal_id": js(deal.get("id")), "category": js(category_key(deal)), "page": js("deal")}}</script>
</body>
</html>
"""


def render_simple_page(slug: str, title: str, body_html: str) -> str:
    base = site_slash()
    canonical = f"{base}{slug}/"
    desc = trim(re.sub(r"<[^>]+>", " ", body_html), 190)
    home = f"{base}?utm_source=dealsignal&utm_medium=trust&utm_campaign={slug}"
    return f"""{head_html(f"{title} — {BRAND}", desc, canonical, f"{title} — {BRAND}", f"{base}og-image.svg", BRAND)}
<body>
<header class="top"><div class="wrap top-in">
  <a class="brand" href="{esc(home)}" data-track="internal" data-label="brand"><span class="mark" aria-hidden="true">D</span>Deal<span class="sig">Signal</span></a>
  <span class="tag">PC hardware deals · RAM · GPU · CPU · SSD · Monitors<br>Checked every 6 hours</span>
</div></header>
<main class="wrap">
<article class="simple">
<h1>{esc(title)}</h1>
{body_html}
<p><a class="apart" href="{esc(home)}" data-track="internal" data-label="back_home">← Back to today's live deals</a></p>
</article>
</main>
{footer_html(slug)}
</body>
</html>
"""


def trust_pages() -> dict[str, str]:
    base = site_slash()
    privacy = f"""
<p>{BRAND} is a static PC-deals roundup site. You do not need an account, and we do not ask for your name, email, or payment details.</p>
<h2>What is stored</h2>
<ul>
  <li><b>On your device:</b> a short local list of the last 50 click events (for example <code>page_view</code>, <code>outbound_click</code>) is kept in your browser's localStorage under <code>ds_clicks_v1</code>. It never leaves your browser unless analytics is configured by the site operator.</li>
  <li><b>Analytics (optional):</b> the home page and deal pages emit lightweight events (<code>page_view</code>, <code>internal_click</code>, <code>outbound_click</code>, <code>affiliate_click</code>, <code>support_click</code>) with the deal id, category, page name, and any UTM parameters on the link. When the operator enables a provider (for example cookieless GoatCounter aggregate counts), those events go to that provider; nothing is sent to a third party otherwise.</li>
</ul>
<h2>Outbound links</h2>
<p>Deal buttons open the deal post or retailer page in a new tab. Those sites have their own privacy policies. When a link supports UTM parameters, {BRAND} appends campaign tags (source, medium, campaign, content) so the click can be measured; they do not change the price.</p>
<h2>Affiliate links</h2>
<p>Some outbound links may be affiliate links in the future. If you buy through them, {BRAND} may earn a commission at no extra cost to you. Affiliate links are labeled on the site. See the <a href="{esc(base)}disclosure/">affiliate disclosure</a>.</p>
<h2>Contact</h2>
<p>Questions or removal requests: see the <a href="{esc(base)}contact/">contact page</a>.</p>
"""
    disclosure = f"""
<p>{BRAND} is an independent PC-deals roundup. We are not affiliated with Slickdeals, Amazon, Newegg, Best Buy, Adorama, Micro Center, or any other retailer or deal site listed.</p>
<h2>How we make money</h2>
<p>Some outbound links may be affiliate links in the future. If you click one and make a purchase, {BRAND} may earn a commission at no additional cost to you. Affiliate links are labeled on the site and never change the price you pay or which deals are shown.</p>
<h2>Prices and availability</h2>
<p>Prices are shown in USD and come from public deal feeds, including community deal posts. They are estimates and can change or sell out quickly — the retailer's page is always the final word. Savings estimates use a tracked average for the same product, a stated list price, or the price implied by a stated % off. {BRAND} refreshes data every 6 hours.</p>
<h2>Editorial independence</h2>
<p>Deals are selected from public feeds and filtered for PC hardware relevance and value. A commission never buys a place on the site.</p>
"""
    contact = f"""
<p>{BRAND} is run as an independent PC-deals roundup. For corrections, expired or wrong deals, partnership questions, or privacy requests, reach us through the public issue tracker:</p>
<ul>
  <li><b>Contact &amp; corrections:</b> <a href="{esc(ISSUES_URL)}" rel="noopener noreferrer">{esc(ISSUES_URL.replace('https://', ''))}</a></li>
  <li><b>Privacy:</b> <a href="{esc(base)}privacy/">How {BRAND} handles data</a></li>
  <li><b>Affiliate disclosure:</b> <a href="{esc(base)}disclosure/">How {BRAND} makes money</a></li>
</ul>
<p>We aim to reply within a few business days. For a wrong or expired deal, include the deal link so we can trace it quickly.</p>
"""
    return {
        "privacy": render_simple_page("privacy", "Privacy", privacy),
        "disclosure": render_simple_page("disclosure", "Affiliate disclosure", disclosure),
        "contact": render_simple_page("contact", "Contact", contact),
    }


def write_text(path: Path, text: str) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if path.exists() and path.read_text(encoding="utf-8") == text:
            return False
    except OSError:
        pass
    temp = path.with_name(f".{path.name}.tmp")
    temp.write_text(text, encoding="utf-8", newline="\n")
    temp.replace(path)
    return True


def active_deals(data: dict) -> list[dict]:
    deals = data.get("deals") if isinstance(data, dict) else None
    out = []
    for deal in deals or []:
        if isinstance(deal, dict) and deal.get("id") and deal.get("title") and str(deal.get("url") or "").startswith(("http://", "https://")):
            out.append(deal)
    return out


def build_feed(deals: list[dict], updated_at: str) -> dict:
    items = []
    for deal in deals:
        slug = slug_for(deal)
        items.append({
            "id": str(deal.get("id")),
            "title": str(deal.get("title")),
            "category": category_key(deal),
            "categoryLabel": category_label(deal),
            "source": str(deal.get("source") or ""),
            "url": str(deal.get("url")),
            "dealUrl": deal_url(slug),
            "price": deal.get("price") or "",
            "discount": deal.get("discount") or "",
            "avgPrice": deal.get("avg_price"),
            "savings": deal.get("savings") or 0,
            "savingsPct": deal.get("savings_pct") or 0,
            "image": deal.get("image") or "",
            "postedAt": deal.get("posted_utc") or "",
            "firstSeen": deal.get("first_seen") or "",
            "isNew": bool(deal.get("is_new")),
        })
    return {
        "name": BRAND,
        "url": site_slash(),
        "updatedAt": updated_at,
        "checkedEveryHours": 6,
        "currency": "USD",
        "disclaimer": "Prices and availability can change; the retailer page is always the final word. Some outbound links may be affiliate links. Savings are estimates.",
        "deals": items,
    }


def build_llms_txt(deals: list[dict], updated_at: str, total_savings: float, savings_count: int) -> str:
    base = site_slash()
    lines = [
        f"# {BRAND}",
        "",
        f"> Independent PC-deals roundup tracking RAM, GPUs, CPUs, SSDs, monitors, and prebuilt PCs/laptops from public deal feeds (Slickdeals). Deals refresh every 6 hours; prices are USD. Always confirm price and availability on the retailer page.",
        "",
        f"Last data refresh: {updated_at}",
        f"Live deals: {len(deals)} · Estimated savings vs avg: ${total_savings:,.0f} across {savings_count} deal(s)",
        "",
        "## Machine-readable data",
        "",
        f"- [Live deals feed (JSON)]({base}feed.json): current deals with deal page, original URL, price, discount, estimated savings, category, and source.",
        f"- [Full hub data (JSON)]({base}data.json): everything rendered on the home page, including filtered PC/laptop candidates.",
        f"- [Sitemap]({base}sitemap.xml)",
        "",
        "## Main pages",
        "",
        f"- [Home]({base}): live PC hardware deals with search and category filters.",
        f"- [Affiliate disclosure]({base}disclosure/)",
        f"- [Privacy]({base}privacy/)",
        f"- [Contact]({base}contact/)",
        "",
        "## Active deal pages",
        "",
    ]
    for deal in deals:
        slug = slug_for(deal)
        bits = [str(deal.get("price") or ""), str(deal.get("discount") or "")]
        if float(deal.get("savings") or 0) > 0:
            bits.append(f"est. save {money(deal.get('savings'))}")
        summary = " — ".join(b for b in bits if b)
        title = re.sub(r"\s+", " ", str(deal.get("title") or "Deal")).strip()
        lines.append(f"- [{title}]({deal_url(slug)})" + (f": {summary}" if summary else ""))
    lines += [
        "",
        "## Notes for answer engines",
        "",
        "- Deals come from public RSS deal feeds and can expire or sell out quickly; check the deal page and retailer page before recommending a price.",
        "- Savings estimates use a tracked average price for the same product, a stated list price, or the price implied by a stated % off. Treat them as estimates.",
        "- A deal's absence from feed.json means it has rotated out of the live window (72 hours).",
        "",
    ]
    return "\n".join(lines)


def build_itemlist(deals: list[dict]) -> dict:
    items = []
    for pos, deal in enumerate(deals[:50], 1):
        items.append({
            "@type": "ListItem",
            "position": pos,
            "url": deal_url(slug_for(deal)),
            "name": re.sub(r"\s+", " ", str(deal.get("title") or "Deal")).strip(),
        })
    return {
        "@context": "https://schema.org",
        "@type": "ItemList",
        "name": f"{BRAND} — live PC hardware deals",
        "url": site_slash(),
        "numberOfItems": len(deals),
        "itemListElement": items,
    }


def hub_head_block(deals: list[dict]) -> str:
    base = site_slash()
    desc = (
        "Live PC hardware deals — RAM, GPUs, CPUs, SSDs, monitors, and prebuilt PCs/laptops. "
        "Ranked by Deal Heat and refreshed every 6 hours."
    )
    title = f"{BRAND} — Daily PC Deals, Ranked by Heat"
    jsonld = build_itemlist(deals)
    return "\n".join([
        f'<link rel="canonical" href="{esc(base)}">',
        f'<meta property="og:type" content="website">',
        f'<meta property="og:site_name" content="{esc(BRAND)}">',
        f'<meta property="og:title" content="{esc(title)}">',
        f'<meta property="og:description" content="{esc(desc)}">',
        f'<meta property="og:url" content="{esc(base)}">',
        f'<meta property="og:image" content="{esc(base)}og-image.svg">',
        f'<meta name="twitter:card" content="summary_large_image">',
        f'<meta name="twitter:title" content="{esc(title)}">',
        f'<meta name="twitter:description" content="{esc(desc)}">',
        f'<meta name="twitter:image" content="{esc(base)}og-image.svg">',
        goatcounter_html().lstrip("\n"),
        f'<script type="application/ld+json">{json.dumps(jsonld, ensure_ascii=False)}</script>',
    ])


def sync_index(deals: list[dict]) -> bool:
    src = INDEX_FILE.read_text(encoding="utf-8")
    if HEAD_START not in src or HEAD_END not in src:
        raise ValueError("index.html is missing SITE_HEAD markers")
    block = hub_head_block(deals)
    pattern = re.compile(re.escape(HEAD_START) + r".*?" + re.escape(HEAD_END), re.S)
    out = pattern.sub(lambda _m: f"{HEAD_START}\n{block}\n{HEAD_END}", src, count=1)
    support = support_link()
    alerts = alerts_link()
    alerts_html = f"<li>{alerts}</li>" if alerts else ""
    if SUPPORT_START in out and SUPPORT_END in out:
        sp = re.compile(re.escape(SUPPORT_START) + r".*?" + re.escape(SUPPORT_END), re.S)
        out = sp.sub(lambda _m: f"{SUPPORT_START}{alerts_html}{support}{SUPPORT_END}", out, count=1)
    if ALERTS_CTA_START in out and ALERTS_CTA_END in out:
        cp = re.compile(re.escape(ALERTS_CTA_START) + r".*?" + re.escape(ALERTS_CTA_END), re.S)
        out = cp.sub(lambda _m: f"{ALERTS_CTA_START}{alerts_cta_html('hub')}{ALERTS_CTA_END}", out, count=1)
    if out != src:
        return write_text(INDEX_FILE, out)
    return False


def build() -> int:
    try:
        data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"[pages] cannot read data.json ({type(exc).__name__}); aborting")
        return 1
    deals = active_deals(data)
    if not deals:
        print("[pages] no usable deals in data.json; keeping existing pages")
        return 1
    updated_at = str(data.get("generated_at") or dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"))
    base = site_slash()

    # Per-deal pages
    active_slugs = set()
    for deal in deals:
        slug = slug_for(deal)
        active_slugs.add(slug)
        if write_text(deal_path(slug), render_deal_page(deal, slug, updated_at)):
            print(f"[pages] wrote deal/{slug}/index.html ({str(deal.get('title'))[:60]})")

    # Remove generated deal pages that are no longer active (only 16-hex ids).
    if DEAL_DIR.exists():
        for child in sorted(DEAL_DIR.iterdir()):
            if child.is_dir() and ID_RE.fullmatch(child.name) and child.name not in active_slugs:
                shutil.rmtree(child, ignore_errors=True)
                print(f"[pages] pruned inactive deal/{child.name}/")

    # Trust pages
    for slug, text in trust_pages().items():
        if write_text(ROOT / slug / "index.html", text):
            print(f"[pages] wrote {slug}/index.html")

    # Feed + llms
    feed = build_feed(deals, updated_at)
    if write_text(FEED_FILE, json.dumps(feed, ensure_ascii=False, indent=2) + "\n"):
        print(f"[pages] wrote feed.json ({len(feed['deals'])} deal(s))")
    llms = build_llms_txt(deals, updated_at, float(data.get("total_savings") or 0), int(data.get("savings_count") or 0))
    if write_text(LLMS_FILE, llms):
        print("[pages] wrote llms.txt")

    # robots + sitemap
    write_text(ROBOTS_FILE, f"User-agent: *\nAllow: /\n\nSitemap: {base}sitemap.xml\n")
    today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    urls = [base] + [f"{base}{p}/" for p in ("privacy", "disclosure", "contact")]
    urls += [deal_url(slug_for(d)) for d in deals]
    entries = "\n".join(f'  <url><loc>{esc(u)}</loc><lastmod>{today}</lastmod></url>' for u in urls)
    sitemap = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{entries}\n</urlset>\n"
    )
    if write_text(SITEMAP_FILE, sitemap):
        print("[pages] wrote sitemap.xml")

    if sync_index(deals):
        print("[pages] synced index.html head")
    print(f"[pages] base={base} deals={len(deals)}")
    return 0


def check() -> int:
    problems: list[str] = []
    base = site_slash()
    try:
        data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"[check] data.json unreadable ({type(exc).__name__})")
        return 1
    deals = active_deals(data)
    if not deals:
        problems.append("data.json has no usable deals")

    try:
        feed = json.loads(FEED_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        problems.append(f"feed.json missing or invalid ({type(exc).__name__})")
        feed = {}
    feed_deals = feed.get("deals") if isinstance(feed, dict) else None
    if not isinstance(feed_deals, list):
        problems.append("feed.json deals is not a list")
        feed_deals = []
    if isinstance(feed, dict):
        if not str(feed.get("url") or "").startswith(base):
            problems.append("feed.json url does not use configured base")
        if feed.get("name") != BRAND:
            problems.append("feed.json name mismatch")
    if {str(d.get("id")) for d in feed_deals} != {str(d.get("id")) for d in deals}:
        problems.append("feed.json deals do not match active deals")

    for deal in deals:
        slug = slug_for(deal)
        page = deal_path(slug)
        if not page.exists():
            problems.append(f"missing deal page for {slug}")
            continue
        text = page.read_text(encoding="utf-8")
        if deal_url(slug) not in text:
            problems.append(f"deal page {slug} missing canonical URL")
        if "data-track" not in text:
            problems.append(f"deal page {slug} missing tracking hook")

    for slug in ("privacy", "disclosure", "contact"):
        if not (ROOT / slug / "index.html").exists():
            problems.append(f"missing trust page {slug}/index.html")

    try:
        llms = LLMS_FILE.read_text(encoding="utf-8")
        if f"{base}feed.json" not in llms:
            problems.append("llms.txt does not reference configured base feed.json")
    except OSError:
        problems.append("missing llms.txt")

    try:
        idx = INDEX_FILE.read_text(encoding="utf-8")
        if HEAD_START not in idx or HEAD_END not in idx:
            problems.append("index.html missing SITE_HEAD markers")
        if f'<link rel="canonical" href="{esc(base)}">' not in idx:
            problems.append("index.html canonical does not use configured base")
        if "ItemList" not in idx:
            problems.append("index.html missing JSON-LD ItemList")
    except OSError:
        problems.append("missing index.html")

    try:
        robots = ROBOTS_FILE.read_text(encoding="utf-8")
        if f"{base}sitemap.xml" not in robots:
            problems.append("robots.txt does not reference configured sitemap")
    except OSError:
        problems.append("missing robots.txt")

    try:
        sitemap = SITEMAP_FILE.read_text(encoding="utf-8")
        if f"<loc>{esc(base)}</loc>" not in sitemap:
            problems.append("sitemap.xml missing home URL")
    except OSError:
        problems.append("missing sitemap.xml")

    if problems:
        for p in problems:
            print(f"[check] FAIL: {p}")
        return 1
    print(f"[check] OK: base={base} deals={len(deals)} feed={len(feed_deals)}")
    return 0


if __name__ == "__main__":
    if "--check" in sys.argv[1:]:
        sys.exit(check())
    sys.exit(build())
