"""
test_cfp.py — Call for Papers section = actionable CFPs only.

Tara (2026-12-27): 📝 فراخوان مقالات must show conference + journal /
special-issue calls a researcher can still submit a paper to — never
winners/results, closed calls or misc conference news. No real
Telegram / Google / AI calls. The worker JS mirror is tested
separately with a mocked Node harness; the fixtures here are the
same cases.
Run:  python -m pytest tests/test_cfp.py -q
  or:  python tests/test_cfp.py
"""
import os
import sys
import unittest
from datetime import datetime, timezone, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "dummy-token")

from cfp import (  # noqa: E402
    is_cfp, is_cfp_item, classify_cfp_kind, cfp_scores,
    merge_cfp, parse_deadline, MAX_PER_LANG, TTL_DAYS,
)

NOW = datetime(2026, 12, 27, tzinfo=timezone.utc)


def _item(url, title, summary="", deadline="", kind=None, first_seen=None):
    d = {"title": title, "url": url, "source": "Test", "summary": summary,
         "category": "فراخوان مقاله", "importance": "متوسط",
         "deadline": deadline, "published": "2026-12-27T00:00:00+00:00"}
    if kind:
        d["kind"] = kind
    if first_seen:
        d["first_seen"] = first_seen
    return d


class TestDetector(unittest.TestCase):
    def test_cfp_en(self):
        self.assertTrue(is_cfp("Call for Papers — DRS Learn X Design 2027",
                                "Paper submission deadline: 10 January 2027"))
        self.assertTrue(is_cfp("Special Issue: Design Leadership — Call for Papers",
                                "The Design Journal invites submissions until 1 February 2027"))

    def test_cfp_fa(self):
        self.assertTrue(is_cfp("فراخوان مقاله کنفرانس Learn X Design 2027",
                                "مهلت ارسال مقاله ۱۰ ژانویه ۲۰۲۷ است"))
        self.assertTrue(is_cfp("فراخوان مقاله ویژه‌نامه مجله The Design Journal",
                                "مهلت ارسال مقاله ۱ فوریه ۲۰۲۷ است"))

    def test_misc_not_cfp(self):
        # Conference news with no submission signal is not a CFP.
        self.assertFalse(is_cfp("ICED27 conference announced for Hamburg",
                                 "The Design Society announces the 2027 conference"))
        self.assertFalse(is_cfp("General information on the Cumulus conference",
                                 "Glasgow will host the 2027 Cumulus conference"))

    def test_closed_veto(self):
        # A clear closed/past signal vetoes even a strong CFP title.
        # (The veto lives in is_cfp_item, the production verdict, mirroring
        # is_open_call_item; the raw keyword score only needs pos > neg.)
        self.assertFalse(is_cfp_item({"title": "Call for Papers — ICED27",
                                       "summary": "The call for papers is now closed. Submissions closed, "
                                                  "deadline has passed, no longer accepting entries."}))
        self.assertFalse(is_cfp_item({"title": "فراخوان مقاله کنفرانس طراحی",
                                       "summary": "مهلت ارسال مقاله به پایان رسید"}))
        pos, neg = cfp_scores("Call for Papers — ICED27",
                              "submissions closed, deadline has passed, winners announced, award ceremony")
        self.assertGreaterEqual(neg, 6)
        self.assertGreater(neg, pos)

    def test_winners_veto(self):
        item = _item("https://x/1", "Call for Papers — Best Paper Awards",
                     "Winners announced at the award ceremony, results announced, finalists announced")
        self.assertFalse(is_cfp_item(item))


class TestKind(unittest.TestCase):
    def test_conf(self):
        self.assertEqual(classify_cfp_kind(
            _item("https://x/1", "Call for Papers — ICSMIDIP 2027 conference",
                  "Paper submission deadline 16 January 2027")), "conf")

    def test_journal(self):
        self.assertEqual(classify_cfp_kind(
            _item("https://x/2", "Call for Papers — special issue of The Design Journal",
                  "Submission deadline 1 February 2027")), "journal")

    def test_journal_wins_over_conf(self):
        # A special issue announced at a conference is still a journal call.
        self.assertEqual(classify_cfp_kind(
            _item("https://x/3", "Special issue call for papers presented at the conference",
                  "Journal special issue, deadline 1 February 2027")), "journal")

    def test_no_kind(self):
        self.assertIsNone(classify_cfp_kind(
            _item("https://x/4", "Call for Papers — design research",
                  "Paper submission deadline 10 January 2027")))

    def test_explicit_kind_respected(self):
        self.assertEqual(classify_cfp_kind(
            _item("https://x/5", "Some title", kind="journal")), "journal")


class TestMerge(unittest.TestCase):
    def test_merge_dedupe_first_seen(self):
        seed = _item("https://x/1", "فراخوان مقاله کنفرانس Learn X Design 2027",
                     "مهلت ارسال مقاله ۱۰ ژانویه ۲۰۲۷ است", deadline="10 ژانویه 2027",
                     first_seen="2026-12-27T00:00:00+00:00")
        merged = merge_cfp({"fa": [seed], "en": []},
                           {"fa": [_item("https://x/1", "فراخوان مقاله کنفرانس Learn X Design 2027 — به‌روز",
                                         "مهلت ارسال مقاله ۱۰ ژانویه ۲۰۲۷ است",
                                         deadline="10 ژانویه 2027")], "en": []},
                           now=NOW)
        self.assertEqual(len(merged["fa"]), 1)
        self.assertEqual(merged["fa"][0]["first_seen"], "2026-12-27T00:00:00+00:00")
        self.assertIn("به‌روز", merged["fa"][0]["title"])

    def test_non_cfp_never_enters(self):
        merged = merge_cfp({"fa": [], "en": []},
                           {"fa": [_item("https://x/1", "ICED27 conference announced",
                                         "The Design Society announces the 2027 conference")],
                            "en": []}, now=NOW)
        self.assertEqual(merged["fa"], [])

    def test_unclassifiable_never_enters(self):
        merged = merge_cfp({"fa": [], "en": []},
                           {"fa": [_item("https://x/1", "Call for Papers — design research",
                                         "Paper submission deadline 10 January 2027")],
                            "en": []}, now=NOW)
        self.assertEqual(merged["fa"], [])

    def test_prune_by_deadline(self):
        old = _item("https://x/1", "فراخوان مقاله کنفرانس قدیمی",
                    "مهلت ارسال مقاله ۱۰ دسامبر ۲۰۲۶ است", deadline="10 دسامبر 2026",
                    first_seen="2026-12-01T00:00:00+00:00")
        merged = merge_cfp({"fa": [old], "en": []}, {"fa": [], "en": []}, now=NOW)
        self.assertEqual(merged["fa"], [])

    def test_deadline_day_still_counts(self):
        today = _item("https://x/1", "فراخوان مقاله کنفرانس امروز",
                      "مهلت ارسال مقاله ۲۷ دسامبر ۲۰۲۶ است", deadline="27 دسامبر 2026",
                      first_seen="2026-12-20T00:00:00+00:00")
        merged = merge_cfp({"fa": [today], "en": []}, {"fa": [], "en": []}, now=NOW)
        self.assertEqual(len(merged["fa"]), 1)

    def test_ttl_only_without_parseable_deadline(self):
        # Unparseable deadline ("January 10", no year) => survives via TTL.
        fresh = _item("https://x/1", "فراخوان مقاله کنفرانس تازه",
                      "مهلت ارسال مقاله January 10 است", deadline="January 10",
                      first_seen="2026-12-20T00:00:00+00:00")
        merged = merge_cfp({"fa": [fresh], "en": []}, {"fa": [], "en": []}, now=NOW)
        self.assertEqual(len(merged["fa"]), 1)
        stale = _item("https://x/2", "فراخوان مقاله کنفرانس کهنه",
                      "مهلت ارسال مقاله January 10 است", deadline="January 10",
                      first_seen="2026-11-01T00:00:00+00:00")
        merged = merge_cfp({"fa": [stale], "en": []}, {"fa": [], "en": []}, now=NOW)
        self.assertEqual(merged["fa"], [])

    def test_cap_and_sort(self):
        items = []
        for i in range(MAX_PER_LANG + 5):
            items.append(_item(f"https://x/{i}", f"فراخوان مقاله کنفرانس {i}",
                               "مهلت ارسال مقاله ۱۰ ژانویه ۲۰۲۷ است",
                               deadline="10 January 2027"))
        merged = merge_cfp({"fa": [], "en": []}, {"fa": items, "en": []}, now=NOW)
        self.assertEqual(len(merged["fa"]), MAX_PER_LANG)

    def test_soonest_deadline_first(self):
        late = _item("https://x/1", "فراخوان مقاله کنفرانس دیر",
                     "مهلت ارسال مقاله ۲۲ فوریه ۲۰۲۷ است", deadline="22 February 2027")
        soon = _item("https://x/2", "فراخوان مقاله کنفرانس زود",
                     "مهلت ارسال مقاله ۱۰ ژانویه ۲۰۲۷ است", deadline="10 January 2027")
        merged = merge_cfp({"fa": [], "en": []}, {"fa": [late, soon], "en": []}, now=NOW)
        self.assertEqual(merged["fa"][0]["url"], "https://x/2")
        self.assertEqual(parse_deadline("10 January 2027").isoformat(), "2027-01-10")

    def test_ttl_constant(self):
        self.assertEqual(TTL_DAYS, 30)


if __name__ == "__main__":
    unittest.main()
