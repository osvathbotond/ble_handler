import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from unittest.mock import Mock, call, patch

from senders.http import HttpSender
from translators import ReadingContext
from utils.sender_worker import SenderWorker


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "pending.json"
        self.config = {"path": str(self.path), "threshold": 2}
        self.sender = Mock()
        self.worker = SenderWorker(
            "http",
            self.sender,
            batch={"size": 3, "timeout_seconds": 60},
            snapshot=self.config,
        )

    def submit(self, number):
        reading = Mock()
        reading.to_json.return_value = {"id": str(number)}
        self.worker.submit(
            {"topic": "kitchen"}, reading, ReadingContext("mac", "room", str(number))
        )

    def ids(self):
        return [
            r["payload"]["id"] for r in json.loads(self.path.read_bytes())["pending"]
        ]

    def test_mixed_snapshot_replays_alert_separately_and_in_order(self):
        alert = {"type": "silence", "seconds": 30}
        self.submit(1)
        self.worker.enqueue("room", {}, alert, kind="alert")
        self.submit(2)
        records = [item.to_record() for item in self.worker.queue]
        self.assertEqual(records[1]["kind"], "alert")
        self.worker.snapshot.save(records)

        receiver = Mock()
        restored = SenderWorker(
            "http", receiver, batch={"size": 3}, snapshot=self.config
        )
        restored.start()
        restored.stop()
        self.assertEqual(
            [
                c
                for c in receiver.method_calls
                if c[0] in ("send_batch", "send_alert", "send_message")
            ],
            [
                call.send_batch([("room", {"topic": "kitchen"}, {"id": "1"})]),
                call.send_alert("room", alert),
                call.send_batch([("room", {"topic": "kitchen"}, {"id": "2"})]),
            ],
        )

    def test_invalid_configuration(self):
        for config in (
            {},
            {"path": ""},
            *[{**self.config, "threshold": x} for x in (0, True, 1001)],
        ):
            with self.subTest(config=config), self.assertRaises(ValueError):
                SenderWorker("http", self.sender, snapshot=config)

    def test_queue_limit_validation(self):
        self.assertEqual(self.worker.queue_limit, 1000)
        for limit in (None, True, 0, -1, 1.5, "12000"):
            with (
                self.subTest(limit=limit),
                self.assertRaisesRegex(ValueError, "queue_limit"),
            ):
                SenderWorker("http", self.sender, queue_limit=limit)

    def test_larger_queue_restores_snapshot_and_lower_limit_preserves_it(self):
        config = {**self.config, "threshold": 1001}
        worker = SenderWorker("http", self.sender, snapshot=config, queue_limit=12000)
        entry = {"name": "room", "settings": {}, "payload": {}}
        worker.checkpoint([entry] * 1001)
        previous = self.path.read_bytes()
        with self.assertRaisesRegex(
            ValueError, "1001 pending readings exceed queue_limit 1000"
        ):
            self.worker.start()
        self.assertEqual(self.path.read_bytes(), previous)
        self.sender.send_message.assert_not_called()
        worker.start()
        worker.stop()
        self.assertEqual(self.sender.send_message.call_count, 1001)
        self.assertFalse(self.path.exists())

    def test_bad_snapshot_aborts_start_without_overwriting(self):
        entry = {"name": "room", "settings": {}, "payload": {}}
        document = {"version": 1, "sender_id": "http", "pending": [entry]}
        for data in (
            b"{",
            json.dumps({**document, "version": 2}).encode(),
            json.dumps({**document, "sender_id": "file"}).encode(),
            json.dumps({**document, "pending": [entry] * 1001}).encode(),
            json.dumps({**document, "pending": [{"name": "room"}]}).encode(),
            json.dumps(
                {**document, "pending": [{**entry, "kind": "unknown"}]}
            ).encode(),
            json.dumps(
                {
                    **document,
                    "pending": [{**entry, "payload": {"invalid": float("nan")}}],
                }
            ).encode(),
        ):
            with self.subTest(data=data[:60]):
                self.path.write_bytes(data)
                with self.assertRaisesRegex(ValueError, "Invalid snapshot"):
                    self.worker.start()
                self.assertEqual(self.path.read_bytes(), data)
                self.assertFalse(self.worker.thread.is_alive())
        self.sender.send_batch.assert_not_called()

    def test_failed_write_preserves_previous_snapshot_and_retries_threshold(self):
        self.submit(0)
        self.submit(1)
        self.worker.checkpoint([item.to_record() for item in self.worker.queue])
        previous = self.path.read_bytes()
        self.submit(2)
        self.submit(3)
        for target, failure in (
            ("os.fsync", OSError("disk full")),
            ("pathlib.Path.read_bytes", None),
            ("os.replace", OSError("rename failed")),
        ):
            with self.subTest(target=target):
                with (
                    patch(target, side_effect=failure, return_value=b"damaged"),
                    self.assertLogs("utils.sender_worker", "ERROR"),
                ):
                    self.worker.checkpoint(
                        [item.to_record() for item in self.worker.queue]
                    )
                self.assertEqual(self.path.read_bytes(), previous)
                self.assertEqual(self.worker.next_threshold, 4)
                self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        with patch(
            "utils.sender_worker.monotonic", return_value=self.worker.save_retry_at
        ):
            self.assertTrue(self.worker.wait_for_work())
        self.assertEqual(self.ids(), ["0", "1", "2", "3"])
        self.assertEqual(self.worker.next_threshold, 6)

    def test_threshold_jump_and_cleanup_after_recovery(self):
        saved = Event()
        cleaned = Event()
        snapshot = self.worker.snapshot
        save = snapshot.save
        clear = snapshot.clear

        def capture(records):
            save(records)
            saved.set()

        def cleanup():
            clear()
            cleaned.set()

        self.worker.batch_size = 5
        for i in range(5):
            self.submit(i)
        self.sender.send_batch.side_effect = [OSError("offline"), None]
        with (
            patch.object(snapshot, "save", side_effect=capture) as writes,
            patch.object(snapshot, "clear", side_effect=cleanup),
            self.assertLogs("utils.sender_worker", "ERROR"),
        ):
            self.worker.start()
            try:
                self.assertTrue(saved.wait(2))
                self.assertEqual(self.ids(), ["0", "1", "2", "3", "4"])
                self.assertTrue(cleaned.wait(3))
                self.assertEqual(self.worker.next_threshold, 2)
            finally:
                self.worker.stop()
        writes.assert_called_once()
        self.assertFalse(self.path.exists())

    def test_arrivals_wake_checkpoint_without_shortening_retry(self):
        failed = Event()
        saved = Event()
        attempts = []
        retried = Event()
        snapshot = self.worker.snapshot
        save = snapshot.save

        def send(batch):
            attempts.append(monotonic())
            if len(attempts) == 1:
                failed.set()
                raise TimeoutError()
            retried.set()

        def capture(records):
            save(records)
            if len(records) == 4:
                saved.set()

        self.sender.send_batch.side_effect = send
        with (
            patch.object(snapshot, "save", side_effect=capture),
            self.assertLogs("utils.sender_worker", "ERROR"),
        ):
            for i in range(3):
                self.submit(i)
            self.worker.start()
            try:
                self.assertTrue(failed.wait(2))
                self.submit(3)
                self.assertTrue(saved.wait(0.8))
                self.assertEqual(self.ids(), ["0", "1", "2", "3"])
                self.assertEqual(len(attempts), 1)
                self.assertTrue(retried.wait(2))
                self.assertGreaterEqual(attempts[1] - attempts[0], 1)
            finally:
                self.worker.stop()
        self.assertFalse(self.path.exists())

    def test_shutdown_final_attempt_saves_only_remaining_and_replays(self):
        self.sender.send_batch.side_effect = [None, TimeoutError()]
        for i in range(4):
            self.submit(i)
        with self.assertLogs("utils.sender_worker", "ERROR"):
            self.worker.stopping.set()
            self.worker.run()
        self.assertEqual(self.ids(), ["3"])
        self.assertEqual(self.sender.send_batch.call_count, 2)
        receiver = Mock()
        delivered = Event()
        receiver.send_batch.side_effect = lambda batch: delivered.set()
        restored = SenderWorker(
            "http",
            receiver,
            batch={"size": 10, "timeout_seconds": 60},
            snapshot=self.config,
        )
        restored.start()
        try:
            self.assertTrue(delivered.wait(2))
        finally:
            restored.stop()
        receiver.send_batch.assert_called_once_with(
            [("room", {"topic": "kitchen"}, {"id": "3"})]
        )
        self.assertFalse(self.path.exists())

    def test_shutdown_interrupts_backoff_and_tries_once_more(self):
        failed = Event()

        def send(batch):
            failed.set()
            raise TimeoutError()

        self.sender.send_batch.side_effect = send
        for i in range(3):
            self.submit(i)
        with self.assertLogs("utils.sender_worker", "ERROR"):
            self.worker.start()
            try:
                self.assertTrue(failed.wait(2))
            finally:
                self.worker.stop()
        self.assertEqual(self.sender.send_batch.call_count, 2)
        self.assertEqual(self.ids(), ["0", "1", "2"])

    def test_expired_deadline_saves_without_sending(self):
        self.submit(0)
        self.worker.shutdown_deadline = 0
        self.worker.stopping.set()
        self.worker.run()
        self.sender.send_batch.assert_not_called()
        self.assertEqual(self.ids(), ["0"])

    def test_failed_final_save_reports_error_and_preserves_previous_file(self):
        self.submit(0)
        self.submit(1)
        self.worker.checkpoint([item.to_record() for item in self.worker.queue])
        previous = self.path.read_bytes()
        self.sender.send_batch.side_effect = TimeoutError()
        with (
            patch("os.replace", side_effect=OSError("read-only filesystem")),
            self.assertLogs("utils.sender_worker", "ERROR"),
        ):
            self.worker.stopping.set()
            self.worker.thread.start()
            with self.assertRaisesRegex(OSError, "failed to persist queue"):
                self.worker.join()
        self.assertEqual(self.path.read_bytes(), previous)

    def test_http_timeout_uses_remaining_delivery_budget(self):
        sender = HttpSender()
        sender.setup({"url": "http://localhost", "timeout": 5})
        sender.set_shutdown_deadline(10)
        with (
            patch("senders._json_post.monotonic", side_effect=[8, 10]),
            patch.object(sender, "connection") as connect,
        ):
            sender.post(b"{}")
            connect.assert_called_once_with("localhost", None, timeout=2)
            with self.assertRaises(TimeoutError):
                sender.post(b"{}")
