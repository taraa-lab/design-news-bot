"""
main.py (v2) — Daily orchestrator, split into two independently runnable modes.

  python main.py --mode collect   collect -> dedup -> rank (top N) -> enrich
                                  (fa+en) -> cache -> report. No sending.
  python main.py --mode send      load cache -> send one shard (see send_batch.py).
  python main.py --mode all       collect, then send (old behaviour, kept for
                                  local runs and workflow_dispatch testing).

Production (GitHub Actions, .github/workflows/daily-news.yml) runs `collect`
once, then 4 parallel `send` shards. That keeps each job well inside its
timeout at ~300 users, and a failed send shard can be re-run without
re-enriching anything. Nothing here depends on Muse: production runs on
GitHub Actions + Cloudflare Worker + Google Sheets.

Run summary (logged at the end of every mode):
  RUN SUMMARY: collected=… deduped=… ranked_top=… dropped=… enriched_fa=…
  enrich_failed_fa=… users_attempted=… sent=… failed=… blocked=…
"""
import argparse
import logging
import sys
import os
import copy
from datetime import datetime, timezone, timedelta

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOGS_DIR = os.path.join(BASE_DIR, "logs")
REPORTS_DIR = os.path.join(BASE_DIR, "reports")
os.makedirs(LOGS_DIR, exist_ok=True)
os.makedirs(REPORTS_DIR, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(os.path.join(LOGS_DIR, f"run-{datetime.now().strftime('%Y%m%d')}.log"), encoding="utf-8"),
    ],
)
logger = logging.getLogger("main")

from collector import collect_all
from dedup import deduplicate
from ranking import rank_articles, get_max_enrich_articles
from summarizer import enrich_articles, get_last_enrich_stats
from report import build_markdown, save_report
from sender import send_to_all_users
from sheets import SheetsDB
from cache import save_cache, load_cache
from manual import load_manual_articles
from open_calls import update_open_calls
from cfp import update_cfp
from general import update_general


def _env_shard():
    return (int(os.environ.get("USER_SHARD_INDEX", "0") or 0),
            int(os.environ.get("USER_SHARD_COUNT", "1") or 1))


def collect() -> dict:
    """Collect -> dedup -> rank -> enrich -> cache -> report. Returns summary."""
    summary = {"collected": 0, "deduped": 0, "ranked_top": 0, "dropped": 0,
               "enriched_fa": 0, "enrich_failed_fa": 0,
               "enriched_en": 0, "enrich_failed_en": 0}
    logger.info("=== Design News Bot: collect starting ===")

    logger.info("Step 1/5 — Collecting...")
    articles_raw = collect_all()
    summary["collected"] = len(articles_raw)
    if not articles_raw:
        logger.warning("No articles found")
        return summary

    logger.info("Step 2/5 — Deduplicating...")
    articles_raw = deduplicate(articles_raw)
    summary["deduped"] = len(articles_raw)

    # v2: enrich only the ranked top N (default 40). See ranking.py for why
    # the rest are dropped from the digest instead of sent title-only.
    max_enrich = get_max_enrich_articles()
    top, rest = rank_articles(articles_raw, limit=max_enrich)
    summary["ranked_top"], summary["dropped"] = len(top), len(rest)
    logger.info("Ranked: top %d will be enriched, %d dropped (MAX_ENRICH_ARTICLES=%d)",
                len(top), len(rest), max_enrich)

    users = SheetsDB().get_all_users()
    langs = {(u.get("lang") or "fa") for u in users} | {"fa"}
    logger.info("Registered users: %d | languages needed: %s", len(users), sorted(langs))

    logger.info("Step 3/5 — Enriching (fa)...")
    articles_fa = enrich_articles(copy.deepcopy(top), lang="fa")
    stats = get_last_enrich_stats()
    summary["enriched_fa"], summary["enrich_failed_fa"] = len(articles_fa), stats.get("failed", 0)
    articles_en = []
    if "en" in langs:
        logger.info("Step 4/5 — Enriching (en)...")
        articles_en = enrich_articles(copy.deepcopy(top), lang="en")
        stats = get_last_enrich_stats()
        summary["enriched_en"], summary["enrich_failed_en"] = len(articles_en), stats.get("failed", 0)
    else:
        logger.info("Step 4/5 — No English users: skipping English enrichment (saves AI quota).")

    logger.info("Step 5/5 — Saving cache for instant on-demand responses...")
    save_cache("fa", articles_fa)
    if articles_en:
        save_cache("en", articles_en)

    # Accumulate actionable competition/award calls across days, so the
    # 🏆 section still shows a call announced days ago (see open_calls.py).
    # Runs in collect, so cache-only (skip_send) runs update it too; the
    # collect job commits data/open_calls.json with the cache.
    try:
        new_calls = {"fa": articles_fa}
        if articles_en:
            new_calls["en"] = articles_en
        accumulated = update_open_calls(new_calls)
        summary["open_calls_fa"] = len(accumulated["fa"])
        summary["open_calls_en"] = len(accumulated["en"])
    except Exception as e:  # never fail the daily run over this list
        logger.error("Open-calls update failed (continuing): %s", e)

    # Same for the 📝 فراخوان مقالات section (see cfp.py): accumulate
    # actionable calls for papers across days; the collect job commits
    # data/cfp.json with the cache.
    try:
        new_cfp = {"fa": articles_fa}
        if articles_en:
            new_cfp["en"] = articles_en
        accumulated_cfp = update_cfp(new_cfp)
        summary["cfp_fa"] = len(accumulated_cfp["fa"])
        summary["cfp_en"] = len(accumulated_cfp["en"])
    except Exception as e:  # never fail the daily run over this list
        logger.error("CFP update failed (continuing): %s", e)

    # Same for the 📰 اخبار عمومی tab (see general.py): accumulate
    # general-category news (categories no interest maps to) across
    # days so the tab has a week's worth to browse.
    try:
        new_general = {"fa": articles_fa}
        if articles_en:
            new_general["en"] = articles_en
        accumulated_general = update_general(new_general)
        summary["general_fa"] = len(accumulated_general["fa"])
        summary["general_en"] = len(accumulated_general["en"])
    except Exception as e:  # never fail the daily run over this list
        logger.error("General-news update failed (continuing): %s", e)

    markdown = build_markdown(articles_fa)
    save_report(markdown, output_dir=REPORTS_DIR)
    logger.info("RUN SUMMARY: %s", summary)
    return summary


def send() -> dict:
    """Load the fresh cache and send this shard. Returns send stats."""
    logger.info("=== Design News Bot: send starting ===")
    articles_fa, fresh_fa = load_cache("fa")
    articles_en, fresh_en = load_cache("en")
    if not articles_fa and not articles_en:
        logger.error("No cache found. Run --mode collect first.")
        return {"attempted": 0, "sent": 0, "failed": 0, "blocked": 0,
                "skipped_blocked": 0, "blocked_ids": []}
    if not fresh_fa and articles_fa:
        logger.warning("Cache fa is stale, sending it anyway (better than nothing)")
    articles_fa = list(articles_fa or []) + load_manual_articles("fa")
    articles_en = list(articles_en or []) + load_manual_articles("en")
    shard_index, shard_count = _env_shard()
    logger.info("Sending shard %d/%d", shard_index, shard_count)
    stats = send_to_all_users(articles_fa, articles_en,
                              shard_index=shard_index, shard_count=shard_count)
    logger.info("RUN SUMMARY: %s", stats)
    return stats


def main(argv=None):
    p = argparse.ArgumentParser(description="Design news bot: collect, send, or both")
    p.add_argument("--mode", choices=["collect", "send", "all"], default="all",
                   help="collect: enrich+cache only; send: send cache shard only; "
                        "all: collect then send (legacy single-job behaviour)")
    args = p.parse_args(argv)

    if args.mode == "collect":
        collect()
    elif args.mode == "send":
        send()
    else:
        summary = collect()
        if os.environ.get("SKIP_SEND", "").lower() == "true":
            logger.info("SKIP_SEND=true: cache refreshed, not sending to users.")
        else:
            stats = send()
            summary.update({f"users_{k}": v for k, v in stats.items()
                            if k in ("attempted", "sent", "failed", "blocked", "skipped_blocked")})
        logger.info("RUN SUMMARY: %s", summary)
    logger.info("=== Done. ===")


if __name__ == "__main__":
    main()
