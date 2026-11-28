import hashlib
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from gateway.conversation import RecentConversation


def key(name):
    return hashlib.sha256(name.encode()).hexdigest()


class RecentConversationTests(unittest.TestCase):
    def setUp(self):
        self.now = 10000
        self.history = RecentConversation(clock=lambda: self.now)
        self.addCleanup(self.finish_sweeper)

    def finish_sweeper(self):
        self.now += 3600
        with self.history._condition:
            worker = self.history._worker
            self.history._condition.notify_all()
        if worker:
            worker.join(timeout=2)

    def turn(self, name, profile="alice", session="first", *, retry=False):
        return self.history.turn(key(profile), key(session), key(name), retry=retry)

    def record(self, name, topic=None, **scope):
        with self.turn(name, **scope) as exchange:
            self.assertTrue(exchange.remember("Question " + name, "Answer " + name, topic))

    def test_last_six_detached_exchanges_separate_scopes_and_one_time_write(self):
        self.record("zero", "usage")
        for number in range(1, 7):
            self.record(str(number), "obligations")
        with self.turn("seven") as exchange:
            messages = exchange.messages()
            self.assertEqual([m["content"] for m in messages[::2]], ["Question " + str(n) for n in range(1, 7)])
            self.assertEqual([m["role"] for m in messages], ["user", "assistant"] * 6)
            self.assertEqual(exchange.last_topic, "obligations")
            messages[0]["content"] = "changed"
            self.assertEqual(exchange.messages()[0]["content"], "Question 1")
            self.assertTrue(exchange.remember("question", "answer", "balance:BTC"))
            self.assertFalse(exchange.remember("repeat", "repeat"))
        self.assertFalse(exchange.clear())
        self.assertFalse(exchange.messages())
        with self.turn("eight") as check:
            self.assertEqual(check.last_topic, "balance:BTC")
        for owner, session in (("bob", "first"), ("alice", "new")):
            with self.turn("eight", owner, session) as other:
                self.assertFalse(other.duplicate)
                self.assertFalse(other.messages())
                self.assertIsNone(other.last_topic)

    def test_each_exchange_expires_individually_including_active_views(self):
        self.record("old", "usage")
        self.now += 1200
        self.record("new", "obligations")
        with self.turn("ask") as view:
            self.assertEqual(len(view.messages()), 4)
            self.now += 600
            self.assertEqual(view.messages()[0]["content"], "Question new")
            self.assertEqual(view.last_topic, "obligations")
            self.now += 1200
            self.assertFalse(view.messages())
            self.assertIsNone(view.last_topic)
            self.assertFalse(view.remember("late question", "late answer"))

    def test_duplicates_and_old_clears_neither_read_nor_restore_forgotten_content(self):
        self.record("a", "usage")
        self.record("b", "obligations")
        with self.turn("a") as duplicate:
            self.assertTrue(duplicate.duplicate)
            self.assertFalse(duplicate.messages())
            self.assertIsNone(duplicate.last_topic)
            self.assertFalse(duplicate.clear())
        with self.turn("forget") as forget:
            self.assertTrue(forget.clear())
            self.assertFalse(forget.messages())
            self.assertFalse(forget.remember("old", "old"))
        self.record("c", "balance")
        for old in ("a", "b", "forget"):
            with self.turn(old) as replay:
                self.assertTrue(replay.duplicate)
                self.assertFalse(replay.messages())
                self.assertFalse(replay.clear())
                self.assertFalse(replay.remember("old", "old"))
        with self.turn("after") as view:
            self.assertEqual([m["content"] for m in view.messages()], ["Question c", "Answer c"])
            self.assertEqual(view.last_topic, "balance")

    def test_retry_recovers_only_its_original_prefix_and_never_recovers_cleared_history(self):
        self.record("list", "obligations")
        self.record("second", "balance")
        self.record("later", "obligations")
        for flag in (False, True):
            with self.turn("second", retry=flag) as repeat:
                self.assertTrue(repeat.duplicate)
                self.assertEqual([m["content"] for m in repeat.messages()], ["Question list", "Answer list"])
                self.assertEqual(repeat.last_topic, "obligations")
                self.assertFalse(repeat.remember("new", "new"))
                self.assertFalse(repeat.clear())
        with self.turn("skipped"):
            pass
        self.record("after-gap", "usage")
        self.record("newer", "obligations")
        with self.turn("after-gap", retry=True) as gap:
            self.assertEqual(gap.messages()[-1]["content"], "Answer later")
            self.assertIsNone(gap.last_topic)
        with self.turn("forget") as forget:
            forget.clear()
        self.record("after-forget", "usage")
        with self.turn("second", retry=True) as forgotten:
            self.assertFalse(forgotten.messages())
            self.assertIsNone(forgotten.last_topic)
            self.assertFalse(forgotten.clear())
        with self.turn("fresh") as fresh:
            self.assertEqual(fresh.last_topic, "usage")

    def test_flagged_retry_after_eviction_expiry_or_missing_markers_never_uses_new_context(self):
        self.record("early", "balance")
        for number in range(6):
            self.record(str(number), "obligations")
        with self.turn("early", retry=True) as evicted:
            self.assertFalse(evicted.messages())
            self.assertIsNone(evicted.last_topic)
        self.now += 1800
        self.record("fresh", "obligations")
        for name in ("early", "never-seen"):
            with self.turn(name, retry=True) as replay:
                self.assertTrue(replay.duplicate)
                self.assertFalse(replay.messages())
                self.assertIsNone(replay.last_topic)
                self.assertFalse(replay.clear())
                self.assertFalse(replay.remember("replayed", "replayed"))
        with self.turn("after") as fresh:
            self.assertEqual([m["content"] for m in fresh.messages()], ["Question fresh", "Answer fresh"])
            self.assertEqual(fresh.last_topic, "obligations")

    def test_same_scope_serializes_another_scope_proceeds_and_retries_do_not_read_newer_turns(self):
        attempted = Event()

        def second():
            attempted.set()
            with self.turn("second") as two:
                self.assertEqual(two.last_topic, "usage")
                self.assertTrue(two.clear())

        with ThreadPoolExecutor(max_workers=2) as workers:
            with self.turn("first") as one:
                future = workers.submit(second)
                self.assertTrue(attempted.wait(2))
                workers.submit(self.record, "other", profile="bob").result(2)
                self.assertFalse(future.done())
                self.assertTrue(one.remember("first question", "first answer", "usage"))
            future.result(2)
        with self.turn("third") as three:
            self.assertFalse(three.messages())
            self.assertIsNone(three.last_topic)
        with self.assertRaises(RuntimeError):
            with self.turn("failed"):
                raise RuntimeError("simulated cancellation")
        self.record("later")
        with self.turn("failed") as retry:
            self.assertTrue(retry.duplicate)
            self.assertFalse(retry.messages())

    def test_rejects_invalid_scopes_topics_unsafe_text_and_utf8_byte_oversize(self):
        for profile, session, turn in ((key("a").upper(), key("s"), key("t")), (key("a"), "", key("t")),
                                       (key("a"), key("s"), "short"), (None, key("s"), key("t"))):
            with self.assertRaises(ValueError), self.history.turn(profile, session, turn):
                pass
        with self.assertRaises(ValueError), self.turn("t", retry="false"):
            pass
        self.record("safe", "obligations")
        with self.turn("unsafe") as view:
            for text in ("", "á" * 2049, "password: redacted", "conecta belo token", "x\x00", "\udfff"):
                self.assertFalse(view.remember(text, "ok"))
                self.assertFalse(view.remember("ok", text))
            for topic in ("balance:123", "unrestricted", "balance:usd", {}):
                self.assertFalse(view.remember("ok", "ok", topic))
        with self.turn("following") as following:
            self.assertIsNone(following.last_topic)
            self.assertEqual(len(following.messages()), 2)

    def test_replay_markers_survive_scope_eviction_and_overload_erases_content(self):
        self.history = RecentConversation(clock=lambda: self.now, max_scopes=1, max_turns=3)
        self.record("a")
        self.record("other", profile="bob")
        with self.turn("a") as duplicate:
            self.assertTrue(duplicate.duplicate)
            self.assertFalse(duplicate.messages())
        self.record("c")
        with self.turn("overflow") as overflow:
            self.assertFalse(overflow.messages())
            self.assertFalse(overflow.remember("no", "space"))
        with self.turn("new") as held:
            self.assertFalse(held.messages())
        self.now += 1800
        self.record("new-after-idle")

    def test_passive_expiry_erases_content_and_stops_its_thread_without_new_requests(self):
        history = RecentConversation(clock=time.monotonic, ttl=0.1)
        with history.turn(key("alice"), key("session"), key("turn")) as entry:
            self.assertTrue(entry.remember("question", "answer"))
            worker = history._worker
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertFalse(history._scopes)
        self.assertFalse(history._seen)
        self.assertFalse(entry._scope.exchanges)
