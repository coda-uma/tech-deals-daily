# Deal Signal — Daily PC Deals

Static PC-deals roundup site: RAM, GPUs, CPUs, SSDs, monitors, and prebuilt PCs/laptops. Deals come from public RSS feeds (Slickdeals), get filtered/classified by category, enriched with thumbnail + estimated savings, and published to GitHub Pages. A GitHub Actions workflow refreshes the data and rebuilds the site every 6 hours. Visitors see every PC/laptop deal; the personal PC upgrade filter is shown only in the owner's browser (see below).

- Live site (default): https://coda-uma.github.io/tech-deals-daily/
- Repo: https://github.com/coda-uma/tech-deals-daily

## Run locally

Requires Python 3.10+ (Windows: use `py -3.12`, not `python`).

```powershell
py -3.12 fetch_deals.py      # fetch feeds, update data.json + daily roundup
py -3.12 build_pages.py      # build deal pages, feed.json, llms.txt, sitemap, trust pages
py -3.12 build_pages.py --check
py -3.12 -m http.server 8765 --bind 127.0.0.1
# open http://localhost:8765/            (public visitor view)
# open http://localhost:8765/?owner=1    (personal PC filter view)
```

The home page fetches `data.json` with caching disabled, so re-running `fetch_deals.py` and refreshing shows new deals.

## Files

| Path | Purpose |
| --- | --- |
| `fetch_deals.py` | Fetch feeds + classify + dedupe + personal PC upgrade scoring + atomic writes. |
| `build_pages.py` | Generate `deal/<id>/`, trust pages, `feed.json`, `llms.txt`, `sitemap.xml`, `robots.txt`; sync `index.html` head (canonical/OG/JSON-LD/GoatCounter). Supports `--check`. |
| `config.json` | Personal build baseline + PC upgrade filter thresholds (used only in owner view). |
| `index.html` | Hub UI: Deal Heat ranking (large #1 lead + top-10 featured cards with Open deal CTAs + compact ranked grid), Today / All 72h, search, category chips, owner-only personal PC filter, click tracking hook. |
| `data.json` | Latest snapshot used by `index.html`; `deals` is the public list, `filtered_pcs` feeds the owner-only filter. Backups live in `data/`. |
| `deals/YYYY-MM-DD.md` | Daily Markdown roundup, new-today deals grouped by category. |
| `deal/<id>/index.html` | Generated per-deal landing pages (active deals only). |
| `privacy/`, `disclosure/`, `contact/` | Generated trust pages. |
| `feed.json`, `llms.txt` | Machine-readable feed and answer-engine summary. |
| `sitemap.xml`, `robots.txt`, `.nojekyll` | GitHub Pages SEO/static files. |
| `data/seen.json`, `data/price_history.json` | First-seen dedupe index and 60-day price history. |
| `publish_alerts.py` | Posts new qualifying deals to Telegram and/or Discord (once per deal; state in `data/alerts_sent.json`). |
| `data/alerts_sent.json` | Delivery ledger for alert posts (auto-created after the first successful post). |
| `.env.example` | Public build variables (copy to `.env` for local runs or set as repo Variables). |
| `.github/workflows/refresh.yml` | 6-hour scheduled refresh + commit of data and generated pages. |

## How it works

1. **Fetch** all RSS feeds in `FEEDS` concurrently. Every request is guarded (`timeout=15`, all exceptions non-fatal, response capped at 2 MB).
2. **Classify** each title with `categorize()` (first match wins): monitor -> PCs/laptops -> bundles -> GPU -> RAM kit -> storage -> CPU/mobo/PSU/cooling -> monitor by panel/size wording. Excluded/unmatched titles are dropped.
3. **Enrich** each deal: RSS thumbnail, discount string, estimated savings vs tracked average / stated list price / implied regular price. Writes are validated first, previous snapshots backed up, then replaced atomically.
4. **Personal PC upgrade scoring**: `pcs` deals are scored against the build in `config.json` at a don't-skip price. Every PC stays in the public `deals` list; rejected ones are copied to `filtered_pcs` with a reason so the hub can hide them only in the owner's personal view.
5. **Build pages**: `build_pages.py` reads `data.json`, writes one page per live deal, trust pages, `feed.json`, `llms.txt`, sitemap/robots, and injects into `index.html` between `<!-- SITE_HEAD_START -->` and `<!-- SITE_HEAD_END -->`: canonical, OG/Twitter meta, JSON-LD `ItemList`, and optional GoatCounter script. Inactive generated deal folders (16-hex ids) are pruned.
6. **Rank on the hub**: `index.html` computes a client-side **Deal Heat** score for every deal (estimated savings, standout specs like OLED/4K/X3D, price-to-spec value, and freshness). The #1 deal gets the large lead card; #2–#10 get featured cards with the green **Open deal** button, details link, and savings pill (the featured count grows to the top 10% once more than 100 deals are visible). The rest use compact cards in descending order. Category/search filters keep the same ranking and treatment.
7. **Track clicks**: `page_view`, `internal_click`, `outbound_click`, `affiliate_click`, `support_click` events with deal id/category/UTM props; events stay in `localStorage` key `ds_clicks_v1` (last 50), and are sent to GoatCounter when configured. On click, non-Amazon outbound links get `utm_source=dealsignal` (plus medium/campaign/content).

### Personal PC filter (owner only)

Open the site once with `?owner=1` (for example `https://coda-uma.github.io/tech-deals-daily/?owner=1`). The hub:

- sets a `ds_owner_v1` flag in that browser's `localStorage` and strips `?owner` from the address bar,
- hides PCs listed in `filtered_pcs`, shows the "PCs & laptops are auto-filtered…" note, the personal PC-filter stat, and the filtered PCs section,
- shows a **Personal filter: on** pill in the header; click it to turn the personal view off.

Visitors without the flag see all PCs in the normal ranked list, no personal build note, no filtered section, and a **Top Deal Heat** stat instead of the PC filter stat. Use `?owner=0` to remove the flag. This is a display personalization for a static site, not a login or a way to keep `data.json` private.

## Deploy (GitHub Pages)

1. Create the repo `coda-uma/tech-deals-daily` (public) and push `main`.
2. Repo **Settings → Pages**: Source = **Deploy from a branch**, Branch = **main**, folder = **/ (root)**. Save.
3. Wait for the first Pages build; the site is live at `https://coda-uma.github.io/tech-deals-daily/`.
4. Actions run automatically every 6 hours (`0 */6 * * *`) and can be triggered manually via **Actions → Refresh Deal Signal data → Run workflow**.
5. Optional custom domain: add it in **Settings → Pages → Custom domain** (GitHub writes `CNAME`), then set the repo Variable `DEALSIGNAL_BASE_URL=https://your-domain` so canonical/feed/sitemap links use it.

### Optional repo Variables

Set under **Settings → Secrets and variables → Actions → Variables** (all public values, never secrets):

| Variable | Effect |
| --- | --- |
| `DEALSIGNAL_BASE_URL` | Canonical site URL for meta tags, feed, sitemap, deal pages. Defaults to the GitHub Pages URL. |
| `DEALSIGNAL_GOATCOUNTER` | GoatCounter site code (e.g. `dealsignal`); injects cookieless aggregate analytics into hub + deal pages. |
| `SUPPORT_URL` / `SUPPORT_LABEL` | Optional support/tip-jar link in footers (tracks `support_click`). |
| `ALERTS_URL` / `ALERTS_LABEL` | Optional alert-channel link (e.g. a Telegram or Discord invite URL): adds a prominent "Get instant deal alerts" banner to the hub + deal pages and a footer link. |

### Alert channels (optional, repo Secrets)

`publish_alerts.py` runs after each 6-hour refresh and posts newly seen deals that are worth flagging: every kept PC/laptop deal (already upgrade-filtered), plus any deal with estimated savings >= $15 or >= 10%. Each deal posts once (state: `data/alerts_sent.json`); at most 4 per run. If no channel is configured the step exits cleanly.

| Secret | What it is |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | Bot token from @BotFather. |
| `TELEGRAM_CHAT_ID` | Target channel/group id (e.g. `-1001234567890`). Add the bot as a channel admin. |
| `DISCORD_WEBHOOK_URL` | Channel webhook URL (Server Settings -> Integrations -> Webhooks). |

Optional tuning (repo Variables): `ALERTS_MIN_SAVINGS` (default 15), `ALERTS_MIN_PCT` (default 10), `ALERTS_MAX_PER_RUN` (default 4). Dry-run locally with `py -3.12 publish_alerts.py --dry-run`.

## Data sources and limits

- MVP uses Slickdeals public RSS feeds (multiple hardware queries) — no hardcoded secrets, no direct scraping.
- Community deal posts link to a deal thread; the retailer page linked from the post is the final word on price and availability. Savings figures are estimates and labeled as such on the site.
- Future upgrade path: retailer affiliate feeds (Impact/Rakuten/Awin) once approved, keeping the same `data.json` schema so `build_pages.py` needs no changes.
