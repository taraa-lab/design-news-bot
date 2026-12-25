"""
open_call.py — is this competition/award item an ACTIONABLE open call?

Tara's requirement (2026-12-25): the 🏆 مسابقات طراحی section must only
contain things a designer can still register for / enter — calls for
entries (فراخوان), registration openings, deadlines, how to participate.
Winners, results, ceremonies and other misc competition news belong in
the daily digest only, never in the competitions section.

This module is the Python side of that decision (ranking + summarizer
fallback). worker/worker.js contains a line-for-line mirror
(isOpenCallItem) for filtering the cache at tap time — KEEP THE TWO
PATTERN LISTS IN SYNC.

Scoring: bilingual (fa/en) keyword patterns over title (x2) + summary.
An item is an open call only if positive signals exist, reach a minimum
strength, and outweigh negative (winners/results/closed) signals.
No positive signal => not an open call, however competition-y it looks
(e.g. "General press information on the Red Dot Design Award").
"""
import re

# (pattern, weight) — strong=3, medium=2, weak=1. Each pattern counts
# once per field. Overlapping patterns intentionally stack (e.g.
# "برندگان ... معرفی شدند" is unambiguously a results story).
POSITIVE_PATTERNS = [
    # ── Persian: strong ──
    (r"فراخوان", 3),
    (r"مهلت\s*(ارسال|ثبت نام|شرکت|پذیرش)", 3),
    (r"تمدید مهلت|آخرین مهلت|مهلت نهایی", 3),
    (r"ارسال آثار|ارسال اثر|پذیرش آثار|ثبت آثار", 3),
    (r"دعوت به شرکت|دعوت از طراحان", 3),
    (r"ثبت نام[^.]{0,40}(آغاز|شروع|باز شد|باز است)", 3),
    (r"(آغاز|شروع)\s*(ثبت نام|پذیرش آثار|ارسال آثار)", 3),
    # ── English: strong ──
    (r"call for (entries|submissions|designs|proposals|applications)", 3),
    (r"open call", 3),
    (r"(entries|registration|submissions) (are |is )?(now )?open", 3),
    (r"now accepting (entries|submissions|applications)|accepting entries", 3),
    (r"submit your (design|entry|entries|work|project)", 3),
    (r"apply now|enter now|register now", 3),
    (r"(entry|submission|registration) deadline|deadline (extended|approaching|for entries)", 3),
    # ── Persian: medium ──
    (r"ثبت نام|نام نویسی", 2),
    (r"مهلت", 2),
    (r"آثار[^.]{0,40}(ارسال|ثبت)\s*(کنند|کنید|شود|می شود)", 2),
    (r"شرکت کنید|برای شرکت در", 2),
    (r"(مسابقه|رقابت)[^.]{0,30}برگزار می (شود|کند)", 2),
    # ── English: medium ──
    (r"how to enter|entry fee|early bird|last chance to enter|final call", 2),
    (r"registration|deadline", 2),
    (r"(launches|announces|opens)[^.]{0,40}(competition|award|call for)", 2),
    # ── weak (never enough on their own: minimum positive score is 2) ──
    (r"شرکت در (مسابقه|رقابت|جایزه)", 1),
    (r"participate|take part", 1),
]

NEGATIVE_PATTERNS = [
    # ── Persian: strong (winners / results / closed) ──
    (r"برندگان", 3),
    (r"برنده\s*(شد|شدند|مسابقه|جایزه|رقابت)", 3),
    (r"اعلام (نتایج|برندگان)|نتایج[^.]{0,30}اعلام|برندگان[^.]{0,40}(معرفی|اعلام|مشخص)", 3),
    (r"کسب (جایزه|جوایز|مدال|عنوان)|مدال (طلا|نقره|برنز)", 3),
    (r"جایزه[^.]{0,30}دریافت|به پیروزی رسید|پیروزی[^.]{0,30}در (مسابقه|رقابت)", 3),
    (r"مراسم (اهدای|اعلام)|اهدای جوایز", 3),
    (r"(ثبت نام|مهلت|پذیرش آثار|ارسال آثار)[^.]{0,40}(به پایان|تمام شد|گذشت|پایان یافت)", 3),
    # ── English: strong ──
    (r"winners? (announced|revealed|named)|announces? (the )?winners", 3),
    (r"results announced|shortlist(ed)? (announced|revealed)|finalists announced", 3),
    (r"award ceremony|\bceremony\b", 3),
    (r"entries closed|registration closed|submissions closed|deadline (has )?passed|no longer accepting", 3),
    # ── medium ──
    (r"برنده|برگزیده|برگزیدگان|انتخاب شد|تقدیر", 2),
    (r"\bwinner|\bwinners|award-winning|\bwon\b|\bwins\b|shortlist|finalists|honou?red", 2),
    # ── weak ──
    (r"نتایج|\bresults\b", 1),
]

_POS = [(re.compile(p, re.I), w) for p, w in POSITIVE_PATTERNS]
_NEG = [(re.compile(p, re.I), w) for p, w in NEGATIVE_PATTERNS]

MIN_POSITIVE = 2


def _normalize(text: str) -> str:
    """ZWNJ -> space (ثبت‌نام == ثبت نام), Arabic ي/ك -> Persian ی/ک."""
    t = (text or "").lower()
    return t.replace("\u200c", " ").replace("ي", "ی").replace("ك", "ک")


def open_call_scores(title: str, summary: str = ""):
    """Return (positive, negative) keyword scores. Title counts double."""
    pos = neg = 0
    for text, mult in ((_normalize(title), 2), (_normalize(summary), 1)):
        if not text:
            continue
        pos += mult * sum(w for rx, w in _POS if rx.search(text))
        neg += mult * sum(w for rx, w in _NEG if rx.search(text))
    return pos, neg


def is_open_call(title: str, summary: str = "") -> bool:
    """Keyword verdict: actionable call/registration/deadline, not misc."""
    pos, neg = open_call_scores(title, summary)
    return pos >= MIN_POSITIVE and pos > neg


def is_open_call_item(article) -> bool:
    """
    Verdict for a cache article (dict or Article-like object).

    Layered: the AI's is_open_call flag (new caches) OR the keyword
    verdict (old caches / AI false negatives) — but a clear
    winners/results signal vetoes both, so an AI mistake can never put
    a winners announcement in the competitions section.
    """
    if isinstance(article, dict):
        title = article.get("title") or ""
        summary = article.get("summary") or ""
        flag = article.get("is_open_call")
    else:
        title = getattr(article, "title", "") or ""
        summary = getattr(article, "summary", "") or ""
        flag = getattr(article, "is_open_call", None)
    pos, neg = open_call_scores(title, summary)
    if neg >= 6 and neg > pos:
        return False
    if flag is True:
        return True
    return pos >= MIN_POSITIVE and pos > neg
