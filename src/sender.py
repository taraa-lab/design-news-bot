"""
sender.py (v3) — personalized digest layout + Telegram sending (HTML mode).

Layout per news item:
    <b>عنوان فارسی</b>
    <blockquote>خلاصه (حداکثر ~۳ خط)</blockquote>
    🏷 #دسته_بندی  📰 منبع
    🔗 لینک خبر                (hyperlink)

The channel link https://t.me/WIDD_Iran appears exactly ONCE per
digest, as the last line of the last chunk (Tara, 2026-12-25) — not
after every item. A single-item broadcast keeps it once at the end
(item_block(channel_footer=True)).

Messages are split on item boundaries only (never inside a tag).
"""
import os, re, html, time, logging, requests, json, threading
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
from sheets import SheetsDB
from jalali import (format_date, format_deadline, fa_digits as _fa_digits,
                    gregorian_to_jalali, tehran_now)
from open_calls import parse_deadline

# Backward-compatible re-exports (these used to live in this module).
__all__ = ["format_date", "format_deadline", "gregorian_to_jalali",
           "tehran_now"]

logger = logging.getLogger(__name__)

# ── v2 sending limits ──────────────────────────────────────────────────────
# Telegram: ~1 msg/sec per chat, ~30 msg/sec bulk. Stay well under both:
# 5 parallel workers × ~1 msg/sec per chat, plus a global 0.15s gap
# (≈6.7 msg/sec) shared by all workers. Intervals are env-tunable for tests.
SEND_WORKERS = int(os.environ.get("SEND_WORKERS", "5") or 5)
_PER_CHAT_INTERVAL = float(os.environ.get("SEND_PER_CHAT_INTERVAL", "1.0") or 1.0)
_GLOBAL_INTERVAL = float(os.environ.get("SEND_GLOBAL_INTERVAL", "0.15") or 0.15)
_MAX_SEND_ATTEMPTS = 3

_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_BLOCKED_PATH = os.path.join(_BASE_DIR, "data", "blocked_users.json")

CHANNEL_URL = "https://t.me/WIDD_Iran"
MAX_CHUNK_CHARS = 3800
SUMMARY_MAX_CHARS = 380
ITEM_SEP = "┈┈┈┈┈┈┈┈┈┈┈┈┈┈"
HEAD_SEP = "━━━━━━━━━━━━━━"

INTEREST_CATEGORIES = {
    "automotive": ["خودرو", "Automotive"],
    "product":    ["طراحی محصول", "Product Design", "طراحی صنعتی", "Industrial Design"],
    "furniture":  ["مبلمان", "Furniture"],
    "jewelry":    ["جواهرات", "Jewelry", "Jewelry Design", "طراحی جواهرات"],
    "accessory":  ["اکسسوری", "Accessory", "Accessory Design", "طراحی اکسسوری"],
    "service":    ["UX و طراحی خدمات", "UX / Service Design", "طراحی خدمات"],
}
# Competition/award categories. They no longer pass the digest filter
# (see _filter_for_user): they live in the separate /competitions
# open-calls section, and src/general.py excludes them from the
# general-news tab for the same reason.
COMPETITION_CATS = ["جوایز طراحی", "مسابقات طراحی", "Design Awards", "Design Competitions"]
IMPORTANCE_ORDER = {"بالا": 0, "High": 0, "متوسط": 1, "Medium": 1, "پایین": 2, "Low": 2}


def _esc(text) -> str:
    return html.escape(str(text or ""), quote=False)


def _shorten(text: str, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(".,،؛ ") + "…"


def _hashtag(category: str) -> str:
    t = re.sub(r"[^\w\u0600-\u06FF]+", "_", category or "").strip("_")
    return f"#{t}" if t else ""


def _filter_for_user(articles: list, interests: list) -> list:
    """Keep only what this user asked for (Tara, 2026-12-29).

    A news item reaches a user only if its category matches one of
    their interests — competition-category news no longer passes for
    everyone: it lives in the separate /competitions open-calls
    section instead. Manual admin items carry `audiences` ("all" or a
    list of interest keys, see manual.py): a targeted item passes only
    for users whose interests intersect it; an "all"/missing audiences
    item keeps the old behaviour (force_all, or its category match).
    """
    allowed = set()
    for i in interests:
        allowed.update(INTEREST_CATEGORIES.get(i, []))
    interest_set = set(interests)
    out, seen = [], set()
    for a in articles:
        if a.url in seen:
            continue
        aud = getattr(a, "audiences", None)
        if isinstance(aud, list) and aud:
            # Targeted manual item: audiences is the deciding rule.
            if set(aud) & interest_set:
                out.append(a)
                seen.add(a.url)
            continue
        if getattr(a, "force_all", False) or a.category in allowed:
            out.append(a)
            seen.add(a.url)
    return out


def item_block(a, lang: str, channel_footer: bool = False) -> str:
    """One news item. The channel link is NOT part of the item (it goes
    once at the end of the whole digest); channel_footer=True is only
    for single-item messages (broadcast manual item)."""
    link_word = "لینک خبر" if lang == "fa" else "Read more"
    title, summary = (a.title or "").strip(), (a.summary or "").strip()
    if summary == title:
        summary = ""
    lines = []
    if title:
        lines.append(f"<b>{_esc(title)}</b>")
    if summary:
        lines.append(f"<blockquote>{_esc(_shorten(summary, SUMMARY_MAX_CHARS))}</blockquote>")
    if getattr(a, "is_open_call", False) and getattr(a, "deadline", ""):
        # fa: Jalali date (original Gregorian in parentheses when the
        # source gave one); en: original text unchanged. See jalali.py.
        dl = format_deadline(a.deadline, lang, parse_deadline(a.deadline))
        lines.append(f"⏰ {'مهلت' if lang == 'fa' else 'Deadline'}: {_esc(dl)}")
    meta = []
    if _hashtag(a.category):
        meta.append(f"🏷 {_hashtag(a.category)}")
    if a.source:
        meta.append(f"📰 {_esc(a.source)}")
    if meta:
        lines.append("   ".join(meta))
    lines.append(f'<a href="{html.escape(a.url, quote=True)}">🔗 {link_word}</a>')
    if channel_footer:
        lines.append(CHANNEL_URL)
    return "\n".join(lines)


_item_block = item_block   # backward-compatible name


def _pack(blocks: list, max_chars: int = MAX_CHUNK_CHARS) -> list:
    chunks, cur = [], ""
    for b in blocks:
        b = b[:max_chars]
        if cur and len(cur) + 2 + len(b) > max_chars:
            chunks.append(cur)
            cur = b
        else:
            cur = f"{cur}\n\n{b}" if cur else b
    if cur:
        chunks.append(cur)
    return chunks



def build_personal_digest_chunks(articles: list, interests: list, lang: str) -> list:
    filtered = _filter_for_user(articles, interests)
    if not filtered:
        return []
    ordered = sorted(filtered, key=lambda a: (IMPORTANCE_ORDER.get(a.importance, 2),
                                              -(a.published.timestamp() if a.published else 0)))
    date = format_date(lang)
    if lang == "fa":
        header = f"🎨 <b>اخبار روز دیزاین و طراحی صنعتی</b>\n📆 {date}  ·  {_fa_digits(len(filtered))} خبر برای شما\n{HEAD_SEP}"
        labels = {"بالا": "🔴 مهم‌ترین اخبار", "متوسط": "🟡 اخبار مهم", "پایین": "🟢 سایر اخبار"}
        labels.update({"High": labels["بالا"], "Medium": labels["متوسط"], "Low": labels["پایین"]})
    else:
        header = f"🎨 <b>Design &amp; Industrial Design News</b>\n📆 {date}  ·  {len(filtered)} stories for you\n{HEAD_SEP}"
        labels = {"High": "🔴 Top stories", "Medium": "🟡 Important", "Low": "🟢 More news"}
        labels.update({"بالا": labels["High"], "متوسط": labels["Medium"], "پایین": labels["Low"]})

    blocks, current = [header], None
    for a in ordered:
        imp = a.importance or "متوسط"
        if imp != current:
            current = imp
            blocks.append(f"<b>{labels.get(imp, _esc(imp))}</b>\n\n{item_block(a, lang)}")
        else:
            blocks.append(f"{ITEM_SEP}\n{item_block(a, lang)}")
    # Channel link exactly once, as the last line of the last chunk.
    # If that chunk has no room for it, re-pack reserving its length
    # so the size limit holds and it never becomes its own message.
    footer = f"\n{CHANNEL_URL}"
    chunks = _pack(blocks)
    if chunks and len(chunks[-1]) + len(footer) > MAX_CHUNK_CHARS:
        chunks = _pack(blocks, MAX_CHUNK_CHARS - len(footer))
    if chunks:
        chunks[-1] += footer
    return chunks


def build_personal_digest(articles: list, interests: list, lang: str) -> str:
    return "\n\n".join(build_personal_digest_chunks(articles, interests, lang))


# ───────────── keyboard + sending ─────────────
def main_keyboard(lang: str) -> dict:
    """Inline ('glass') buttons under digests; callbacks are handled by
    the Cloudflare Worker. Mirrors the Worker's main menu
    (competitionsKeyboard) exactly — keep in sync."""
    fa = lang == "fa"
    btn = lambda text_fa, text_en, data: {"text": text_fa if fa else text_en,
                                          "callback_data": f"{data}_{lang}"}
    return {"inline_keyboard": [
        [btn("⭐ اخبار اختصاصی", "⭐ My News", "personal")],
        [btn("🏆 مسابقات طراحی", "🏆 Design Competitions", "comp")],
        [btn("📝 فراخوان مقالات", "📝 Call for Papers", "papers")],
        [btn("📰 اخبار عمومی", "📰 General News", "general")],
        [btn("📨 ارسال خبر", "📨 Submit news", "submit"),
         btn("🩷 دونیت", "🩷 Donate", "donate")],
    ]}


competitions_keyboard = main_keyboard   # backward-compatible name


def _blocked_path(path=None):
    return path or os.environ.get("BLOCKED_USERS_PATH", DEFAULT_BLOCKED_PATH)


def load_blocked_users(path=None) -> set:
    """chat_ids (as strings) that previously returned 403 blocked-by-user."""
    try:
        with open(_blocked_path(path), "r", encoding="utf-8") as f:
            data = json.load(f)
        ids = data.get("chat_ids", []) if isinstance(data, dict) else data
        return {str(x) for x in ids}
    except FileNotFoundError:
        return set()
    except Exception as e:
        logger.warning("Could not read blocked users file: %s", e)
        return set()


def save_blocked_users(blocked: set, path=None):
    """Persist blocked ids atomically (temp file + rename)."""
    path = _blocked_path(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    payload = {"chat_ids": sorted(blocked, key=lambda x: int(x) if x.isdigit() else x),
               "updated_at": datetime.now(timezone.utc).isoformat(),
               "note": "Users who blocked the bot (Telegram 403). Skipped on later runs."}
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def shard_users(users: list, shard_index: int = 0, shard_count: int = 1,
                offset: int | None = None, limit: int | None = None) -> list:
    """
    Deterministic user sharding for parallel send jobs.
    OFFSET/LIMIT (if given) wins; otherwise user i goes to shard i % count
    after sorting by chat_id, so shards are stable across runs and disjoint.
    """
    ordered = sorted(users, key=lambda u: str(u.get("chat_id", "")))
    if offset is not None or limit is not None:
        return ordered[offset or 0:(offset or 0) + limit if limit else None]
    if shard_count <= 1:
        return ordered
    return [u for i, u in enumerate(ordered) if i % shard_count == shard_index % shard_count]


# ── rate limiting: one lock, shared by all worker threads ────────────────
_rate_lock = threading.Lock()
_last_global_send = [0.0]
_last_per_chat_send: dict = {}


def _throttle(chat_id):
    """Enforce per-chat (~1/sec) and global (~6.7/sec) gaps before a send."""
    global_interval = float(os.environ.get("SEND_GLOBAL_INTERVAL", str(_GLOBAL_INTERVAL)) or _GLOBAL_INTERVAL)
    per_chat_interval = float(os.environ.get("SEND_PER_CHAT_INTERVAL", str(_PER_CHAT_INTERVAL)) or _PER_CHAT_INTERVAL)
    with _rate_lock:
        now = time.monotonic()
        wait = max(_last_global_send[0] + global_interval - now,
                   _last_per_chat_send.get(str(chat_id), 0.0) + per_chat_interval - now)
        if wait > 0:
            time.sleep(wait)
            now = time.monotonic()
        _last_global_send[0] = now
        _last_per_chat_send[str(chat_id)] = now


def _parse_retry_after(payload: dict) -> float:
    """Telegram 429: parameters.retry_after (seconds). 0 if absent."""
    try:
        return float((payload or {}).get("parameters", {}).get("retry_after") or 0)
    except (TypeError, ValueError):
        return 0.0


def _post_message_detailed(token: str, chat_id, text: str, parse_mode=None,
                           reply_markup=None):
    """
    One Telegram sendMessage attempt, with 429 / 403 handling.
    Returns (ok: bool, status: str, retry_after: float) where status is
    "ok" | "blocked" (403) | "rate_limited" (429, retries exhausted) |
    "failed" (other HTTP / network error). Retries 429 up to
    _MAX_SEND_ATTEMPTS times, honouring retry_after (capped at 60s so a
    bad value cannot stall a whole shard forever).
    """
    payload = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    if parse_mode:
        payload["parse_mode"] = parse_mode
    if reply_markup:
        payload["reply_markup"] = reply_markup
    for attempt in range(1, _MAX_SEND_ATTEMPTS + 1):
        _throttle(chat_id)
        try:
            r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                              json=payload, timeout=30)
        except Exception as e:
            logger.error("Telegram send error: %s", e)
            return False, "failed", 0.0
        if r.ok:
            return True, "ok", 0.0
        try:
            body = r.json()
        except Exception:
            body = {}
        if r.status_code == 403:
            logger.warning("Telegram send blocked (403) for chat %s: %s",
                           chat_id, r.text[:200])
            return False, "blocked", 0.0
        if r.status_code == 429:
            retry_after = _parse_retry_after(body)
            logger.warning("Telegram rate-limited (429) chat %s, retry_after=%s, "
                           "attempt %d/%d", chat_id, retry_after, attempt, _MAX_SEND_ATTEMPTS)
            if attempt < _MAX_SEND_ATTEMPTS:
                time.sleep(min(max(retry_after, 0.0), 60.0))
                continue
            return False, "rate_limited", retry_after
        logger.error("Telegram send failed (%s): %s", r.status_code, r.text[:200])
        return False, "failed", 0.0
    return False, "failed", 0.0


def _post_message(token: str, chat_id, text: str, parse_mode=None, reply_markup=None) -> bool:
    """Backwards-compatible bool wrapper around _post_message_detailed."""
    ok, _, _ = _post_message_detailed(token, chat_id, text, parse_mode, reply_markup)
    return ok


def _to_plain(chunk: str) -> str:
    chunk = re.sub(r'<a href="([^"]+)">([^<]*)</a>', r"\2: \1", chunk)
    return html.unescape(re.sub(r"<[^>]+>", "", chunk))


def send_text(token: str, chat_id, text: str) -> bool:
    return _post_message(token, chat_id, text)


def send_html(token: str, chat_id, text: str, reply_markup=None) -> bool:
    """HTML first; plain-text fallback if Telegram rejects the markup."""
    if _post_message(token, chat_id, text, "HTML", reply_markup):
        return True
    return _post_message(token, chat_id, _to_plain(text), None, reply_markup)


def send_chunks_detailed(token: str, chat_id, chunks: list, lang=None):
    """
    Send all chunks for one user. Returns (ok: bool, blocked: bool).
    A 403 on any chunk marks the user blocked and stops sending to them;
    other failures are logged per chunk and the rest are still attempted.
    """
    ok_all, blocked = True, False
    for i, chunk in enumerate(chunks):
        kb = main_keyboard(lang) if lang and i == len(chunks) - 1 else None
        ok, status, _ = _post_message_detailed(token, chat_id, chunk, "HTML", kb)
        if status == "blocked":
            return False, True
        if not ok:
            # HTML rejected (e.g. bad markup): retry once as plain text.
            ok2, status2, _ = _post_message_detailed(token, chat_id, _to_plain(chunk), None, kb)
            if status2 == "blocked":
                return False, True
            ok_all = ok_all and ok2
        else:
            ok_all = ok_all and ok
    return ok_all, blocked


def send_chunks(token: str, chat_id, chunks: list, lang=None) -> bool:
    ok, _ = send_chunks_detailed(token, chat_id, chunks, lang)
    return ok


def _send_to_user(token: str, user: dict, articles_fa: list, articles_en: list,
                  blocked: set) -> str:
    """Send one user's digest. Returns "sent" | "failed" | "blocked" |
    "skipped_blocked" | "no_news" | "skipped_no_interests"."""
    chat_id, lang = str(user.get("chat_id", "")), user.get("lang", "fa") or "fa"
    interests = [i for i in (user.get("interests", "") or "").split(",") if i]
    if not chat_id or not interests:
        return "skipped_no_interests"
    if chat_id in blocked:
        return "skipped_blocked"
    chunks = build_personal_digest_chunks(
        articles_fa if lang == "fa" else articles_en, interests, lang)
    if not chunks:
        ok, status, _ = _post_message_detailed(
            token, chat_id,
            "امروز خبری در حوزه‌های انتخابی تو پیدا نشد." if lang == "fa"
            else "No news found for your selected areas today.")
        return "blocked" if status == "blocked" else ("sent" if ok else "failed")
    ok, is_blocked = send_chunks_detailed(token, chat_id, chunks, lang)
    if is_blocked:
        return "blocked"
    logger.info("Sent digest (%s, interests=%s, %d messages)", lang, interests, len(chunks))
    return "sent" if ok else "failed"


def send_to_all_users(articles_fa: list, articles_en: list, users=None,
                      shard_index: int = 0, shard_count: int = 1,
                      offset: int | None = None, limit: int | None = None,
                      blocked_path=None) -> dict:
    """
    v2: send digests in parallel (SEND_WORKERS threads, default 5), with
    per-chat + global throttling, 429 retry_after handling and 403
    blocked-user collection. Blocked users are skipped on later runs via
    data/blocked_users.json (persisted here when new ones are found).

    `users` may be injected (tests / send_batch); otherwise read from Sheets.
    Sharding is applied here, so a matrix job only sends its own shard.
    Returns a stats dict: attempted/sent/failed/blocked/skipped_blocked/
    blocked_ids — also logged as a one-line summary.
    """
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not token:
        logger.error("No TELEGRAM_BOT_TOKEN")
        return {"attempted": 0, "sent": 0, "failed": 0, "blocked": 0,
                "skipped_blocked": 0, "blocked_ids": []}
    if users is None:
        users = SheetsDB().get_all_users()
    users = shard_users(users, shard_index, shard_count, offset, limit)
    blocked = load_blocked_users(blocked_path)
    stats = {"attempted": 0, "sent": 0, "failed": 0, "blocked": 0,
             "skipped_blocked": 0, "blocked_ids": []}
    newly_blocked = set()
    workers = max(1, int(os.environ.get("SEND_WORKERS", str(SEND_WORKERS)) or SEND_WORKERS))

    def work(user):
        return _send_to_user(token, user, articles_fa, articles_en, blocked)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(work, u): u for u in users}
        for f in as_completed(futs):
            user = futs[f]
            try:
                status = f.result()
            except Exception as e:
                logger.error("Send failed for user %s: %s", user.get("chat_id"), e)
                status = "failed"
            if status == "skipped_no_interests":
                continue
            stats["attempted"] += 1
            if status == "sent":
                stats["sent"] += 1
            elif status == "blocked":
                stats["blocked"] += 1
                newly_blocked.add(str(user.get("chat_id")))
                stats["blocked_ids"].append(str(user.get("chat_id")))
            elif status == "skipped_blocked":
                stats["skipped_blocked"] += 1
            else:
                stats["failed"] += 1
    if newly_blocked:
        save_blocked_users(blocked | newly_blocked, blocked_path)
        logger.info("Recorded %d newly blocked user(s) in %s",
                    len(newly_blocked), _blocked_path(blocked_path))
    logger.info("SEND SUMMARY: attempted=%d sent=%d failed=%d blocked=%d "
                "skipped_blocked=%d", stats["attempted"], stats["sent"],
                stats["failed"], stats["blocked"], stats["skipped_blocked"])
    return stats
