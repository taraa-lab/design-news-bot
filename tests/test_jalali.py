"""
tests/test_jalali.py — Jalali (Hijri Shamsi) dates + Tehran time.

Covers src/jalali.py (shared module), the deadline display in
sender.item_block, and the digest header. Conversion vectors are
verified against the ICU Persian calendar (Node Intl,
fa-IR-u-ca-persian) — not against the implementation itself.

Run:  python -m unittest tests.test_jalali -v
"""
import os
import sys
import unittest
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

os.environ.setdefault("SEND_PER_CHAT_INTERVAL", "0")
os.environ.setdefault("SEND_GLOBAL_INTERVAL", "0")
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "dummy-token")

import jalali  # noqa: E402
from jalali import (format_date, format_deadline, gregorian_to_jalali,  # noqa: E402
                    jalali_to_gregorian, tehran_now, TEHRAN_TZ)
from open_calls import parse_deadline  # noqa: E402
from collector import Article  # noqa: E402
import sender  # noqa: E402

# (Gregorian) -> (Jalali). Verified against ICU (fa-IR-u-ca-persian).
VECTORS = {
    (2026, 12, 28): (1405, 10, 7),
    (2026, 3, 20): (1404, 12, 29),
    (2026, 3, 21): (1405, 1, 1),
    (2025, 3, 20): (1403, 12, 30),
    (2025, 3, 19): (1403, 12, 29),
    (2025, 3, 21): (1404, 1, 1),
    (2024, 3, 20): (1403, 1, 1),
    (2024, 3, 19): (1402, 12, 29),
    (2023, 3, 21): (1402, 1, 1),
    (2027, 3, 21): (1406, 1, 1),
    (2027, 1, 15): (1405, 10, 25),
    (2027, 2, 3): (1405, 11, 14),
    (2027, 3, 15): (1405, 12, 24),
    (2027, 4, 2): (1406, 1, 13),
    (2027, 5, 14): (1406, 2, 24),
    (2026, 1, 1): (1404, 10, 11),
    (2000, 1, 1): (1378, 10, 11),
    (2026, 6, 21): (1405, 3, 31),
    (2026, 9, 23): (1405, 7, 1),
    (2030, 3, 20): (1408, 12, 30),
}


class TestConversionVectors(unittest.TestCase):
    def test_known_dates(self):
        for greg, jal in VECTORS.items():
            self.assertEqual(gregorian_to_jalali(*greg), jal, f"Gregorian {greg}")

    def test_nowruz_boundary(self):
        # 1405 starts 2026-03-21; the day before is the last day of 1404.
        self.assertEqual(gregorian_to_jalali(2026, 3, 21), (1405, 1, 1))
        self.assertEqual(gregorian_to_jalali(2026, 3, 20), (1404, 12, 29))

    def test_esfand_29_vs_30_leap_years(self):
        # 1403 is a Jalali leap year (Esfand has 30 days); 1404 is not (29).
        self.assertEqual(gregorian_to_jalali(2025, 3, 20), (1403, 12, 30))
        self.assertEqual(gregorian_to_jalali(2026, 3, 20), (1404, 12, 29))

    def test_jalali_to_gregorian(self):
        self.assertEqual(jalali_to_gregorian(1405, 1, 1), date(2026, 3, 21))
        self.assertEqual(jalali_to_gregorian(1403, 12, 30), date(2025, 3, 20))
        self.assertEqual(jalali_to_gregorian(1404, 12, 29), date(2026, 3, 20))

    def test_roundtrip_sweep(self):
        # Every day over three years, both directions agree.
        day = date(2024, 1, 1)
        for _ in range(3 * 366):
            jy, jm, jd = gregorian_to_jalali(day.year, day.month, day.day)
            self.assertEqual(jalali_to_gregorian(jy, jm, jd), day)
            day += timedelta(days=1)


class TestTehranTime(unittest.TestCase):
    def test_offset_is_330_and_no_dst(self):
        # Iran has had no DST since 2022: summer and winter offsets agree.
        for month in (1, 6):
            dt = datetime(2026, month, 15, 12, 0, tzinfo=timezone.utc)
            self.assertEqual(dt.astimezone(TEHRAN_TZ).utcoffset(),
                             timedelta(hours=3, minutes=30))

    def test_utc_to_tehran_conversion(self):
        dt = datetime(2026, 6, 15, 12, 0, tzinfo=timezone.utc)
        local = dt.astimezone(TEHRAN_TZ)
        self.assertEqual((local.hour, local.minute), (15, 30))
        dt = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(dt.astimezone(TEHRAN_TZ).hour, 15)

    def test_tehran_now_is_tehran(self):
        now = tehran_now()
        self.assertEqual(now.utcoffset(), timedelta(hours=3, minutes=30))
        self.assertEqual(now.tzinfo.key if hasattr(now.tzinfo, "key") else "",
                         "Asia/Tehran")


class TestFormatDate(unittest.TestCase):
    def test_fa_is_jalali_with_persian_digits(self):
        dt = datetime(2026, 12, 28, 8, 0, tzinfo=timezone.utc)
        self.assertEqual(format_date("fa", dt), "دوشنبه ۷ دی ۱۴۰۵")

    def test_fa_midnight_boundary_uses_tehran_day(self):
        # 2026-12-27 22:00 UTC is already 2026-12-28 01:30 in Tehran.
        dt = datetime(2026, 12, 27, 22, 0, tzinfo=timezone.utc)
        self.assertEqual(format_date("fa", dt), "دوشنبه ۷ دی ۱۴۰۵")

    def test_en_is_gregorian_unchanged(self):
        dt = datetime(2026, 12, 28, 8, 0, tzinfo=timezone.utc)
        self.assertEqual(format_date("en", dt), "Mon, 28 Dec 2026")


class TestFormatDeadline(unittest.TestCase):
    def test_fa_gregorian_source_gets_jalali_plus_original(self):
        self.assertEqual(
            format_deadline("15 January 2027", "fa", parse_deadline("15 January 2027")),
            "۲۵ دی ۱۴۰۵ (15 January 2027)")
        self.assertEqual(
            format_deadline("15 March 2027", "fa", parse_deadline("15 March 2027")),
            "۲۴ اسفند ۱۴۰۵ (15 March 2027)")

    def test_fa_iso_source(self):
        self.assertEqual(
            format_deadline("2027-02-03", "fa", parse_deadline("2027-02-03")),
            "۱۴ بهمن ۱۴۰۵ (2027-02-03)")

    def test_fa_already_jalali_has_no_parentheses(self):
        self.assertEqual(
            format_deadline("۱۵ اسفند ۱۴۰۴", "fa", parse_deadline("۱۵ اسفند ۱۴۰۴")),
            "۱۵ اسفند ۱۴۰۴")

    def test_fa_unparseable_is_unchanged(self):
        # No year in the text: never invent a date.
        self.assertEqual(format_deadline("January 10", "fa", None), "January 10")
        self.assertEqual(format_deadline("۱۰ ژانویه", "fa", None), "۱۰ ژانویه")

    def test_en_is_unchanged(self):
        self.assertEqual(
            format_deadline("15 January 2027", "en", parse_deadline("15 January 2027")),
            "15 January 2027")
        self.assertEqual(format_deadline("January 10", "en", None), "January 10")


def _call_article(deadline):
    return Article(title="فراخوان نمونه", url="https://example.com/call",
                   source="Test", published=datetime.now(timezone.utc),
                   summary="خلاصه نمونه.", category="مسابقات طراحی",
                   importance="بالا", is_open_call=True, deadline=deadline)


class TestDigestDeadlineLine(unittest.TestCase):
    def test_item_block_fa_shows_jalali_deadline(self):
        block = sender.item_block(_call_article("15 January 2027"), "fa")
        self.assertIn("⏰ مهلت: ۲۵ دی ۱۴۰۵ (15 January 2027)", block)

    def test_item_block_en_shows_gregorian_deadline(self):
        block = sender.item_block(_call_article("15 January 2027"), "en")
        self.assertIn("⏰ Deadline: 15 January 2027", block)
        self.assertNotIn("دی", block)

    def test_item_block_fa_unparseable_deadline_unchanged(self):
        block = sender.item_block(_call_article("January 10"), "fa")
        self.assertIn("⏰ مهلت: January 10", block)

    def test_digest_header_fa_is_jalali(self):
        a = Article(title="خبر", url="https://example.com/1", source="Test",
                    published=datetime.now(timezone.utc), summary="خلاصه",
                    category="طراحی محصول", importance="بالا")
        chunks = sender.build_personal_digest_chunks([a], ["product"], "fa")
        self.assertTrue(chunks)
        # Header carries a Jalali month name and Persian digits, never a
        # Gregorian month name.
        self.assertRegex(chunks[0], "دی|بهمن|اسفند|فروردین|اردیبهشت|خرداد|"
                                    "تیر|مرداد|شهریور|مهر|آبان|آذر")
        self.assertNotIn("Dec", chunks[0])


if __name__ == "__main__":
    unittest.main()
