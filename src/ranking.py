"""
ranking.py (v2) — rank deduplicated articles BEFORE AI enrichment.

Why: on 2026-12-24 the pipeline tried to enrich 118 articles. The free
Gemini tier rate-limited / timed out for ~25 minutes and the last 3 batches
(28 articles) got 0/10 enriched. Enriching everything is also wasteful:
a daily digest nobody can read in full.

Decision (documented): only the top N articles are enriched and put in the
daily cache / digest. The rest are DROPPED from that day's digest — they are
not sent as title+link-only items. Rationale:
  * A digest of 118 items is unreadable; 40 well-chosen items is the product.
  * Competitions / awards are scored highest, so nothing a user would
    specifically look for (competitions tab, award news) is dropped silently.
  * Title+link-only items would still cost a Telegram message per chunk and
    dilute the enriched items, with no summary to judge them by.
  * The raw collection is still visible in the run log (collected/deduped/
    ranked counts), so a drop is observable, not silent.

Ranking signals, in order:
  1. ACTIONABLE open calls (فراخوان / registration / deadline — see
     open_call.py) score highest by far: the 🏆 competitions section
     shows only those, so they must survive the cap. Generic
     competition/award items score moderately, and winners/results/
     ceremony items are actively deprioritised (they flooded the
     top-40 on 2026-12-25: 13 of 14 competition items were misc).
  2. High-signal keywords (launch, breakthrough, innovation, ...).
  3. Recency (published in the last 6h scores above 6–12h, above 12–24h).
  4. Source diversity: a greedy pass caps any single source at
     max(5, N // 5) items in the top N, so one prolific feed (e.g. a
     Google News query returning 24 items) cannot crowd out the rest.
     A second fill pass tops the list up from the remaining articles if
     the cap left slots unfilled.
"""
import os
import re
from datetime import datetime, timezone

DEFAULT_MAX_ENRICH = 40

_COMPETITION_RE = re.compile(
    r"award|competition|prize|red dot|i ?f design|good design|"
    r"design award|design competition|call for entries|deadline",
    re.I,
)
_HIGH_SIGNAL_RE = re.compile(
    r"launch|unveil|breakthrough|innovative|innovation|first ever|"
    r"world.?s first|sustainable|ai[ -]powered|robot|concept car|"
    r"exhibition|milan design week|ces\b",
    re.I,
)


def get_max_enrich_articles() -> int:
    """MAX_ENRICH_ARTICLES env var, default 40. Clamped to 1..200."""
    try:
        n = int(os.environ.get("MAX_ENRICH_ARTICLES", DEFAULT_MAX_ENRICH))
    except (TypeError, ValueError):
        n = DEFAULT_MAX_ENRICH
    return max(1, min(200, n))


def _age_hours(article) -> float | None:
    pub = getattr(article, "published", None)
    if pub is None:
        return None
    if pub.tzinfo is None:
        pub = pub.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - pub).total_seconds() / 3600.0


def score_article(article) -> float:
    """Higher = more worth enriching. Pure function of title/source/date."""
    from open_call import detect_brand, open_call_scores
    title = (getattr(article, "title", "") or "")
    summary = (getattr(article, "summary", "") or "")
    score = 0.0
    pos, neg = open_call_scores(title, summary)
    if pos >= 2 and pos > neg:
        score += 60.0          # actionable open call: must survive the cap
        if detect_brand(article):
            # IDA / A' / iF / Red Dot submenu (2026-12-25): brand calls
            # are rare and each has its own button, so never let one be
            # crowded out of the top-40 by generic open calls.
            score += 25.0
    elif _COMPETITION_RE.search(title):
        score += 20.0          # generic competition/award news
        if neg >= 6 and neg > pos:
            score -= 25.0      # winners/results/ceremony: deprioritise
    if "competition" in (getattr(article, "source", "") or "").lower():
        score += 15.0          # e.g. Dezeen Competitions feed
    if _HIGH_SIGNAL_RE.search(title):
        score += 10.0
    # Longer RSS summary = more substance to summarise (capped).
    score += min(5.0, len(getattr(article, "summary", "") or "") / 120.0)
    age = _age_hours(article)
    if age is None:
        score += 2.0  # undated: keep, don't penalise (scraped items often lack dates)
    elif age <= 6:
        score += 10.0
    elif age <= 12:
        score += 5.0
    elif age <= 24:
        score += 0.0
    else:
        score -= 5.0
    return score


def rank_articles(articles, limit=None):
    """
    Return (top, rest): top is at most `limit` articles (default from env),
    ordered by score (best first); rest is everything else, in score order.
    Source diversity is enforced greedily on the first pass.
    """
    limit = limit if limit is not None else get_max_enrich_articles()
    scored = sorted(articles, key=lambda a: (-score_article(a), a.title or ""))
    per_source_cap = max(5, limit // 5)
    top, rest, counts = [], [], {}
    for a in scored:
        if len(top) >= limit:
            rest.append(a)
            continue
        src = (a.source or "").strip() or "unknown"
        if counts.get(src, 0) >= per_source_cap:
            rest.append(a)
            continue
        counts[src] = counts.get(src, 0) + 1
        top.append(a)
    # Fill pass: if the per-source cap left slots empty, take the best rest.
    if len(top) < limit and rest:
        needed = limit - len(top)
        top.extend(rest[:needed])
        rest = rest[needed:]
    return top, rest


def ensure_usable(articles, originals):
    """
    Guarantee every article still has a usable title (and summary if it
    ever had one). `originals` maps id(article) -> (title, summary) taken
    before enrichment. An AI step that blanked a title/summary is restored
    from the original instead of shipping an empty item.
    Returns the number of articles restored.
    """
    restored = 0
    for a in articles:
        orig_title, orig_summary = originals.get(id(a), ("", ""))
        if not (a.title or "").strip() and orig_title:
            a.title = orig_title
            restored += 1
        if not (a.summary or "").strip() and orig_summary:
            a.summary = orig_summary
            restored += 1
    return restored
