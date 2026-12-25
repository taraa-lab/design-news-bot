"""
collector.py — Fetch articles from RSS feeds and scraped pages, in PARALLEL.
Returns only articles published in the last 24 hours, except Google News
queries with an explicit wider window (when:7d brand call queries for
IDA / A' / iF / Red Dot — see sources.py), which keep that many days.
"""

import feedparser
import requests
import logging
import urllib.parse
from datetime import datetime, timezone, timedelta
from bs4 import BeautifulSoup
from dataclasses import dataclass, field, asdict
from typing import Optional
from concurrent.futures import ThreadPoolExecutor, as_completed

from sources import RSS_SOURCES, SCRAPE_SOURCES, GOOGLE_NEWS_QUERIES, GOOGLE_NEWS_BASE

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; DesignNewsBot/1.0; "
        "+https://github.com/taraa-lab/design-news-bot)"
    )
}
TIMEOUT = 12
LOOKBACK_HOURS = 24
MAX_WORKERS = 12


@dataclass
class Article:
    title: str
    url: str
    source: str
    published: Optional[datetime] = None
    summary: str = ""
    keywords: list = field(default_factory=list)
    category: str = "Other"
    importance: str = "Medium"
    # Open-call classification (2026-12-25): True only for actionable
    # competition/award calls (registration open / deadline ahead).
    # deadline is the exact deadline text from the source, "" if unstated
    # — never invented. Old caches lack both fields; from_dict defaults
    # them and the Worker falls back to keyword filtering.
    is_open_call: bool = False
    deadline: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d["published"] = self.published.isoformat() if self.published else None
        return d

    @staticmethod
    def from_dict(d: dict) -> "Article":
        pub = d.get("published")
        published = datetime.fromisoformat(pub) if pub else None
        return Article(
            title=d.get("title",""), url=d.get("url",""), source=d.get("source",""),
            published=published, summary=d.get("summary",""),
            keywords=d.get("keywords",[]), category=d.get("category","Other"),
            importance=d.get("importance","Medium"),
            is_open_call=bool(d.get("is_open_call", False)),
            deadline=str(d.get("deadline") or ""),
        )


def _is_recent(dt: Optional[datetime], lookback_hours: int = LOOKBACK_HOURS) -> bool:
    if dt is None:
        return True
    cutoff = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt >= cutoff


def _parse_date(entry) -> Optional[datetime]:
    for attr in ("published_parsed", "updated_parsed", "created_parsed"):
        t = getattr(entry, attr, None)
        if t:
            try:
                return datetime(*t[:6], tzinfo=timezone.utc)
            except Exception:
                pass
    return None


def _lookback_hours_for_query(query: str) -> int:
    """
    Google News when:Nd window -> collector lookback. The default
    when:2d queries keep the historical 24h lookback (unchanged
    behaviour); only an explicitly wider window (when:7d brand call
    queries — IDA/A'/iF/Red Dot announce rarely, and dedupe +
    open_calls accumulation absorb repeats) extends it. Without this,
    when:7d results older than 24h would be dropped here anyway.
    """
    import re
    m = re.search(r"when:(\d+)d\b", query or "")
    if m and int(m.group(1)) > 2:
        return int(m.group(1)) * 24
    return LOOKBACK_HOURS


def fetch_rss(source: dict, lookback_hours: int = LOOKBACK_HOURS) -> list[Article]:
    articles = []
    try:
        feed = feedparser.parse(source["url"])
        if feed.bozo and not feed.entries:
            return []
        for entry in feed.entries:
            published = _parse_date(entry)
            if not _is_recent(published, lookback_hours):
                continue
            summary = ""
            for attr in ("summary", "description", "content"):
                val = getattr(entry, attr, None)
                if isinstance(val, list):
                    val = val[0].get("value", "") if val else ""
                if val:
                    soup = BeautifulSoup(val, "html.parser")
                    summary = soup.get_text(" ", strip=True)[:600]
                    break
            title = entry.get("title", "").strip()
            src_name = source["name"]
            if src_name.startswith("Google News"):
                try:
                    pub = (entry.get("source") or {}).get("title", "").strip()
                except Exception:
                    pub = ""
                if pub:
                    src_name = pub
                    if title.endswith(" - " + pub):
                        title = title[: -len(pub) - 3].rstrip()
                if summary.startswith(title) or len(summary) < 40:
                    summary = ""          # Google News descriptions only repeat the headline
            articles.append(Article(
                title=title,
                url=entry.get("link", "").strip(),
                source=src_name, published=published, summary=summary,
            ))
        logger.info("RSS %s -> %d recent articles", source["name"], len(articles))
    except Exception as e:
        logger.error("RSS error [%s]: %s", source["name"], e)
    return articles


def fetch_scraped(source: dict) -> list[Article]:
    articles = []
    try:
        resp = requests.get(source["url"], headers=HEADERS, timeout=TIMEOUT)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        for container in soup.select(source["article_selector"])[:20]:
            title_el = container.select_one(source["title_selector"])
            link_el  = container.select_one(source["link_selector"])
            date_el  = container.select_one(source["date_selector"])
            if not title_el or not link_el:
                continue
            title = title_el.get_text(strip=True)
            href  = link_el.get("href", "")
            if not href.startswith("http"):
                href = urllib.parse.urljoin(source["url"], href)
            published = None
            if date_el:
                dt_str = date_el.get("datetime") or date_el.get_text(strip=True)
                try:
                    from dateutil import parser as dparser
                    published = dparser.parse(dt_str, fuzzy=True).replace(tzinfo=timezone.utc)
                except Exception:
                    pass
            if not _is_recent(published):
                continue
            articles.append(Article(title=title, url=href, source=source["name"], published=published))
        logger.info("Scraped %s -> %d recent articles", source["name"], len(articles))
    except Exception as e:
        logger.error("Scrape error [%s]: %s", source["name"], e)
    return articles


def fetch_google_news(query: str) -> list[Article]:
    url = GOOGLE_NEWS_BASE.format(query=urllib.parse.quote(query))
    source = {"name": f"Google News: {query}", "url": url}
    return fetch_rss(source, lookback_hours=_lookback_hours_for_query(query))


def collect_all() -> list[Article]:
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = []
        for src in RSS_SOURCES:
            if src.get("enabled", True):
                futures.append(executor.submit(fetch_rss, src))
        for src in SCRAPE_SOURCES:
            if src.get("enabled", True):
                futures.append(executor.submit(fetch_scraped, src))
        for query in GOOGLE_NEWS_QUERIES:
            futures.append(executor.submit(fetch_google_news, query))

        all_articles: list[Article] = []
        for future in as_completed(futures):
            try:
                all_articles.extend(future.result())
            except Exception as e:
                logger.error("Fetch task failed: %s", e)

    logger.info("Total collected (before dedup): %d", len(all_articles))
    return all_articles
