"""
jalali.py — Jalali (Hijri Shamsi) dates + Tehran time, dependency-free.

Shared by the Python pipeline (digest header in sender.py, deadline
lines, deadline parsing in open_calls.py) and mirrored in
worker/worker.js (gregorianToJalali / formatDeadline / formatUpdated)
— keep the two in sync. The test vectors in tests/test_jalali.py and
the mocked worker harness use the same fixed Gregorian dates, verified
against the ICU Persian calendar (Node Intl, fa-IR-u-ca-persian).

Display rules (Tara, 2026-12-28):
  * Persian (fa) output: dates in Jalali with Persian month names and
    Persian digits, e.g. «۷ دی ۱۴۰۵». A parseable Gregorian-source
    deadline shows the Jalali date with the original Gregorian text in
    parentheses, e.g. «۲۵ دی ۱۴۰۵ (15 January 2027)».
  * English (en) output: Gregorian dates, unchanged — English users
    expect them. Only times are converted to Tehran time and labelled.
  * Parsing/expiry logic always works on the underlying Gregorian
    date (see open_calls.parse_deadline); only the display text
    changes here. Unparseable deadline text is returned unchanged —
    a date is never invented.

Tehran time uses zoneinfo Asia/Tehran, not a fixed +3:30 offset.
Iran has had no DST since 2022, but the zone database — not a
constant — is the source of truth, so a future rule change is picked
up automatically. If zoneinfo data is unavailable (minimal builds),
fall back to a fixed +3:30 offset.
"""
from datetime import date, datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
    TEHRAN_TZ = ZoneInfo("Asia/Tehran")
except Exception:  # pragma: no cover - minimal environments only
    TEHRAN_TZ = timezone(timedelta(hours=3, minutes=30))

JALALI_MONTHS = ["فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
                 "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"]
# datetime.weekday() order: Monday first.
WEEKDAYS_FA = ["دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه",
               "شنبه", "یکشنبه"]


def gregorian_to_jalali(gy, gm, gd):
    """Gregorian (y, m, d) -> Jalali (y, m, d). Standard arithmetic
    algorithm; verified against the ICU Persian calendar."""
    g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    gy2 = gy + 1 if gm > 2 else gy
    days = 355666 + (365 * gy) + ((gy2 + 3) // 4) - ((gy2 + 99) // 100) \
        + ((gy2 + 399) // 400) + gd + g_d_m[gm - 1]
    jy = -1595 + 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm, jd = 1 + days // 31, 1 + days % 31
    else:
        jm, jd = 7 + (days - 186) // 30, 1 + (days - 186) % 30
    return jy, jm, jd


def jalali_to_gregorian(jy, jm, jd):
    """Jalali (y, m, d) -> Gregorian date. Standard arithmetic algorithm
    (inverse of gregorian_to_jalali)."""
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


def fa_digits(s) -> str:
    """Latin digits -> Persian digits."""
    return str(s).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def tehran_now() -> datetime:
    """Current time in Asia/Tehran (timezone-aware)."""
    return datetime.now(TEHRAN_TZ)


def _to_tehran(dt) -> datetime:
    """Any datetime -> Tehran wall time. Aware values are converted;
    naive values are treated as UTC (pipeline timestamps are UTC)."""
    if dt is None:
        return tehran_now()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(TEHRAN_TZ)


def format_date(lang: str, dt=None) -> str:
    """Digest-header date. fa: «دوشنبه ۷ دی ۱۴۰۵»; en: «Mon, 28 Dec 2026»."""
    dt = _to_tehran(dt)
    if lang == "fa":
        jy, jm, jd = gregorian_to_jalali(dt.year, dt.month, dt.day)
        return f"{WEEKDAYS_FA[dt.weekday()]} {fa_digits(jd)} " \
               f"{JALALI_MONTHS[jm - 1]} {fa_digits(jy)}"
    return dt.strftime("%a, %d %b %Y")


def is_jalali_text(text) -> bool:
    """True when the text already names a Jalali month (so the deadline
    was written in Jalali and needs no Gregorian original alongside)."""
    t = str(text or "")
    return any(name in t for name in JALALI_MONTHS)


def format_deadline(text, lang: str, parsed=None) -> str:
    """Display text for an open-call / CFP deadline.

    `parsed` is the date returned by open_calls.parse_deadline (or
    None when the text has no parseable year). fa: a parseable
    Gregorian-source deadline becomes «۲۵ دی ۱۴۰۵ (15 January 2027)»;
    already-Jalali text becomes just «۱۵ اسفند ۱۴۰۴»; unparseable
    text is returned unchanged. en: the original text, unchanged.
    """
    if not text:
        return ""
    text = str(text)
    if lang != "fa" or parsed is None:
        return text
    jy, jm, jd = gregorian_to_jalali(parsed.year, parsed.month, parsed.day)
    jalali = f"{fa_digits(jd)} {JALALI_MONTHS[jm - 1]} {fa_digits(jy)}"
    if is_jalali_text(text):
        return jalali
    return f"{jalali} ({text.strip()})"
