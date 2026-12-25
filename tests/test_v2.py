"""
tests/test_v2.py — mocked tests for the v2 release changes. No real
Telegram / Google / AI calls: requests.post, Sheets and time.sleep are
all faked. Run:  python -m pytest tests/test_v2.py -q
            or:  python tests/test_v2.py
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

os.environ.setdefault("SEND_PER_CHAT_INTERVAL", "0")
os.environ.setdefault("SEND_GLOBAL_INTERVAL", "0")
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "dummy-token")

from collector import Article  # noqa: E402
import ranking  # noqa: E402
import sender  # noqa: E402


def make_article(title, source, hours_ago=2):
    return Article(title=title, url=f"https://example.com/{abs(hash(title)) % 10**8}",
                   source=source,
                   published=datetime.now(timezone.utc) - timedelta(hours=hours_ago),
                   summary="Some summary text about this design story.")


class FakeResp:
    def __init__(self, status, body=None):
        self.status_code = status
        self.ok = status == 200
        self._body = body or {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


class TestRanking(unittest.TestCase):
    def test_cap_118_to_40(self):
        arts = []
        for i in range(118):
            arts.append(make_article(f"Ordinary product design story {i}",
                                     f"Source{i % 6}", hours_ago=3))
        top, rest = ranking.rank_articles(arts, limit=40)
        self.assertEqual(len(top), 40)
        self.assertEqual(len(rest), 78)

    def test_competitions_rank_first(self):
        # 2026-12-25: actionable open calls rank first; winners/results
        # are deprioritised below ordinary news (see test_open_call.py).
        arts = [make_article("Ordinary chair launch", "Dezeen", 1),
                make_article("Call for entries: Red Dot Design Award 2027, registration open", "Dezeen", 20),
                make_article("Red Dot Design Award 2026 winners announced", "Dezeen", 1),
                make_article("Another ordinary lamp", "Yanko", 1)]
        top, rest = ranking.rank_articles(arts, limit=2)
        self.assertIn("Call for entries", top[0].title)
        self.assertNotIn("winners announced", [a.title for a in top])

    def test_source_diversity_cap(self):
        arts = [make_article(f"Story {i}", "DominantSource", 1) for i in range(30)]
        arts += [make_article(f"Other {i}", f"Src{i}", 1) for i in range(40)]
        top, _ = ranking.rank_articles(arts, limit=40)
        dominant = sum(1 for a in top if a.source == "DominantSource")
        self.assertLessEqual(dominant, 8)  # max(5, 40//5)
        self.assertEqual(len(top), 40)

    def test_ensure_usable_restores_blank_title(self):
        a = make_article("Original title", "Dezeen")
        originals = {id(a): ("Original title", "Original summary")}
        a.title, a.summary = "", ""
        self.assertEqual(ranking.ensure_usable([a], originals), 2)
        self.assertEqual(a.title, "Original title")


class TestSender(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.blocked_path = os.path.join(self.tmp.name, "blocked_users.json")
        os.environ["BLOCKED_USERS_PATH"] = self.blocked_path

    def tearDown(self):
        self.tmp.cleanup()
        os.environ.pop("BLOCKED_USERS_PATH", None)

    def _users(self, n=4):
        return [{"chat_id": str(100 + i), "lang": "fa",
                 "interests": "product"} for i in range(n)]

    def _articles(self):
        a = make_article("Red Dot Design Award winners", "Dezeen")
        a.category = "طراحی محصول"  # matches the "product" interest
        return [a]

    def test_429_retry_after_parsed_and_retried(self):
        calls = {"n": 0}

        def fake_post(url, json=None, timeout=None):
            calls["n"] += 1
            if calls["n"] == 1:
                return FakeResp(429, {"parameters": {"retry_after": 0}})
            return FakeResp(200, {"ok": True, "result": {}})

        with mock.patch.object(sender.requests, "post", fake_post), \
                mock.patch.object(sender.time, "sleep", lambda s: None):
            ok, status, retry = sender._post_message_detailed(
                "dummy", "123", "hello")
        self.assertTrue(ok)
        self.assertEqual(status, "ok")
        self.assertEqual(calls["n"], 2)

    def test_429_exhausted_after_3_attempts(self):
        def fake_post(url, json=None, timeout=None):
            return FakeResp(429, {"parameters": {"retry_after": 0}})

        with mock.patch.object(sender.requests, "post", fake_post), \
                mock.patch.object(sender.time, "sleep", lambda s: None):
            ok, status, retry = sender._post_message_detailed("dummy", "123", "hi")
        self.assertFalse(ok)
        self.assertEqual(status, "rate_limited")
        self.assertEqual(retry, 0)

    def test_blocked_user_persisted_and_skipped(self):
        calls = []

        def fake_post(url, json=None, timeout=None):
            calls.append(json["chat_id"])
            if str(json["chat_id"]) == "101":
                return FakeResp(403, {"description": "Forbidden: bot was blocked by the user"})
            return FakeResp(200, {"ok": True})

        users = self._users(4)
        with mock.patch.object(sender.requests, "post", fake_post), \
                mock.patch.object(sender.time, "sleep", lambda s: None):
            stats = sender.send_to_all_users(self._articles(), [], users=users,
                                             blocked_path=self.blocked_path)
        self.assertEqual(stats["blocked"], 1)
        self.assertIn("101", stats["blocked_ids"])
        self.assertTrue(os.path.exists(self.blocked_path))
        with open(self.blocked_path) as f:
            self.assertIn("101", json.load(f)["chat_ids"])
        # Second run: blocked user is never called again.
        calls.clear()
        with mock.patch.object(sender.requests, "post", fake_post), \
                mock.patch.object(sender.time, "sleep", lambda s: None):
            stats2 = sender.send_to_all_users(self._articles(), [], users=users,
                                              blocked_path=self.blocked_path)
        self.assertNotIn("101", [str(c) for c in calls])
        self.assertEqual(stats2["skipped_blocked"], 1)
        self.assertEqual(stats2["sent"], 3)

    def test_shard_users_disjoint_and_complete(self):
        users = self._users(10)
        shards = [sender.shard_users(users, i, 4) for i in range(4)]
        all_ids = [u["chat_id"] for s in shards for u in s]
        self.assertEqual(sorted(all_ids), sorted(u["chat_id"] for u in users))
        self.assertEqual(len(all_ids), len(set(all_ids)))

    def test_digest_chunking_unchanged(self):
        chunks = sender.build_personal_digest_chunks(self._articles(),
                                                     ["product"], "fa")
        self.assertTrue(chunks)
        self.assertIn("Red Dot", chunks[0])
        self.assertTrue(all(len(c) <= 3800 for c in chunks))

    def test_channel_link_once_at_end_of_last_chunk(self):
        # Many long items -> multi-chunk digest. The channel link must
        # appear exactly once, as the last line of the last chunk,
        # never between items / in earlier chunks.
        arts = []
        for i in range(30):
            a = make_article(f"Product design story number {i} with a long title",
                             "Dezeen", hours_ago=i + 1)
            a.category = "طراحی محصول"
            a.summary = ("خلاصه‌ی خبر طراحی محصول. " * 20).strip()
            arts.append(a)
        for lang in ("fa", "en"):
            chunks = sender.build_personal_digest_chunks(arts, ["product"], lang)
            self.assertGreater(len(chunks), 1, lang)
            joined = "\n\n".join(chunks)
            self.assertEqual(joined.count(sender.CHANNEL_URL), 1, lang)
            self.assertEqual(chunks[-1].splitlines()[-1], sender.CHANNEL_URL, lang)
            for c in chunks[:-1]:
                self.assertNotIn(sender.CHANNEL_URL, c, lang)
            self.assertTrue(all(len(c) <= sender.MAX_CHUNK_CHARS for c in chunks), lang)
        # Single-item block: no channel link unless explicitly requested
        # (broadcast manual item), then exactly once as the last line.
        block = sender.item_block(arts[0], "fa")
        self.assertNotIn(sender.CHANNEL_URL, block)
        single = sender.item_block(arts[0], "fa", channel_footer=True)
        self.assertEqual(single.count(sender.CHANNEL_URL), 1)
        self.assertEqual(single.splitlines()[-1], sender.CHANNEL_URL)


if __name__ == "__main__":
    unittest.main(verbosity=2)
