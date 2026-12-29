"""
general.py — persistent list of GENERAL news for the 📰 اخبار عمومی tab.

Tara (2026-12-29): the daily digest only sends news matching each
user's interests, so the 12 article categories no interest maps to
(technology, AI, sustainability, materials, education, events,
business, startups, electronics, medical, packaging, «سایر») reached
nobody. They now have their own tab, like 🏆 مسابقات and 📝 مقالات:
any user can open it and browse them, regardless of interests.

General categories are DERIVED, not hardcoded: every category in
categories.py minus the values of sender.INTEREST_CATEGORIES minus
sender.COMPETITION_CATS (competition/award news lives in the
/competitions open-calls section, never here).

Store: data/general_news.json, accumulated across daily collect runs:

    {"updated_at": iso, "fa": [item, ...], "en": [item, ...]}

Each item is a cache article dict plus first_seen / last_seen (ISO).
Merge rules, applied on every collect run (same pattern as
open_calls.py / cfp.py):
  * only general-category articles enter;
  * dedupe by URL — re-seeing an item updates title/summary/
    importance and last_seen, keeps first_seen;
  * prune after TTL_DAYS (7) from first_seen, or when its publish
    date is older than 7 days — general news goes stale fast;
  * cap MAX_PER_LANG (40) per language, newest first.
"""

import json
import logging
import os
from datetime import datetime, timedelta, timezone

from categories import CATEGORIES_FA, CATEGORIES_EN
from sender import COMPETITION_CATS, INTEREST_CATEGORIES

logger = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GENERAL_PATH = os.path.join(BASE_DIR, "data", "general_news.json")
TTL_DAYS = 7
MAX_PER_LANG = 40
LANGS = ("fa", "en")

# Derived: categories no interest maps to, excluding competition
# categories (they have their own section). «سایر»/Other is included:
# it matches no interest, so it is general news.
_MAPPED = {c for vals in INTEREST_CATEGORIES.values() for c in vals}
GENERAL_CATEGORIES_FA = [c for c in CATEGORIES_FA
                         if c not in _MAPPED and c not in COMPETITION_CATS]
GENERAL_CATEGORIES_EN = [c for c in CATEGORIES_EN
                         if c not in _MAPPED and c not in COMPETITION_CATS]
GENERAL_CATEGORIES = set(GENERAL_CATEGORIES_FA) | set(GENERAL_CATEGORIES_EN)


def is_general_item(article) -> bool:
    """True if this cache article belongs in the general-news tab."""
    if isinstance(article, dict):
        category = article.get("category") or ""
    else:
        category = getattr(article, "category", "") or ""
    return category in GENERAL_CATEGORIES


# ── store ────────────────────────────────────────────────────────────
def _as_dict(article):
    if isinstance(article, dict):
        return dict(article)
    if hasattr(article, "to_dict"):
        return article.to_dict()
    return {k: getattr(article, k, "") for k in
            ("title", "url", "source", "published", "summary", "keywords",
             "category", "importance", "is_open_call", "deadline")}


def _parse_ts(value):
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def _expired(item, now):
    first_seen = _parse_ts(item.get("first_seen")) or now
    if now - first_seen > timedelta(days=TTL_DAYS):
        return True
    published = _parse_ts(item.get("published"))
    if published and now - published > timedelta(days=TTL_DAYS):
        return True
    return False


def _sort_key(item):
    published = _parse_ts(item.get("published"))
    last_seen = _parse_ts(item.get("last_seen")) or published
    imp = {"بالا": 0, "High": 0, "متوسط": 1, "Medium": 1, "پایین": 2, "Low": 2}
    return (imp.get(item.get("importance"), 2),
            -(last_seen.timestamp() if last_seen else 0))


def merge_general(existing, new_by_lang, now=None):
    """Merge today's general news into the accumulated list. Pure function."""
    now = now or datetime.now(timezone.utc)
    now_iso = now.isoformat()
    out = {"updated_at": now_iso, "fa": [], "en": []}
    existing = existing if isinstance(existing, dict) else {}
    for lang in LANGS:
        by_url = {}
        for raw in existing.get(lang) or []:
            if isinstance(raw, dict) and raw.get("url"):
                by_url[raw["url"].strip()] = dict(raw)
        for article in (new_by_lang or {}).get(lang) or []:
            item = _as_dict(article)
            if not item.get("url") or not is_general_item(item):
                continue
            url = item["url"].strip()
            item["url"] = url
            prev = by_url.get(url)
            item["first_seen"] = (prev or {}).get("first_seen") or now_iso
            item["last_seen"] = now_iso
            by_url[url] = item
        items = [i for i in by_url.values()
                 if is_general_item(i) and not _expired(i, now)]
        items.sort(key=_sort_key)
        out[lang] = items[:MAX_PER_LANG]
    return out


def load_general(path=None):
    path = path or GENERAL_PATH
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {"fa": [], "en": []}
    except (OSError, ValueError):
        return {"fa": [], "en": []}


def update_general(new_by_lang, path=None, now=None):
    """Load, merge, prune, save data/general_news.json. Returns the dict."""
    path = path or GENERAL_PATH
    merged = merge_general(load_general(path), new_by_lang, now=now)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, indent=2)
        f.write("\n")
    logger.info("General news accumulated: fa=%d en=%d -> %s",
                len(merged["fa"]), len(merged["en"]), path)
    return merged
