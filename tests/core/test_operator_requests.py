import concurrent.futures
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import threading
import unittest

from gway_remote.activity_feed import EventConflict, FeedCapacityError
from gway_remote.operator_requests import OperatorRequestStore, RequestClosed

PRODUCER = "a" * 24
OPERATOR = "b" * 24
OTHER = "c" * 24
ID = "1" * 32


class OperatorRequestsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = datetime(2026, 12, 2, tzinfo=timezone.utc)
        self.path = Path(self.temp.name) / "requests.sqlite3"
        self.store = OperatorRequestStore(self.path, clock=lambda: self.now)

    def request(self, **kwargs):
        return {"id": ID, "task_id": "codex-thread-123", "title": "Deployment",
                "question": "Which target?", "choices": [{"id": "canary", "label": "Canary"},
                {"id": "hold", "label": "Hold"}], "multiple": False,
                "allow_text": True, "expires_at": (self.now + timedelta(hours=1)).isoformat(), **kwargs}

    def create(self, **kwargs):
        return self.store.create(self.request(**kwargs), producer=PRODUCER, responder=OPERATOR)

    def answer(self, **kwargs):
        return {"id": "2" * 32, "selected": ["canary"], "text": None, **kwargs}

    def test_create_answer_and_restart_idempotency(self):
        req = self.request()
        created, inserted = self.store.create(req, producer=PRODUCER, responder=OPERATOR)
        self.assertTrue(inserted)
        self.assertEqual(created["state"], "pending")
        self.assertEqual(self.store.create(req, producer=PRODUCER, responder=OPERATOR), (created, False))
        self.assertEqual(self.store.list_pending(responder=OPERATOR)["items"], [created])
        answer, inserted = self.store.answer(ID, self.answer(), responder=OPERATOR)
        self.assertTrue(inserted)
        self.assertEqual(answer["state"], "answered")
        self.assertEqual(self.store.list_pending(responder=OPERATOR)["items"], [])
        reopened = OperatorRequestStore(self.path, clock=lambda: self.now)
        self.assertEqual(reopened.get(ID, actor=PRODUCER, role="producer"), answer)
        self.assertEqual(reopened.answer(ID, self.answer(), responder=OPERATOR), (answer, False))
        with self.assertRaises(RequestClosed):
            reopened.answer(ID, self.answer(selected=["hold"]), responder=OPERATOR)

    def test_access_is_bound_to_principal_and_role(self):
        self.create()
        for actor, role in [(OTHER, "producer"), (OTHER, "responder"), (PRODUCER, "responder"),
                            (OPERATOR, "producer")]:
            with self.assertRaises(KeyError):
                self.store.get(ID, actor=actor, role=role)
        self.assertEqual(self.store.list_pending(responder=OTHER)["items"], [])
        with self.assertRaises(KeyError):
            self.store.answer(ID, self.answer(), responder=PRODUCER)
        with self.assertRaises(KeyError):
            self.store.cancel(ID, producer=OPERATOR)
        with self.assertRaises(PermissionError):
            self.store.create(self.request(id="3"*32), producer=PRODUCER, responder=PRODUCER)
        with self.assertRaises(EventConflict):
            self.store.create(self.request(), producer=OTHER, responder=OPERATOR)
        with self.assertRaises(EventConflict):
            self.store.create(self.request(), producer=PRODUCER, responder=OTHER)
        with self.assertRaises(EventConflict):
            self.create(question="Modified question")

    def test_expiry_is_authoritative_even_after_restart(self):
        req = self.request()
        self.create()
        self.now += timedelta(hours=1)
        state = self.store.get(ID, actor=OPERATOR, role="responder")
        self.assertEqual(state["state"], "expired")
        self.assertEqual(self.store.list_pending(responder=OPERATOR)["items"], [])
        with self.assertRaises(RequestClosed):
            self.store.answer(ID, self.answer(), responder=OPERATOR)
        with self.assertRaises(RequestClosed):
            self.store.cancel(ID, producer=PRODUCER)
        self.assertEqual(self.store.create(req, producer=PRODUCER, responder=OPERATOR), (state, False))
        with self.assertRaises(ValueError):
            self.create(id="4"*32, expires_at=(self.now + timedelta(days=8)).isoformat())

    def test_observed_expiration_survives_clock_rollback(self):
        self.create()
        self.now += timedelta(hours=2)
        self.assertEqual(self.store.get(ID, actor=OPERATOR, role="responder")["state"], "expired")
        self.now -= timedelta(hours=2)
        reopened = OperatorRequestStore(self.path, clock=lambda: self.now)
        self.assertEqual(reopened.get(ID, actor=PRODUCER, role="producer")["state"], "expired")
        with self.assertRaises(RequestClosed):
            reopened.answer(ID, self.answer(), responder=OPERATOR)

    def test_rejected_late_answer_persists_expiration(self):
        self.create()
        self.now += timedelta(hours=2)
        with self.assertRaises(RequestClosed):
            self.store.answer(ID, self.answer(), responder=OPERATOR)
        self.now -= timedelta(hours=2)
        self.assertEqual(self.store.get(ID, actor=OPERATOR, role="responder")["state"], "expired")

    def test_cancellation_is_terminal_and_idempotent(self):
        self.create()
        cancelled, inserted = self.store.cancel(ID, producer=PRODUCER)
        self.assertTrue(inserted)
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertEqual(self.store.cancel(ID, producer=PRODUCER), (cancelled, False))
        with self.assertRaises(RequestClosed):
            self.store.answer(ID, self.answer(), responder=OPERATOR)

    def test_choice_and_text_validation(self):
        self.create(allow_text=False)
        for answer in (self.answer(selected=["canary", "hold"]), self.answer(selected=["canary", "canary"]),
                       self.answer(selected=["unknown"]), self.answer(selected=[]),
                       self.answer(text="not allowed"), self.answer(selected=[{}])):
            with self.assertRaises(ValueError):
                self.store.answer(ID, answer, responder=OPERATOR)
        self.assertEqual(self.store.get(ID, actor=PRODUCER, role="producer")["state"], "pending")
        for kwargs in ({"choices": [] , "allow_text": False}, {"multiple": 1}, {"id": "bad"},
                       {"choices": [{"id": "a", "label": "A"}, {"id": "a", "label": "B"}]},
                       {"question": "bad\x1b"}):
            with self.assertRaises(ValueError):
                self.create(**kwargs)

    def test_multi_choice_and_text_are_canonical(self):
        self.create(multiple=True)
        data = self.answer(selected=["hold", "canary"], text="Please confirm the result")
        first, _ = self.store.answer(ID, data, responder=OPERATOR)
        self.assertEqual(first["answer"]["selected"], ["canary", "hold"])
        self.assertEqual(self.store.answer(ID, self.answer(selected=["canary", "hold"],
                              text=data["text"]), responder=OPERATOR), (first, False))

    def test_text_only(self):
        self.create(choices=[])
        state, _ = self.store.answer(ID, self.answer(selected=[], text="Use staging"), responder=OPERATOR)
        self.assertEqual(state["answer"]["text"], "Use staging")

    def test_concurrent_answers_have_one_winner(self):
        self.create()
        barrier = threading.Barrier(2)

        def submit(choice):
            barrier.wait(timeout=5)
            try:
                return self.store.answer(ID, self.answer(selected=[choice]), responder=OPERATOR)[1]
            except RequestClosed:
                return False

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, ["canary", "hold"]))
        self.assertEqual(sorted(results), [False, True])

    def test_poll_restart_and_cancel_answer_race(self):
        self.create()
        for _ in range(3):
            reopened = OperatorRequestStore(self.path, clock=lambda: self.now)
            self.assertEqual(len(reopened.list_pending(responder=OPERATOR)["items"]), 1)
        barrier = threading.Barrier(2)
        def compete(cancel):
            store = OperatorRequestStore(self.path, clock=lambda: self.now)
            barrier.wait(timeout=5)
            try:
                return (store.cancel(ID, producer=PRODUCER) if cancel else
                        store.answer(ID, self.answer(), responder=OPERATOR))[1]
            except RequestClosed:
                return False
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(compete, [True, False])), [False, True])
        reopened = OperatorRequestStore(self.path, clock=lambda: self.now)
        self.assertEqual(reopened.list_pending(responder=OPERATOR)["items"], [])
        self.assertIn(reopened.get(ID, actor=PRODUCER, role="producer")["state"], {"answered", "cancelled"})

    def test_poll_at_expiry_persists_across_restart(self):
        self.create()
        self.now += timedelta(hours=1, microseconds=-1)
        self.assertEqual(len(self.store.list_pending(responder=OPERATOR)["items"]), 1)
        self.now += timedelta(microseconds=1)
        self.assertEqual(self.store.list_pending(responder=OPERATOR)["items"], [])
        self.now -= timedelta(hours=1)
        reopened = OperatorRequestStore(self.path, clock=lambda: self.now)
        self.assertEqual(reopened.list_pending(responder=OPERATOR)["items"], [])
        self.assertEqual(reopened.get(ID, actor=PRODUCER, role="producer")["state"], "expired")

    def test_capacity_and_paging(self):
        self.store = OperatorRequestStore(self.path, clock=lambda: self.now, max_rows=2)
        self.create()
        self.create(id="3"*32)
        with self.assertRaises(FeedCapacityError):
            self.create(id="4"*32)
        page = self.store.list_pending(responder=OPERATOR, limit=1)
        self.assertTrue(page["has_more"])
        page2 = self.store.list_pending(responder=OPERATOR, after=page["next_cursor"], limit=1)
        self.assertFalse(page2["has_more"])
        self.assertEqual(page2["items"][0]["request"]["id"], "3"*32)

    def test_never_expose_credentials_in_record(self):
        record, _ = self.create()
        self.assertNotIn("producer", record)
        self.assertNotIn("responder", record)
        self.assertEqual(self.path.stat().st_mode & 0o077, 0)


if __name__ == "__main__":
    unittest.main()
