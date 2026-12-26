"""
cfp.py — persistent list of ACTIONABLE calls for papers (CFP).

Tara (2026-12-27): a new 📝 فراخوان مقالات section, mirroring the
🏆 competitions section: only things a researcher/designer can still
submit a paper to — conferences and journals / special issues with an
open call and a submission deadline. Winners, results, closed calls
and misc conference news belong in the daily digest only, never here.

This module is the Python side (detector + kind classification +
persistent store). worker/worker.js contains a line-for-line mirror
(isCfpItem / classifyCfpKind) for filtering the cache at tap time —
KEEP THE TWO PATTERN LISTS IN SYNC.

Store: data/cfp.json, accumulated across daily collect runs:

    {"updated_at": iso, "fa": [item, ...], "en": [item, ...]}

Each item is a cache article dict plus kind ("conf" | "journal") and
first_seen / last_seen (ISO). Merge rules, applied on every collect
run (see open_calls.py for the same pattern):
  * only CFP items enter (keyword verdict below, closed/past vetoed)
    and kind-classifiable as conference or journal;
  * dedupe by URL — re-seeing a call updates title/summary/deadline/
    importance/kind and last_seen, keeps first_seen;
  * prune when a conservatively parsed deadline date has passed
    (deadline day itself still counts);
  * prune after TTL_DAYS (30) from first_seen when there is no
    parseable future deadline — an unparseable deadline must never
    cause an early drop, so TTL is the only fallback expiry;
  * cap MAX_PER_LANG (50) per language, keeping soonest deadlines,
    then highest importance, then most recently seen.

Seed (2026-12-27, all URLs verified to load, deadlines confirmed on
the page): DRS Learn X Design 2027, Cumulus Glasgow 2027 PhD Network,
ICED27 workshops, ICSMIDIP 2027, ASME IDETC/CIE 2027, The Design
Journal special issue "Design Leadership". Diseña #32 was NOT seeded:
its official page returns 403 to automated fetches, so its URL could
not be verified. Low-credibility commercial conferences are
deliberately excluded — reputable sources only.
Production stays GitHub Actions + Cloudflare Worker + Sheets.
"""
import json
import logging
import os
import re
from datetime import date, datetime, timedelta, timezone

from open_calls import parse_deadline

logger = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFP_PATH = os.path.join(BASE_DIR, "data", "cfp.json")
TTL_DAYS = 30
MAX_PER_LANG = 50
LANGS = ("fa", "en")
KINDS = ("conf", "journal")
IMP_ORDER = {"بالا": 0, "High": 0, "متوسط": 1, "Medium": 1, "پایین": 2, "Low": 2}

# ── CFP detector (mirror in worker.js — KEEP IN SYNC) ───────────────
# Scoring: bilingual (fa/en) keyword patterns over title (x2) + summary.
# An item is a CFP only if positive signals exist, reach a minimum
# strength, and outweigh negative (closed/past/results) signals.
# No positive signal => not a CFP, however conference-y it looks
# (e.g. "General information on the ICED27 conference").
CFP_POSITIVE_PATTERNS = [
    # ── Persian: strong ──
    (r"فراخوان مقاله", 3),
    (r"فراخوان (مقالات|پژوهش|پایان نامه)", 3),
    (r"مهلت\s*(ارسال|ثبت)?\s*(مقاله|پایان نامه)", 3),
    (r"ارسال مقاله|پذیرش مقاله|ثبت مقاله", 3),
    (r"دعوت به ارسال مقاله|ارسال چکیده", 3),
    # ── English: strong ──
    (r"call for papers", 3),
    (r"call for (paper )?submissions", 3),
    (r"call for contributions", 3),
    (r"paper submission deadline|submission deadline", 3),
    (r"special issue[^.]{0,60}(call for|submission|open for)", 3),
    (r"abstract submission deadline", 3),
    (r"submit (your )?(paper|abstract|manuscript)", 3),
    # ── Persian: medium ──
    (r"فراخوان", 2),
    (r"ویژه نامه[^.]{0,40}(فراخوان|ارسال|پذیرش)", 2),
    # ── English: medium ──
    (r"special issue", 2),
    (r"call for (abstracts|manuscripts|proposals)", 2),
    (r"submissions? (are |is )?(now )?open", 2),
    (r"now accepting (papers|submissions|abstracts)", 2),
    # ── weak (never enough on their own: minimum positive score is 2) ──
    (r"مقاله", 1),
    (r"\bpaper\b|\bpapers\b", 1),
]

CFP_NEGATIVE_PATTERNS = [
    # ── Persian: strong (closed / past / results) ──
    (r"(مهلت|ارسال مقاله|پذیرش مقاله|ثبت نام)[^.]{0,40}(به پایان|تمام شد|گذشت|پایان یافت|بسته شد)", 3),
    (r"به پایان رسید|تمام شد|پایان یافت", 3),
    (r"برندگان|اعلام (نتایج|برندگان)", 3),
    (r"مراسم (اهدای|اعلام)|اهدای جوایز", 3),
    # ── English: strong ──
    (r"(call for papers|submissions?|registration) (is |has )?(now )?closed", 3),
    (r"submissions? closed", 3),
    (r"deadline (has )?passed", 3),
    (r"no longer accepting", 3),
    (r"winners? (announced|revealed|named)", 3),
    (r"results announced", 3),
    (r"finalists announced", 3),
    (r"award ceremony|\bceremony\b", 3),
    # ── medium ──
    (r"برنده|برگزیده|نتایج", 2),
    (r"\bwinner|\bwinners|\bresults\b|shortlist|finalists", 2),
    # ── weak ──
    (r"گذشته|تمام شده", 1),
    (r"\bclosed\b|\bpast\b", 1),
]

_CFP_POS = [(re.compile(p, re.I), w) for p, w in CFP_POSITIVE_PATTERNS]
_CFP_NEG = [(re.compile(p, re.I), w) for p, w in CFP_NEGATIVE_PATTERNS]

# Closed/past signals are decisive: if the text says the call is
# closed or its deadline passed, it is closed no matter how strong
# the CFP wording is (e.g. a "Call for Papers — closed" notice).
_CLOSED_PATTERNS = [
    (r"(مهلت|ارسال مقاله|پذیرش مقاله|ثبت نام)[^.]{0,40}(به پایان|تمام شد|گذشت|پایان یافت|بسته شد)", 3),
    (r"به پایان رسید|تمام شد|پایان یافت", 3),
    (r"(call for papers|submissions?|registration) (is |has )?(now )?closed", 3),
    (r"submissions? closed", 3),
    (r"deadline (has )?passed", 3),
    (r"no longer accepting", 3),
]
_CFP_CLOSED = [(re.compile(p, re.I), w) for p, w in _CLOSED_PATTERNS]

MIN_POSITIVE = 2

# Kind classification: journal signals win over conference signals
# (a "special issue" announced at a conference is still a journal call).
_JOURNAL_PATTERNS = [
    re.compile(p, re.I) for p in [
        r"special issue|ویژه.?نامه",
        r"\bjournal\b|مجله",
        r"guest editor|ویراستار مهمان",
    ]
]
_CONF_PATTERNS = [
    re.compile(p, re.I) for p in [
        r"\bconference\b|کنفرانس",
        r"\bworkshop\b|کارگاه",
        r"\bsymposium\b|سمپوزیوم|نشست",
        r"\bcongress\b|کنگره",
    ]
]


def _normalize(text: str) -> str:
    """ZWNJ -> space, Arabic ي/ك -> Persian ی/ک."""
    t = (text or "").lower()
    return t.replace("\u200c", " ").replace("ي", "ی").replace("ك", "ک")


def cfp_scores(title: str, summary: str = ""):
    """Return (positive, negative) keyword scores. Title counts double."""
    pos = neg = 0
    for text, mult in ((_normalize(title), 2), (_normalize(summary), 1)):
        if not text:
            continue
        pos += mult * sum(w for rx, w in _CFP_POS if rx.search(text))
        neg += mult * sum(w for rx, w in _CFP_NEG if rx.search(text))
    return pos, neg


def is_cfp(title: str, summary: str = "") -> bool:
    """Keyword verdict: actionable call for papers, not misc/closed."""
    pos, neg = cfp_scores(title, summary)
    return pos >= MIN_POSITIVE and pos > neg


def classify_cfp_kind(article) -> str | None:
    """
    "conf" | "journal" | None. Accepts a cache dict, an Article-like
    object, or a plain title str. Journal signals win over conference
    signals; an explicit stored kind is respected.
    """
    if isinstance(article, dict):
        kind = (article.get("kind") or "").strip().lower()
        if kind in KINDS:
            return kind
        fields = [article.get("title") or "", article.get("summary") or "",
                  f"{article.get('url') or ''} {article.get('source') or ''}"]
    elif isinstance(article, str):
        fields = [article]
    else:
        kind = (getattr(article, "kind", "") or "").strip().lower()
        if kind in KINDS:
            return kind
        fields = [getattr(article, "title", "") or "",
                  getattr(article, "summary", "") or ""]
    text = " ".join(fields)
    low = _normalize(text)
    if any(rx.search(low) for rx in _JOURNAL_PATTERNS):
        return "journal"
    if any(rx.search(low) for rx in _CONF_PATTERNS):
        return "conf"
    return None


def is_cfp_item(article) -> bool:
    """
    Verdict for a cache article (dict or Article-like object).

    Layered: an explicit is_cfp flag (future summarizer support) OR
    the keyword verdict — but a clear closed/past/results signal
    vetoes both, so a closed call can never enter the CFP section.
    Closed signals are decisive (any strong closed pattern => veto);
    winners/results veto when they dominate the CFP signal.
    """
    if isinstance(article, dict):
        title = article.get("title") or ""
        summary = article.get("summary") or ""
        flag = article.get("is_cfp")
    else:
        title = getattr(article, "title", "") or ""
        summary = getattr(article, "summary", "") or ""
        flag = getattr(article, "is_cfp", None)
    pos, neg = cfp_scores(title, summary)
    closed = 0
    for text, mult in ((_normalize(title), 2), (_normalize(summary), 1)):
        if not text:
            continue
        closed += mult * sum(w for rx, w in _CFP_CLOSED if rx.search(text))
    if closed >= 3:
        return False
    if neg >= 6 and neg > pos:
        return False
    if flag is True:
        return True
    return pos >= MIN_POSITIVE and pos > neg


# ── store ────────────────────────────────────────────────────────────
def _as_dict(article):
    if isinstance(article, dict):
        return dict(article)
    if hasattr(article, "to_dict"):
        return article.to_dict()
    return {k: getattr(article, k, "") for k in
            ("title", "url", "source", "published", "summary", "keywords",
             "category", "importance", "is_cfp", "deadline", "kind")}


def _is_storable(item):
    if not item.get("url") or not is_cfp_item(item):
        return False
    return classify_cfp_kind(item) in KINDS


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
        deadline or date.max,                         # soonest deadline first
        IMP_ORDER.get(item.get("importance"), 2),   # then importance
        -(last_seen.timestamp() if last_seen else 0),  # then most recent
    )


def merge_cfp(existing, new_by_lang, now=None):
    """Merge today's CFP items into the accumulated list. Pure function."""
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
            item["kind"] = classify_cfp_kind(item)
            item["is_cfp"] = True
            item["deadline"] = str(item.get("deadline") or "")
            prev = by_url.get(url)
            item["first_seen"] = (prev or {}).get("first_seen") or now_iso
            item["last_seen"] = now_iso
            if prev and not item.get("deadline"):
                item["deadline"] = prev.get("deadline") or ""
            if prev and not item.get("kind"):
                item["kind"] = prev.get("kind")
            by_url[url] = item
        items = [i for i in by_url.values()
                 if _is_storable(i) and not _expired(i, now)]
        items.sort(key=_sort_key)
        out[lang] = items[:MAX_PER_LANG]
    return out


def load_cfp(path=None):
    path = path or CFP_PATH
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {"fa": [], "en": []}
    except (OSError, ValueError):
        return {"fa": [], "en": []}


def update_cfp(new_by_lang, path=None, now=None):
    """Load, merge, prune, save data/cfp.json. Returns the dict."""
    path = path or CFP_PATH
    merged = merge_cfp(load_cfp(path), new_by_lang, now=now)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, indent=2)
        f.write("\n")
    logger.info("CFP calls accumulated: fa=%d en=%d -> %s",
                len(merged["fa"]), len(merged["en"]), path)
    return merged
