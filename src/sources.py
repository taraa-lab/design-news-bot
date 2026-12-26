# ============================================================
# SOURCES CONFIG
# Add or remove sources here — no other file needs to change.
# ============================================================

RSS_SOURCES = [
    {
        "name": "Core77",
        "url": "https://www.core77.com/rss.xml",
        "enabled": True,
    },
    {
        "name": "Dezeen",
        "url": "https://www.dezeen.com/feed/",
        "enabled": True,
    },
    {
        "name": "Designboom",
        "url": "https://www.designboom.com/feed/",
        "enabled": True,
    },
    {
        "name": "Yanko Design",
        "url": "https://www.yankodesign.com/feed/",
        "enabled": True,
    },
    {
        "name": "Dexigner",
        "url": "https://www.dexigner.com/rss/news.xml",
        "enabled": True,
    },
    {
        "name": "Design Milk",
        "url": "https://design-milk.com/feed/",
        "enabled": True,
    },
    {
        "name": "Fast Company Design",
        "url": "https://www.fastcompany.com/section/design/rss",
        "enabled": True,
    },
    {
        "name": "ArchDaily",
        "url": "https://www.archdaily.com/feed",
        "enabled": True,
    },
    {
        "name": "Creative Boom",
        "url": "https://www.creativeboom.com/feed/",
        "enabled": True,
    },
    {
        "name": "Dezeen Jobs",
        "url": "https://www.dezeen.com/jobs/feed/",
        "enabled": False,  # optional — set True to enable
    },
    {
        "name": "Festivart",
        "url": "https://www.festivart.ir/tag/%D8%B7%D8%B1%D8%A7%D8%AD%DB%8C-%D8%B5%D9%86%D8%B9%D8%AA%DB%8C/feed/",
        "enabled": True,  # industrial design tag feed; Persian call-for-entries aggregator
    },
]

# Sources without RSS — scraped with requests + BeautifulSoup
SCRAPE_SOURCES = [
    {
        "name": "IDSA",
        "url": "https://www.idsa.org/news",
        "article_selector": "article",          # CSS selector for article containers
        "title_selector": "h2,h3",
        "link_selector": "a",
        "date_selector": "time",
        "enabled": True,
    },
    {
        "name": "WDO",
        "url": "https://wdo.org/news/",
        "article_selector": ".entry-content article, .news-item, article",
        "title_selector": "h2,h3",
        "link_selector": "a",
        "date_selector": "time,.date",
        "enabled": True,
    },
    {
        "name": "Red Dot",
        "url": "https://www.red-dot.org/press",
        "article_selector": "article,.press-item",
        "title_selector": "h2,h3",
        "link_selector": "a",
        "date_selector": "time,.date",
        "enabled": True,
    },
    {
        "name": "iF Design",
        "url": "https://ifdesign.com/en/news",
        "article_selector": "article,.news-card",
        "title_selector": "h2,h3",
        "link_selector": "a",
        "date_selector": "time,.date",
        "enabled": True,
    },
]

# Google News RSS queries (data/sources.json overrides these at runtime;
# keep the two in sync). Note the call-for-entries queries and the absence
# of a "winners" query: the competitions section is for actionable open
# calls only, so we actively search for فراخوان/registration/deadline news.
# The four brand queries (IDA / A' / iF / Red Dot submenu, 2026-12-25)
# use when:7d: these awards announce a call rarely, a 2d window would
# usually miss it, and collector._lookback_hours_for_query honours the
# wider window while dedupe + data/open_calls.json absorb repeats.
GOOGLE_NEWS_QUERIES = [
    "industrial design when:2d",
    "product design award when:2d",
    "design competition when:2d",
    '"call for entries" design award when:2d',
    '"call for submissions" industrial design when:2d',
    '"entries open" design competition when:2d',
    "design award registration deadline when:2d",
    '"International Design Awards" "call for entries" when:7d',
    "\"A' Design Award\" \"call for entries\" when:7d",
    '"iF DESIGN AWARD" registration when:7d',
    '"Red Dot Design Award" registration deadline when:7d',
    # Call-for-papers queries (2026-12-27, 📝 فراخوان مقالات section):
    # conferences + journals/special issues; when:7d because CFPs
    # announce rarely and stay open for weeks.
    '"call for papers" design conference when:7d',
    '"call for papers" design journal when:7d',
    '"special issue" design journal "call for papers" when:7d',
    '"call for papers" industrial design when:7d',
    '"jewelry design" when:2d',
    '"automotive design" concept when:2d',
    '"furniture design" award when:2d',
]

GOOGLE_NEWS_BASE = "https://news.google.com/rss/search?q={query}&hl=en-US&gl=US&ceid=US:en"


# ── Overrides from data/sources.json (edited by the dashboard) ─────────────
import json as _json, os as _os
_JSON_PATH = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "data", "sources.json")


def _load_overrides():
    global RSS_SOURCES, SCRAPE_SOURCES, GOOGLE_NEWS_QUERIES
    try:
        with open(_JSON_PATH, "r", encoding="utf-8") as f:
            data = _json.load(f)
    except Exception:
        return
    if isinstance(data.get("rss"), list):
        RSS_SOURCES = data["rss"]
    if isinstance(data.get("scrape"), list):
        SCRAPE_SOURCES = data["scrape"]
    if isinstance(data.get("google_news"), list):
        GOOGLE_NEWS_QUERIES = [q for q in data["google_news"] if isinstance(q, str) and q.strip()]


_load_overrides()
