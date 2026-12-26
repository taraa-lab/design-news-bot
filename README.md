# 🎨 Industrial Design News Bot

Fully automated daily digest of industrial design news — collected, deduplicated, AI-summarized, and delivered to Telegram every morning at 08:00 Tehran time.

> **Independence note (v2):** production runs on **GitHub Actions + Cloudflare Worker + Google Sheets** and does **not** depend on Muse, on any Muse account, or on any Muse scheduled job. Muse (or Claude, or any other assistant) is only a development helper: it edits this code, it never runs the daily bot. If a Muse account is banned or deleted, the bot keeps running exactly as before.

---

## Architecture (v2)

```
RSS Feeds (15) ─┐
Web Scrape      ├──▶ Collector ──▶ Dedup ──▶ Rank top 40 ──▶ AI Enrich ──▶ Cache (JSON)
Google News (7) ┘                                                              │
                                                              ┌────────────────┘
                                                              ▼
                                              Send shards (4 parallel jobs)
                                              each: cache -> personal digest
                                              -> Telegram (5 workers, throttled)
                                                              │
Cloudflare Worker ── /start, /news, /competitions, /submit ───┘
(users & interests in Google Sheets; blocked users in data/blocked_users.json)
                        ↑
                GitHub Actions cron (04:30 UTC = 08:00 Tehran)
```

### Why v2 is different

The v1 pipeline tried to enrich **all** ~118 deduplicated articles in one
30-minute job, then sent to users one by one. On 2026-12-24 that took
~25 minutes, the free Gemini tier rate-limited repeatedly, and the last
28 articles were sent unenriched. At 300 users the send step alone would
have exceeded the job timeout.

v2 fixes that in three places:

1. **Rank before enriching.** After dedup, articles are scored (competitions
   and awards first, then high-signal keywords, recency, and source
   diversity — no single source can take more than `max(5, N//5)` slots)
   and only the top `MAX_ENRICH_ARTICLES` (default **40**) are enriched.
   The other articles are **dropped from that day's digest** — they are not
   sent title-only. A 40-item digest is readable; a 118-item one is not, and
   title-only items would still cost Telegram messages without a summary to
   judge them by. The drop is observable in the run log
   (`collected / deduped / ranked_top / dropped`).
2. **Collect and send are split.** `main.py --mode collect` does
   collect → dedup → rank → enrich → cache. `send_batch.py` (or
   `main.py --mode send`) only reads the cache and sends one shard of
   users (`USER_SHARD_INDEX` / `USER_SHARD_COUNT`, or `USER_OFFSET` /
   `USER_LIMIT`). The workflow runs collect once, then **4 parallel send
   shards**, each with its own 15-minute timeout. A failed shard can be
   re-run without re-enriching anything.
3. **The sender is rate-limit aware.** 5 parallel workers, ~1 msg/sec per
   chat, a global gap of ~0.15s (≈7 msg/sec, well under Telegram's ~30/sec
   bulk limit), Telegram `429` responses are retried up to 3 times
   honouring `parameters.retry_after`, and `403 bot was blocked by the
   user` marks the user blocked: they are skipped on later runs and
   recorded in `data/blocked_users.json` (merged across shards by the
   `finalize` job). If AI enrichment fails for an item, the original
   title/summary are kept — an item is never sent blank.

**Competitions section = open calls only.** The 🏆 مسابقات طراحی button
shows only actionable calls — فراخوان / registration open / deadline —
never winners, results or ceremonies (those stay in the daily digest).
Each collect run accumulates the day's open calls into
`data/open_calls.json` (per language, deduped by URL, capped at 50), so a
call announced days ago stays visible until its parsed deadline passes,
or 30 days from first seen when no deadline can be parsed. The Worker
reads that file first and merges in today's cache, sorted by soonest
deadline.

**Call for Papers section = open CFPs only.** The 📝 فراخوان مقالات
button (and `/papers`) works the same way, for conferences and journals /
special issues: only actionable calls for papers with an open submission
window, in `data/cfp.json` (per language, deduped by URL, capped at 50,
30-day TTL, soonest deadline first), with a کنفرانس‌ها / مجلات و
ویژه‌نامه‌ها / همه submenu. Seeded 2026-12-27 with reputable calls only
(DRS Learn X Design 2027, Cumulus Glasgow 2027 PhD Network, ICED27
workshops, ICSMIDIP 2027, ASME IDETC/CIE 2027, The Design Journal
special issue "Design Leadership"); low-credibility commercial
conferences are deliberately excluded. The MDPI Designs special-issues
page lists many calls with different deadlines, so it is not seeded as
a single item — check it directly for current special issues.

### What it can handle now (estimate)

| | v1 (measured) | v2 (estimated) |
|---|---|---|
| Articles enriched / day | 118 (25 min, 28 unenriched) | 40 (4 batches, ~3–7 min) |
| Users | 8 | ~300 in the daily window |
| Send, 300 users | ~25–45 min sequential, over the 30-min timeout | ~1–2 min per 75-user shard, 4 shards in parallel |
| Blocked user | retried every day, 403 spam in the log | recorded once, skipped afterwards |
| Telegram 429 | logged and dropped | retried with `retry_after` |

These are estimates from a mocked dry-run (300 fake users, mocked
Telegram, 900 calls in 0.06s with throttling disabled) plus the measured
v1 timings — not a live load test. Real Telegram latency (~0.2–0.5s per
message) is the dominant cost in sending, and the per-chat 1/sec throttle
is the binding constraint per user.

### Known next limits (beyond ~300–500 users)

- **Google Sheets as the user DB.** Fine for a few hundred rows read once
  per job, but concurrent `/start` writes from the Worker can race, and
  there is no index. Beyond ~500–1,000 users, move users to a real DB
  (Cloudflare D1 / Supabase Postgres) — the Sheets schema is the only
  thing that would need a migration.
- **GitHub Actions minutes.** Collect (~5–10 min) + 4 send shards (~2 min
  each) is ~15 min/day, ~450 min/month — inside the 2,000 free minutes,
  but `/news` on-demand dispatches (`send-personal-news.yml`) each spin
  up a runner, so a burst of on-demand requests is the first thing to
  watch.
- **Free-tier AI.** Gemini free tier is still the bottleneck for
  enrichment quality; the cap (40) is what makes it survivable. A paid
  Claude Haiku key removes it entirely (see cost table).
- **Broadcasts** (`broadcast.py`) still send sequentially; use it only
  for occasional admin messages, not for the daily digest.

---

## Folder Structure

```
design-news-bot/
├── .github/
│   └── workflows/
│       ├── daily-news.yml        ← cron 04:30 UTC; collect -> 4 send shards -> finalize
│       ├── send-personal-news.yml← on-demand /news for one user (cache first)
│       └── broadcast.yml         ← admin broadcast (manual)
├── src/
│   ├── sources.py                ← ✏️  EDIT THIS to add/remove sources
│   ├── collector.py              ← RSS parser + web scraper
│   ├── dedup.py                  ← Duplicate removal (URL + title similarity)
│   ├── ranking.py                ← v2: rank + top-N cap + ensure_usable()
│   ├── summarizer.py             ← Claude / Gemini / OpenRouter AI enrichment
│   ├── report.py                 ← Markdown report builder
│   ├── sender.py                 ← v2: parallel sender, 429 retry, blocked users, sharding
│   ├── send_batch.py             ← v2: send one user shard from cache
│   ├── send_one.py               ← send to one user (cache first; ranked cap applied)
│   ├── main.py                   ← v2: --mode collect | send | all
│   ├── sheets.py                 ← Google Sheets user DB (schema unchanged)
│   ├── cache.py                  ← data/cache_{fa,en}.json
│   ├── open_call.py              ← open call vs winners/results classifier
│   ├── open_calls.py             ← persistent open-calls list (data/open_calls.json)
│   └── manual.py                 ← admin-curated news (data/manual_news.json)
├── scripts/
│   └── merge_blocked.py          ← merge blocked-user lists from send shards
├── tests/
│   └── test_v2.py                ← mocked tests (no real Telegram/Google/AI calls)
├── worker/
│   └── worker.js                 ← Cloudflare Worker: /start, /news, competitions, submissions
├── dashboard/
│   └── index.html                ← admin dashboard
├── data/
│   ├── sources.json              ← source list (overrides src/sources.py)
│   ├── cache_{fa,en}.json        ← daily enriched cache (committed by the collect job)
│   ├── open_calls.json           ← accumulated open competition/award calls (see below)
│   └── blocked_users.json        ← v2: users who blocked the bot (auto-maintained)
├── reports/                      ← Generated .md files (auto-created)
├── logs/                         ← Run logs (auto-created)
├── requirements.txt
└── README.md
```

---

## Prerequisites

| Requirement | How to get | Cost |
|---|---|---|
| GitHub account | github.com | Free |
| Gemini API key (free tier) | Google AI Studio | $0 (rate-limited; the 40-item cap is what makes it work) |
| **OR** Anthropic API key | console.anthropic.com | ~$0.01–0.10/day |
| **OR** OpenRouter key | openrouter.ai | Free tier available |
| Telegram Bot token | @BotFather on Telegram | Free |
| Google service-account credentials + Sheet ID | Google Cloud Console | Free |
| Cloudflare account (Worker) | dash.cloudflare.com | Free tier |

> Delivery is **Telegram only**. The old README mentioned Gmail; there is
> no Gmail/SMTP code in this repo, so the Gmail steps were removed rather
> than documented as if they worked.

### API Cost Estimate (v2, 40 articles/day)

With **Claude Haiku**:
- ~40 articles/day ÷ 12/batch ≈ 4 API calls
- **Cost: ~$0.001–0.005 per day** (less than $0.15/month)

With **Gemini free tier**:
- **Cost: $0**, 4 batches of 10 — the cap keeps it inside the free quota
  on most days; on a bad day some items fall back to keyword categories
  instead of failing the whole run.

---

## Installation

### Step 1 — Fork & Clone

```bash
git clone https://github.com/YOUR_USERNAME/design-news-bot.git
cd design-news-bot
```

### Step 2 — Set GitHub Secrets

Repo → **Settings → Secrets and variables → Actions → New repository secret**:

```
ANTHROPIC_API_KEY      = sk-ant-...        (optional; first provider if set)
GEMINI_API_KEY         = AIza...           (optional; used if no Claude key)
OPENROUTER_API_KEY     = sk-or-...         (optional; fallback provider)
TELEGRAM_BOT_TOKEN     = 123456:ABC-DEF... (from @BotFather)
GOOGLE_CREDENTIALS_JSON= {...}             (service-account JSON, whole file as one secret)
GOOGLE_SHEET_ID        = 1AbC...           (the users spreadsheet)
```

No other secrets are needed for the daily job. The send shards need only
`TELEGRAM_BOT_TOKEN`, `GOOGLE_CREDENTIALS_JSON` and `GOOGLE_SHEET_ID` —
no AI keys.

### Step 3 — Get Telegram Credentials

1. Open Telegram → `@BotFather` → `/newbot` → copy the token.
2. **Add the bot as an administrator of the `@WIDD_Iran` channel.**
   Using the bot requires channel membership (`REQUIRED_CHANNEL` in
   `worker/wrangler.toml`, default `@WIDD_Iran`): `/start`, `/news`,
   `/competitions` and news submissions first check membership via
   Telegram `getChatMember`, and non-members get a join prompt with a
   «✅ عضو شدم، بررسی کن» button. Telegram only answers that check
   reliably when the bot is a channel admin — admin permissions can
   be minimal, the bot does not need to post. If the check errors
   (e.g. bot not yet channel admin), the gate **fails open** and lets
   the user through, so nobody is locked out; only a definitive
   left/kicked answer blocks. Note the daily digest (Python sender)
   does not re-check membership for already-registered users.

### Step 4 — Google Sheet

Create a spreadsheet with a sheet named `users` and header
`chat_id | name | lang | interests | created_at | updated_at`.
Share it with the service-account email (Editor). The Cloudflare Worker
and the bot both read/write this sheet; its schema is unchanged in v2.

### Step 5 — Cloudflare Worker

```bash
cd worker
npx wrangler secret put TELEGRAM_BOT_TOKEN
npx wrangler secret put GOOGLE_CREDENTIALS_JSON
npx wrangler secret put GOOGLE_SHEET_ID
npx wrangler secret put GH_PAT_FOR_WORKER   # GitHub PAT, repo + workflow scope
npx wrangler secret put WEBHOOK_SECRET
npx wrangler deploy
```

Then set the Telegram webhook with the secret token (see
`worker/wrangler.toml`). The Worker handles `/start`, `/news`,
competitions and audience submissions; it never does AI enrichment
itself — `/news` triggers the `send-personal-news` workflow, which
reads the cache.

### Step 6 — Test Locally (optional, dummy values only for the dry-run)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Mocked tests — no real Telegram / Google / AI calls:
python tests/test_v2.py

# Collect only (needs real AI + Sheets secrets):
cd src
python main.py --mode collect

# Send one shard from the cache (needs real Telegram + Sheets secrets):
python send_batch.py --shard-index 0 --shard-count 4
```

### Step 7 — Enable GitHub Actions

1. Push to GitHub.
2. **Actions** tab → enable workflows if prompted.
3. **Daily Design News Bot** → **Run workflow** to test manually
   (use `skip_send: true` first to refresh the cache without messaging
   users, then run again normally).

The bot now runs automatically at **08:00 Tehran time** every day.

---

## Customize Sources

Edit `data/sources.json` (or `src/sources.py` — the JSON file overrides it):

```json
{
  "rss": [
    {"name": "My New Source", "url": "https://example.com/feed.xml", "enabled": true}
  ],
  "google_news": ["industrial design when:2d"]
}
```

---

## Environment Variables Reference

| Variable | Required | Default | Description |
|---|---|---|---|
| `ANTHROPIC_API_KEY` | One of the three AI keys | — | Claude provider (tried first) |
| `GEMINI_API_KEY` | One of the three AI keys | — | Gemini provider |
| `OPENROUTER_API_KEY` | One of the three AI keys | — | OpenRouter fallback provider |
| `TELEGRAM_BOT_TOKEN` | Yes | — | Telegram bot token |
| `GOOGLE_CREDENTIALS_JSON` | Yes | — | Service-account JSON for Sheets |
| `GOOGLE_SHEET_ID` | Yes | — | Users spreadsheet ID |
| `MAX_ENRICH_ARTICLES` | No | `40` | Top-N articles enriched per day (see ranking) |
| `USER_SHARD_INDEX` | No | `0` | Which shard this send job handles |
| `USER_SHARD_COUNT` | No | `1` | Total send shards (workflow uses 4) |
| `USER_OFFSET` / `USER_LIMIT` | No | — | Alternative to sharding: send a slice of users |
| `SEND_WORKERS` | No | `5` | Parallel sender threads per shard |
| `SEND_PER_CHAT_INTERVAL` | No | `1.0` | Min seconds between messages to the same chat |
| `SEND_GLOBAL_INTERVAL` | No | `0.15` | Min seconds between any two sends (≈7 msg/sec) |
| `BLOCKED_USERS_PATH` | No | `data/blocked_users.json` | Where blocked users are recorded |
| `SKIP_SEND` | No | `false` | `true` = refresh cache only, don't message users |

## Cron Schedule

```yaml
# .github/workflows/daily-news.yml
- cron: "30 4 * * *"   # 04:30 UTC = 08:00 Tehran (UTC+3:30)
```

To change the time, use [crontab.guru](https://crontab.guru).

---

## Cost Summary

| Service | Cost |
|---|---|
| GitHub Actions | Free (2,000 min/month; daily run ≈ 450 min/month) |
| Claude Haiku API | ~$0.05–1.50/month |
| Gemini free tier | $0 |
| OpenRouter free tier | $0 |
| Telegram Bot API | $0 |
| Cloudflare Worker | $0 (free tier) |
| Google Sheets API | $0 |
| **Total** | **$0–1.50/month** |

---

## Run Summary / Observability

Every run ends with a one-line summary in the Actions log:

```
RUN SUMMARY: {'collected': 136, 'deduped': 118, 'ranked_top': 40, 'dropped': 78,
  'enriched_fa': 40, 'enrich_failed_fa': 3, ...}
SEND SUMMARY: attempted=300 sent=298 failed=1 blocked=1 skipped_blocked=0
```

`data/last_run_output.txt` is committed after every collect run for
debugging. If `enrich_failed_*` is high, check the AI provider's
rate limits; the run still completes and sends the digest with the
original titles/summaries for the failed items.

## Troubleshooting

**No articles collected:**
- Check Actions logs (`Actions` tab → latest run → `collect`)
- Some RSS feeds may block GitHub Actions IPs; the scraper has a fallback

**Telegram not receiving messages:**
- Confirm the user started the bot (`/start` first)
- Check `data/blocked_users.json` — blocked users are skipped by design.
  If a user unblocks the bot and `/start`s again, remove their id from
  that file (and commit it) to retry them; re-registering alone does not
  clear the blocked list, because the file is the source of truth for
  skipping.

**Telegram 429 errors:**
- Expected in bursts; the sender now honours `retry_after` and retries
  up to 3 times. Persistent 429s mean the send shards need a larger
  `SEND_GLOBAL_INTERVAL` or fewer `SEND_WORKERS`.

**AI enrichment failing:**
- Check the provider key in Secrets; the bot falls back to keyword-based
  categorization and keeps the original title/summary automatically
- Lower `MAX_ENRICH_ARTICLES` (e.g. to 25) if the free tier keeps
  rate-limiting

**A send shard failed:**
- Re-run just that shard from the Actions tab (or
  `python send_batch.py --shard-index N --shard-count 4` locally) —
  it reads the already-committed cache, no re-enrichment needed.

---

## Future Improvements

- Move users from Google Sheets to Cloudflare D1 / Supabase (see
  "Known next limits")
- Parallelise `broadcast.py` the same way as the daily sender
- Weekly summary email with charts (matplotlib)
- Web dashboard (GitHub Pages) showing article trends
- Slack / Discord webhook delivery
- Sentiment analysis per category
- Save to Notion or Airtable database
