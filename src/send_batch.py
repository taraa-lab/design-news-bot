"""
send_batch.py (v2) — send one shard of the daily digest from the cache.

Separated from collection/enrichment so the daily job can be split:
  1. collect job:  main.py --mode collect   (RSS -> dedup -> rank -> enrich -> cache)
  2. send jobs:    send_batch.py --shard-index N --shard-count 4  (parallel matrix)

Reads data/cache_fa.json (+ cache_en.json if present) — no AI calls, no
re-collection — so a send shard is fast and cheap, and a failed shard can
be re-run on its own without re-enriching anything.

Usage:
  cd src
  TELEGRAM_BOT_TOKEN=dummy GOOGLE_CREDENTIALS_JSON=... GOOGLE_SHEET_ID=... \
      python send_batch.py --shard-index 0 --shard-count 4
  # or OFFSET/LIMIT instead of sharding:
  python send_batch.py --offset 0 --limit 100

Exit code: 0 if the cache was loaded (even if some users failed — see the
SEND SUMMARY log for per-user counts); 1 if no usable cache was found.
"""
import argparse
import logging
import os
import sys

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("send_batch")

from cache import load_cache
from manual import load_manual_articles
from sender import send_to_all_users
from sheets import SheetsDB


def _load_articles(lang):
    articles, is_fresh = load_cache(lang)
    if articles:
        if not is_fresh:
            logger.warning("Cache %s is stale, sending it anyway (better than nothing)", lang)
        return articles or []
    return []


def main(argv=None):
    p = argparse.ArgumentParser(description="Send one shard of the daily digest from cache")
    p.add_argument("--shard-index", type=int, default=None)
    p.add_argument("--shard-count", type=int, default=None)
    p.add_argument("--offset", type=int, default=None)
    p.add_argument("--limit", type=int, default=None)
    args = p.parse_args(argv)

    shard_index = args.shard_index if args.shard_index is not None else int(
        os.environ.get("USER_SHARD_INDEX", "0") or 0)
    shard_count = args.shard_count if args.shard_count is not None else int(
        os.environ.get("USER_SHARD_COUNT", "1") or 1)
    offset = args.offset if args.offset is not None else (
        int(os.environ["USER_OFFSET"]) if os.environ.get("USER_OFFSET") else None)
    limit = args.limit if args.limit is not None else (
        int(os.environ["USER_LIMIT"]) if os.environ.get("USER_LIMIT") else None)

    articles_fa = _load_articles("fa")
    articles_en = _load_articles("en")
    if not articles_fa and not articles_en:
        logger.error("No cache found (data/cache_fa.json / cache_en.json). "
                     "Run main.py --mode collect first.")
        return 1
    articles_fa = articles_fa + load_manual_articles("fa")
    articles_en = articles_en + load_manual_articles("en")

    users = SheetsDB().get_all_users()
    logger.info("Send shard %d/%d (offset=%s limit=%s): %d users in sheet, "
                "%d fa + %d en articles in cache",
                shard_index, shard_count, offset, limit, len(users),
                len(articles_fa), len(articles_en))
    stats = send_to_all_users(articles_fa, articles_en, users=users,
                              shard_index=shard_index, shard_count=shard_count,
                              offset=offset, limit=limit)
    logger.info("SEND_BATCH DONE: %s", stats)
    return 0


if __name__ == "__main__":
    sys.exit(main())
