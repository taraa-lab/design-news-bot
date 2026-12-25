"""
open_calls.py — persistent list of ACTIONABLE competition/award calls.

Tara (2026-12-25): the 🏆 مسابقات طراحی section must let a designer
discover industrial-design competitions/awards worldwide in time to
register. A call announced 3 days ago is usually still open for weeks,
so reading only today's cache (24h lookback) loses it. This module
accumulates open calls across daily collect runs in
data/open_calls.json:

    {"updated_at": iso, "fa": [item, ...], "en": [item, ...]}

Each item is a cache article dict plus first_seen / last_seen (ISO).
Merge rules, applied on every collect run:
  * only open calls enter (open_call.is_open_call_item: AI flag or
    keyword verdict, winners/results vetoed) in a competition/award
    category, or AI-flagged open calls miscategorised elsewhere;
  * dedupe by URL — re-seeing a call updates title/summary/deadline/
    importance and last_seen, keeps first_seen;
  * prune when a conservatively parsed deadline date has passed;
  * prune after TTL_DAYS (30) from first_seen when there is no
    parseable future deadline — most calls close within ~a month of
    announcement, and an unparseable deadline must never cause an
    early drop, so TTL is the only fallback expiry;
  * cap MAX_PER_LANG (50) per language, keeping soonest deadlines,
    then highest importance, then most recently seen.

worker/worker.js reads this file first and merges in today's cache,
so a call found today shows even before this file is committed.
Production stays GitHub Actions + Cloudflare Worker + Sheets.
"""
import json
import logging
import os
import re
from datetime import date, datetime, timedelta, timezone

from open_call import is_open_call_item

logger = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OPEN_CALLS_PATH = os.path.join(BASE_DIR, "data", "open_calls.json")
TTL_DAYS = 30
MAX_PER_LANG = 50
LANGS = ("fa", "en")
COMP_CATS = {"جوایز طراحی", "مسابقات طراحی", "Design Awards", "Design Competitions"}
IMP_ORDER = {"بالا": 0, "High": 0, "متوسط": 1, "Medium": 1, "پایین": 2, "Low": 2}

# ── deadline parsing (conservative: a year is always required) ──────
_FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_EN_MONTHS = {m: i + 1 for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"])}
_EN_MONTHS.update({m[:3]: n for m, n in list(_EN_MONTHS.items())})
# Persian names of Gregorian months, as the fa summarizer writes them.
_FA_GREG_MONTHS = {"ژانویه": 1, "فوریه": 2, "مارس": 3, "آوریل": 4, "مه": 5,
                   "ژوئن": 6, "ژوئیه": 7, "اوت": 8, "آگوست": 8,
                   "سپتامبر": 9, "اکتبر": 10, "نوامبر": 11, "دسامبر": 12}
_JALALI_MONTHS = {"فروردین": 1, "اردیبهشت": 2, "خرداد": 3, "تیر": 4,
                  "مرداد": 5, "شهریور": 6, "مهر": 7, "آبان": 8, "آذر": 9,
                  "دی": 10, "بهمن": 11, "اسفند": 12}


def _jalali_to_gregorian(jy, jm, jd):
    """Jalali -> Gregorian date (standard arithmetic algorithm)."""
    jy += 1595
    days = -355668 + 365 * jy + (jy // 33) * 8 + ((jy % 33 + 3) // 4) + jd
    days += (jm - 1) * 31 if jm < 7 else (jm - 7) * 30 + 186
    gy = 400 * (days // 146097)
    days %= 146097
    if days > 36524:
        gy += 100 * ((days - 1) // 36524)
        days = (days - 1) % 36524
        if days >= 365:
            days += 1
    gy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        gy += (days - 1) // 365
        days = (days - 1) % 365
    gd = days + 1
    leap = (gy % 4 == 0 and gy % 100 != 0) or gy % 400 == 0
    month_days = [31, 29 if leap else 28, 31, 30, 31, 30,
                  31, 31, 30, 31, 30, 31]
    gm = 1
    while gm <= 12 and gd > month_days[gm - 1]:
        gd -= month_days[gm - 1]
        gm += 1
    return date(gy, gm, gd)


def parse_deadline(text):
    """
    Best-effort deadline date from free-form fa/en text, or None.

    Conservative by design: only unambiguous formats with an explicit
    year parse (ISO, "15 March 2027", "March 15, 2027", Persian
    Gregorian month names, Jalali dates). Anything else returns None
    and the item lives until the TTL instead of being dropped early.
    """
    if not text:
        return None
    t = str(text).translate(_FA_DIGITS).replace("\u200c", " ")
    m = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", t)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    low = t.lower()
    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]{3,9})\.?\s+(\d{4})\b", low)
    if m and m.group(2) in _EN_MONTHS:
        try:
            return date(int(m.group(3)), _EN_MONTHS[m.group(2)], int(m.group(1)))
        except ValueError:
            return None
    m = re.search(r"\b([a-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b", low)
    if m and m.group(1) in _EN_MONTHS:
        try:
            return date(int(m.group(3)), _EN_MONTHS[m.group(1)], int(m.group(2)))
        except ValueError:
            return None
    for months, jalali in ((_FA_GREG_MONTHS, False), (_JALALI_MONTHS, True)):
        for name, num in months.items():
            m = re.search(r"(\d{1,2})\s+" + re.escape(name) + r"\s+(\d{4})\b", t)
            if not m:
                continue
            day, year = int(m.group(1)), int(m.group(2))
            try:
                if jalali:
                    if not 1300 <= year <= 1500:
                        return None
                    return _jalali_to_gregorian(year, num, day)
                return date(year, num, day)
            except ValueError:
                return None
    return None


# ── store ────────────────────────────────────────────────────────────
def _as_dict(article):
    if isinstance(article, dict):
        return dict(article)
    if hasattr(article, "to_dict"):
        return article.to_dict()
    return {k: getattr(article, k, "") for k in
            ("title", "url", "source", "published", "summary", "keywords",
             "category", "importance", "is_open_call", "deadline")}


def _is_storable(item):
    if not item.get("url") or not is_open_call_item(item):
        return False
    return item.get("category") in COMP_CATS or item.get("is_open_call") is True


def _parse_ts(value):
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def _expired(item, now):
    deadline = parse_deadline(item.get("deadline"))
    if deadline is not None:
        return deadline < now.date()  # deadline day itself still counts
    first_seen = _parse_ts(item.get("first_seen")) or now
    return now - first_seen > timedelta(days=TTL_DAYS)


def _sort_key(item):
    deadline = parse_deadline(item.get("deadline"))
    last_seen = _parse_ts(item.get("last_seen")) or _parse_ts(item.get("published"))
    return (
        0 if deadline else 1,                       # dated calls first
        deadline or date.max,                       # soonest deadline first
        IMP_ORDER.get(item.get("importance"), 2),   # then importance
        -(last_seen.timestamp() if last_seen else 0),  # then most recent
    )


def merge_open_calls(existing, new_by_lang, now=None):
    """Merge today's open calls into the accumulated list. Pure function."""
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
            if not _is_storable(item):
                continue
            url = item["url"].strip()
            item["url"] = url
            item["is_open_call"] = True
            item["deadline"] = str(item.get("deadline") or "")
            prev = by_url.get(url)
            item["first_seen"] = (prev or {}).get("first_seen") or now_iso
            item["last_seen"] = now_iso
            if prev and not item.get("deadline"):
                item["deadline"] = prev.get("deadline") or ""
            by_url[url] = item
        items = [i for i in by_url.values()
                 if _is_storable(i) and not _expired(i, now)]
        items.sort(key=_sort_key)
        out[lang] = items[:MAX_PER_LANG]
    return out


def load_open_calls(path=None):
    path = path or OPEN_CALLS_PATH
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {"fa": [], "en": []}
    except (OSError, ValueError):
        return {"fa": [], "en": []}


def update_open_calls(new_by_lang, path=None, now=None):
    """Load, merge, prune, save data/open_calls.json. Returns the dict."""
    path = path or OPEN_CALLS_PATH
    merged = merge_open_calls(load_open_calls(path), new_by_lang, now=now)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, indent=2)
        f.write("\n")
    logger.info("Open calls accumulated: fa=%d en=%d -> %s",
                len(merged["fa"]), len(merged["en"]), path)
    return merged
