"""
test_open_call.py — competitions section = actionable open calls only.

Tara (2026-12-25): 🏆 مسابقات طراحی must show فراخوان / registration /
deadline news a designer can still act on, never winners/results/misc.
No real Telegram / Google / AI calls. The worker JS mirror is tested
separately with a mocked Node harness (see report); the fixtures here
are the same cases.
Run:  python -m pytest tests/test_open_call.py -q
  or:  python tests/test_open_call.py
"""
import os
import sys
import unittest
from datetime import datetime, timezone, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "dummy-token")

from collector import Article  # noqa: E402
from open_call import detect_brand, is_open_call, is_open_call_item, open_call_scores  # noqa: E402
from open_calls import merge_open_calls, parse_deadline, MAX_PER_LANG, TTL_DAYS  # noqa: E402
import ranking  # noqa: E402
import summarizer  # noqa: E402


class TestKeywordFilter(unittest.TestCase):
    def test_open_call_fa(self):
        self.assertTrue(is_open_call(
            "فراخوان مسابقه طراحی کارت تبریک فرماندار Alaska",
            "فرمانداری فراخوانی منتشر کرد. علاقمندان می‌توانند آثار خود را ارسال کنند. "
            "طرح برنده به عنوان کارت رسمی استفاده خواهد شد."))

    def test_open_call_fa_deadline_extended(self):
        self.assertTrue(is_open_call(
            "تمدید مهلت نرخ زمستانی ثبت‌نام در DIELINE Awards 2027",
            "مهلت استفاده از نرخ زمستانی برای شرکت در مسابقه تمدید شد. "
            "علاقه‌مندان تا جمعه ۸ ژانویه ۲۰۲۷ فرصت دارند آثار خود را ثبت کنند."))

    def test_open_call_en(self):
        self.assertTrue(is_open_call(
            "Call for entries: iF Design Award 2027",
            "Registration is now open. Submit your design before the entry deadline."))
        self.assertTrue(is_open_call(
            "Red Dot Design Award 2027 entries open",
            "Designers can now register; early bird deadline approaches."))

    def test_winners_fa_dropped(self):
        self.assertFalse(is_open_call(
            "برندگان جوایز EDGE Awards ۲۰۲۶ معرفی شدند",
            "جوایز اصلی را کسب کردند و مورد تقدیر هیئت داوران قرار گرفتند."))
        self.assertFalse(is_open_call(
            "دانش‌آموز Ipswich برنده مسابقه طراحی کارت کریسمس شد",
            "طرحی جشن‌واره‌ای برنده شد و توسط نماینده پارلمان برگزار گردید."))

    def test_winners_en_dropped(self):
        self.assertFalse(is_open_call(
            "2026 Heritage Calgary Award winners announced", ""))
        self.assertFalse(is_open_call(
            "Meet the 2026 Brick in Architecture Award winners", ""))

    def test_misc_and_no_signal_dropped(self):
        # No positive signal => not shown, however competition-y.
        self.assertFalse(is_open_call(
            "انتشار اطلاعات مطبوعاتی عمومی رویداد Red Dot Design Award",
            "اطلاعات رسمی و عمومی مطبوعاتی درباره رویداد منتشر شد."))
        self.assertFalse(is_open_call("2027 NYX Design Awards - Designboom", ""))
        # Public voting is not designer registration.
        self.assertFalse(is_open_call("Foiling Awards Edition X - Public voting now open", ""))

    def test_closed_registration_dropped(self):
        self.assertFalse(is_open_call(
            "ثبت‌نام مسابقه طراحی به پایان رسید",
            "مهلت ارسال آثار تمام شد و نتایج به‌زودی اعلام می‌شود."))
        self.assertFalse(is_open_call(
            "Design Award registration closed",
            "Entries closed; winners will be announced at the ceremony."))

    def test_scores_separate_real_cache_cases(self):
        pos, neg = open_call_scores("فراخوان مسابقه طراحی", "آثار خود را ارسال کنند")
        self.assertGreater(pos, neg)
        pos, neg = open_call_scores("برندگان مسابقه معرفی شدند", "")
        self.assertEqual(pos, 0)
        self.assertGreaterEqual(neg, 6)


class TestLayeredItemVerdict(unittest.TestCase):
    def test_old_cache_without_flag_uses_keywords(self):
        old = {"title": "فراخوان جایزه طراحی محصول", "summary": "ثبت‌نام آغاز شد.",
               "category": "مسابقات طراحی"}
        self.assertTrue(is_open_call_item(old))
        old_winners = {"title": "برندگان جایزه طراحی معرفی شدند", "summary": ""}
        self.assertFalse(is_open_call_item(old_winners))

    def test_ai_flag_true_keeps_neutral_item(self):
        item = {"title": "جایزه طراحی صنعتی ۲۰۲۷", "summary": "دوره جدید برگزار می‌شود.",
                "is_open_call": True, "deadline": "15 March 2027"}
        self.assertTrue(is_open_call_item(item))

    def test_winners_veto_beats_ai_flag(self):
        item = {"title": "برندگان Red Dot معرفی شدند", "summary": "نتایج اعلام شد.",
                "is_open_call": True}
        self.assertFalse(is_open_call_item(item))


class TestRanking(unittest.TestCase):
    def _art(self, title, source="Dezeen", hours=2, summary=""):
        return Article(title=title, url=f"https://example.com/{abs(hash(title)) % 10**8}",
                       source=source,
                       published=datetime.now(timezone.utc) - timedelta(hours=hours),
                       summary=summary or "Some summary text about this design story.")

    def test_open_call_beats_winners_and_ordinary(self):
        call = self._art("Call for entries: Design Award 2027, deadline approaching", hours=20)
        winners = self._art("Design Award 2026 winners announced", hours=1)
        ordinary = self._art("Ordinary chair launch", hours=1)
        self.assertGreater(ranking.score_article(call), ranking.score_article(ordinary))
        self.assertGreater(ranking.score_article(ordinary), ranking.score_article(winners))

    def test_brand_open_call_boost(self):
        # Brand calls (IDA/A'/iF/Red Dot submenu) must not be crowded
        # out of the top-40 by generic open calls.
        brand = self._art("Call for entries: Red Dot Design Award 2027, registration open")
        generic = self._art("Call for entries: Some Design Award 2027, registration open")
        self.assertGreater(ranking.score_article(brand), ranking.score_article(generic))

    def test_competitions_feed_source_bonus(self):
        a = self._art("A new design competition for students", source="Dezeen Competitions")
        b = self._art("A new design competition for students", source="Dezeen")
        self.assertGreater(ranking.score_article(a), ranking.score_article(b))


class TestSummarizerFields(unittest.TestCase):
    def _batch(self):
        return [Article(title="Call for entries: X Design Award 2027",
                        url="https://example.com/1", source="Dezeen",
                        summary="Registration open until 15 March 2027."),
                Article(title="X Design Award winners announced",
                        url="https://example.com/2", source="Dezeen",
                        summary="The winners were revealed at a ceremony.")]

    def test_apply_results_sets_flag_and_deadline(self):
        batch = self._batch()
        results = [
            {"id": 1, "title_fa": "فراخوان جایزه طراحی X آغاز شد",
             "summary": "مهلت ثبت‌نام تا ۱۵ مارس ۲۰۲۷ است و طراحان می‌توانند آثار خود را ارسال کنند.",
             "keywords": ["فراخوان"], "category": "مسابقات طراحی", "importance": "بالا",
             "is_open_call": True, "deadline": "15 March 2027"},
            {"id": 2, "title_fa": "برندگان جایزه طراحی X معرفی شدند",
             "summary": "برندگان در مراسم اهدای جایزه معرفی شدند و طرح‌های برنده به نمایش درآمدند.",
             "keywords": ["برندگان"], "category": "جوایز طراحی", "importance": "پایین",
             "is_open_call": False, "deadline": "15 March 2027"},
        ]
        out, matched, failed = summarizer._apply_results(batch, results, "fa")
        self.assertEqual((matched, failed), (2, []))
        self.assertTrue(out[0].is_open_call)
        self.assertEqual(out[0].deadline, "15 March 2027")
        self.assertFalse(out[1].is_open_call)
        self.assertEqual(out[1].deadline, "")  # deadline cleared for non-calls

    def test_missing_flag_falls_back_to_keywords(self):
        batch = self._batch()
        results = [
            {"id": 1, "title_fa": "فراخوان جایزه طراحی X",
             "summary": "ثبت‌نام آغاز شده است و طراحان می‌توانند در این رقابت شرکت کنند.",
             "keywords": [], "category": "مسابقات طراحی", "importance": "متوسط"},
            {"id": 2, "title_fa": "برندگان جایزه طراحی X",
             "summary": "برندگان معرفی شدند و جوایز در مراسم اهدا شد و تقدیر به عمل آمد.",
             "keywords": [], "category": "جوایز طراحی", "importance": "پایین"},
        ]
        out, matched, _ = summarizer._apply_results(batch, results, "fa")
        self.assertEqual(matched, 2)
        self.assertTrue(out[0].is_open_call)
        self.assertFalse(out[1].is_open_call)

    def test_fallback_without_ai_flags_open_call(self):
        fb = summarizer._fallback(self._batch()[0], "fa")
        self.assertTrue(fb["is_open_call"])
        self.assertEqual(fb["deadline"], "")
        fb2 = summarizer._fallback(self._batch()[1], "fa")
        self.assertFalse(fb2["is_open_call"])

    def test_article_roundtrip_and_old_cache_compat(self):
        a = self._batch()[0]
        a.is_open_call, a.deadline = True, "15 March 2027"
        b = Article.from_dict(a.to_dict())
        self.assertTrue(b.is_open_call)
        self.assertEqual(b.deadline, "15 March 2027")
        old = {"title": "t", "url": "u", "source": "s", "published": None,
               "summary": "", "keywords": [], "category": "مسابقات طراحی",
               "importance": "متوسط"}
        c = Article.from_dict(old)  # pre-2026-12-25 cache: no new fields
        self.assertFalse(c.is_open_call)
        self.assertEqual(c.deadline, "")


class TestBrandDetection(unittest.TestCase):
    """Competitions submenu: IDA / A' Award / iF / Red Dot / سایر."""

    def test_ida(self):
        self.assertEqual(detect_brand("International Design Awards 2027 call for entries"), "ida")
        self.assertEqual(detect_brand("IDA 2027 design awards registration open"), "ida")
        self.assertEqual(detect_brand({"title": "فراخوان طراحی محصول",
                                       "url": "https://idesignawards.com/enter",
                                       "source": "x", "summary": ""}), "ida")
        self.assertEqual(detect_brand("فراخوان جایزه آی‌دی‌ای آغاز شد"), "ida")

    def test_aaward(self):
        self.assertEqual(detect_brand("A' Design Award 2027 call for entries"), "aaward")
        self.assertEqual(detect_brand("A’ Design Award entries open"), "aaward")  # curly '
        self.assertEqual(detect_brand("A Design Award 2027 registration open"), "aaward")
        self.assertEqual(detect_brand({"title": "فراخوان طراحی",
                                       "url": "https://adesignaward.com/x",
                                       "source": "x", "summary": ""}), "aaward")
        self.assertEqual(detect_brand("فراخوان ای دیزاین آغاز شد"), "aaward")

    def test_if(self):
        self.assertEqual(detect_brand("iF DESIGN AWARD 2027 registration open"), "if")
        self.assertEqual(detect_brand("Call for entries: iF Design Award"), "if")
        self.assertEqual(detect_brand({"title": "فراخوان طراحی",
                                       "url": "https://ifdesign.com/en/award",
                                       "source": "x", "summary": ""}), "if")
        self.assertEqual(detect_brand("ثبت‌نام جایزه آی‌اف آغاز شد"), "if")

    def test_reddot(self):
        self.assertEqual(detect_brand("Red Dot Design Award 2027 registration deadline"), "reddot")
        self.assertEqual(detect_brand({"title": "فراخوان طراحی",
                                       "url": "https://www.red-dot.org/award",
                                       "source": "x", "summary": ""}), "reddot")
        self.assertEqual(detect_brand("فراخوان رد دات آغاز شد"), "reddot")
        self.assertEqual(detect_brand("فراخوان جایزه نقطه قرمز آغاز شد"), "reddot")

    def test_false_positives_are_other(self):
        # سایر مسابقات = none of the four brands.
        self.assertIsNone(detect_brand("Florida design award call for entries"))  # not IDA
        self.assertIsNone(detect_brand("Ida won a prize for her chair design"))    # a person
        self.assertIsNone(detect_brand("جایزه بین‌المللی طراحی فراخوان داد"))     # ambiguous fa
        self.assertIsNone(detect_brand("She won a design award yesterday"))       # generic
        self.assertIsNone(detect_brand("If design award winners are announced, celebrate"))  # English "if"
        self.assertIsNone(detect_brand("نقطه قرمز روی دیوار گالری دیده شد"))     # generic red dot
        self.assertIsNone(detect_brand("فراخوان مسابقه طراحی کارت تبریک فرماندار Alaska"))

    def test_title_brand_wins_over_summary_mention(self):
        item = {"title": "فراخوان Red Dot آغاز شد", "url": "https://e.com/1",
                "source": "Dezeen",
                "summary": "این جایزه در کنار iF Design Award از معتبرترین جوایز طراحی است."}
        self.assertEqual(detect_brand(item), "reddot")

    def test_collector_brand_query_window(self):
        import collector
        self.assertEqual(collector._lookback_hours_for_query('"Red Dot" when:7d'), 7 * 24)
        self.assertEqual(collector._lookback_hours_for_query("industrial design when:2d"),
                         collector.LOOKBACK_HOURS)
        self.assertEqual(collector._lookback_hours_for_query("no window"),
                         collector.LOOKBACK_HOURS)


def _call(url, title="فراخوان مسابقه طراحی محصول", deadline="", importance="متوسط",
          category="مسابقات طراحی", summary="ثبت‌نام آغاز شد، آثار خود را ارسال کنید."):
    return {"title": title, "url": url, "source": "Dezeen", "published": None,
            "summary": summary, "keywords": [], "category": category,
            "importance": importance, "is_open_call": True, "deadline": deadline}


class TestParseDeadline(unittest.TestCase):
    def test_formats(self):
        from datetime import date
        self.assertEqual(parse_deadline("15 March 2027"), date(2027, 3, 15))
        self.assertEqual(parse_deadline("March 15, 2027"), date(2027, 3, 15))
        self.assertEqual(parse_deadline("2027-03-15"), date(2027, 3, 15))
        self.assertEqual(parse_deadline("مهلت تا ۱۵ مارس ۲۰۲۷"), date(2027, 3, 15))
        self.assertEqual(parse_deadline("۱ فروردین ۱۴۰۳"), date(2024, 3, 20))
        self.assertEqual(parse_deadline("۱۵ اسفند ۱۴۰۴"), date(2026, 3, 6))

    def test_unparseable_is_none(self):
        self.assertIsNone(parse_deadline(""))
        self.assertIsNone(parse_deadline("به‌زودی"))
        self.assertIsNone(parse_deadline("15 March"))  # no year: conservative


class TestPersistentOpenCalls(unittest.TestCase):
    NOW = datetime(2026, 12, 25, tzinfo=timezone.utc)

    def test_merge_accumulates_and_dedupes_by_url(self):
        day1 = merge_open_calls({}, {"fa": [_call("https://e.com/1")]}, now=self.NOW)
        self.assertEqual(len(day1["fa"]), 1)
        self.assertEqual(day1["fa"][0]["first_seen"], self.NOW.isoformat())
        later = self.NOW + timedelta(days=3)
        updated = _call("https://e.com/1", title="فراخوان مسابقه طراحی محصول — تمدید مهلت",
                        deadline="15 March 2027")
        day4 = merge_open_calls(day1, {"fa": [updated, _call("https://e.com/2")]}, now=later)
        self.assertEqual(len(day4["fa"]), 2)
        one = [i for i in day4["fa"] if i["url"].endswith("/1")][0]
        self.assertEqual(one["first_seen"], self.NOW.isoformat())  # kept
        self.assertEqual(one["last_seen"], later.isoformat())      # updated
        self.assertEqual(one["deadline"], "15 March 2027")

    def test_winners_and_misc_never_enter(self):
        winners = _call("https://e.com/w", title="برندگان جایزه طراحی معرفی شدند",
                        summary="برندگان در مراسم اهدای جایزه معرفی شدند.")
        misc = _call("https://e.com/m", title="اطلاعات مطبوعاتی Red Dot",
                     summary="اطلاعات عمومی منتشر شد.")
        misc["is_open_call"] = False
        out = merge_open_calls({}, {"fa": [winners, misc]}, now=self.NOW)
        self.assertEqual(out["fa"], [])

    def test_prune_by_passed_deadline_keeps_deadline_day(self):
        past = _call("https://e.com/past", deadline="20 December 2026")
        today = _call("https://e.com/today", deadline="25 December 2026")
        future = _call("https://e.com/future", deadline="15 March 2027")
        out = merge_open_calls({}, {"fa": [past, today, future]}, now=self.NOW)
        self.assertEqual([i["url"] for i in out["fa"]],
                         ["https://e.com/today", "https://e.com/future"])

    def test_prune_by_ttl_only_without_parseable_deadline(self):
        old = _call("https://e.com/old")
        old["first_seen"] = (self.NOW - timedelta(days=TTL_DAYS + 1)).isoformat()
        old_dated = _call("https://e.com/old-dated", deadline="15 March 2027")
        old_dated["first_seen"] = old["first_seen"]
        fresh = _call("https://e.com/fresh")
        fresh["first_seen"] = (self.NOW - timedelta(days=TTL_DAYS - 1)).isoformat()
        existing = {"fa": [old, old_dated, fresh], "en": []}
        out = merge_open_calls(existing, {}, now=self.NOW)
        self.assertEqual({i["url"] for i in out["fa"]},
                         {"https://e.com/old-dated", "https://e.com/fresh"})

    def test_unparseable_deadline_survives_until_ttl(self):
        item = _call("https://e.com/x", deadline="به‌زودی اعلام می‌شود")
        out = merge_open_calls({}, {"fa": [item]}, now=self.NOW)
        self.assertEqual(len(out["fa"]), 1)

    def test_cap_and_lang_separation(self):
        many = [_call(f"https://e.com/{i}") for i in range(MAX_PER_LANG + 10)]
        en_call = _call("https://e.com/en", title="Call for entries: Design Award",
                        summary="Registration is now open, submit your design.",
                        category="Design Awards", importance="High")
        out = merge_open_calls({}, {"fa": many, "en": [en_call]}, now=self.NOW)
        self.assertEqual(len(out["fa"]), MAX_PER_LANG)
        self.assertEqual([i["url"] for i in out["en"]], ["https://e.com/en"])
        # fa merge must not wipe en (en not enriched that day)
        out2 = merge_open_calls(out, {"fa": [_call("https://e.com/new")]},
                                now=self.NOW + timedelta(days=1))
        self.assertEqual(len(out2["en"]), 1)

    def test_soonest_deadline_sorts_first(self):
        far = _call("https://e.com/far", deadline="15 March 2027", importance="بالا")
        soon = _call("https://e.com/soon", deadline="10 January 2027", importance="پایین")
        nodate = _call("https://e.com/nodate", importance="بالا")
        out = merge_open_calls({}, {"fa": [far, nodate, soon]}, now=self.NOW)
        self.assertEqual([i["url"] for i in out["fa"]],
                         ["https://e.com/soon", "https://e.com/far", "https://e.com/nodate"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
