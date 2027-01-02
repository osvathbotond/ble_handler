import json
import unittest
from importlib.util import find_spec
from threading import Condition, Event, Lock
from unittest.mock import Mock, patch

from senders._abc import Batch, PermanentDeliveryError
from senders.file import FileSender
from senders.print import PrintSender
from translators import ReadingContext
from utils.sender_worker import PendingReading, SenderWorker, build_payload


class BatchingTests(unittest.TestCase):
    def setUp(self):
        self.sender = Mock()
        self.reading = Mock()
        self.reading.to_json.return_value = {"temperature": 21.5}
        self.context = ReadingContext(mac="sensor", name="kitchen", measurement_id="id")

    def test_build_payload_uses_only_the_selected_formatter(self):
        translator = Mock(return_value={"temperature_centi": 2150})
        self.assertEqual(
            build_payload(self.reading, self.context, translator),
            {"temperature_centi": 2150},
        )
        translator.assert_called_once_with(self.reading, self.context)
        self.reading.to_json.assert_not_called()
        self.assertEqual(
            build_payload(self.reading, self.context), {"temperature": 21.5}
        )
        self.reading.to_json.assert_called_once_with("kitchen")

    def test_submission_prepares_outside_lock_and_rejects_lossy_json(self):
        worker = SenderWorker("test", self.sender)
        lock = Lock()
        worker.ready = Condition(lock)

        def translate(reading, context):
            self.assertFalse(lock.locked())
            return {"id": context.measurement_id}

        worker.submit({"topic": "kitchen"}, self.reading, self.context, translate)
        self.assertEqual(worker.queue[0].payload, {"id": "id"})
        with self.assertLogs("utils.sender_worker", "ERROR") as logs:
            for payload in (
                {"data": b"raw"},
                {"data": (1, 2)},
                {"value": float("nan")},
            ):
                worker.submit(
                    {}, self.reading, self.context, Mock(return_value=payload)
                )
            worker.submit({1: "topic"}, self.reading, self.context)
        self.assertEqual(len(logs.output), 4)
        self.assertEqual(len(worker.queue), 1)

    def test_pending_queue_round_trip_during_backoff(self):
        worker = SenderWorker("test", self.sender, batch={"size": 2})
        translator = Mock(
            side_effect=lambda reading, context: {"id": context.measurement_id}
        )

        def submit(number):
            context = ReadingContext("sensor", f"room-{number}", str(number))
            worker.submit(
                {"topic": f"sensor/{number}"}, self.reading, context, translator
            )

        submit(0)
        submit(1)
        self.sender.send_batch.side_effect = [TimeoutError(), None]
        snapshot = ""

        def capture_during_backoff(delay):
            nonlocal snapshot
            submit(2)
            with worker.ready:
                snapshot = json.dumps([item.to_record() for item in worker.queue])
            worker.stopping.set()
            return False

        with (
            patch.object(worker, "wait_for_retry", side_effect=capture_during_backoff),
            self.assertLogs("utils.sender_worker", "ERROR"),
        ):
            worker.run()

        records = json.loads(snapshot)
        self.assertEqual(len(records), 3)
        self.assertEqual(set(records[0]), {"name", "settings", "payload"})
        receiver = Mock()
        restored = SenderWorker("test", receiver, batch={"size": 2})
        restored.queue.extend(
            PendingReading(**record, queued_at=0) for record in records
        )
        restored.start()
        restored.stop()
        first, second = [call.args[0] for call in receiver.send_batch.call_args_list]
        self.assertEqual(first, self.sender.send_batch.call_args_list[0].args[0])
        self.assertEqual(second, [("room-2", {"topic": "sensor/2"}, {"id": "2"})])
        self.assertEqual(translator.call_count, 3)
        self.reading.to_json.assert_not_called()

    def test_timeout_flushes_while_idle(self):
        delivered = Event()
        self.sender.send_batch.side_effect = lambda batch: delivered.set()
        worker = SenderWorker("test", self.sender, batch={"timeout_seconds": 0.02})
        worker.start()
        try:
            worker.submit({}, self.reading, self.context)
            self.assertTrue(delivered.wait(2))
        finally:
            worker.stop()
        self.sender.send_batch.assert_called_once_with(
            [("kitchen", {}, {"temperature": 21.5})]
        )
        self.reading.to_json.assert_called_once_with("kitchen")

    def test_startup_warns_only_for_batched_fallback_senders(self):
        fallback = SenderWorker("print", PrintSender(), batch={})
        with self.assertLogs("utils.sender_worker", "WARNING") as logs:
            fallback.start()
            fallback.stop()
        self.assertEqual(len(logs.output), 1)
        self.assertIn("print", logs.output[0])
        self.assertIn("sent individually", logs.output[0])

        with self.assertNoLogs("utils.sender_worker", "WARNING"):
            for worker in (
                SenderWorker("print", PrintSender()),
                SenderWorker("file", FileSender(), batch={}),
            ):
                worker.start()
                worker.stop()

    def test_new_readings_do_not_reset_deadline(self):
        worker = SenderWorker("test", self.sender, batch={"timeout_seconds": 10})

        def send(batch):
            if not worker.stopping.is_set():
                worker.submit({}, self.reading, self.context)
                worker.stopping.set()

        with patch("utils.sender_worker.monotonic", side_effect=[0, 5, 10, 11]):
            for _ in range(2):
                worker.submit({}, self.reading, self.context)
            self.sender.send_batch.side_effect = send
            worker.run()
        sizes = [len(call.args[0]) for call in self.sender.send_batch.call_args_list]
        self.assertEqual(sizes, [2, 1])

    def test_default_batch_continues_after_one_failed_send(self):
        sender = PrintSender()
        batch: Batch = [
            ("kitchen", {}, {"name": "kitchen"}),
            ("office", {}, {"name": "office"}),
        ]
        send = patch.object(
            sender, "send_message", side_effect=[OSError("failed"), None]
        )
        with (
            send as deliver,
            self.assertLogs("senders._abc", "ERROR") as logs,
        ):
            sender.send_batch(batch)
        self.assertIn("kitchen", logs.output[0])
        self.assertEqual([call.args for call in deliver.call_args_list], batch)

    def test_retries_same_reading_with_capped_backoff_before_next_reading(self):
        worker = SenderWorker("test", self.sender)

        def send(*args):
            if self.sender.send_message.call_count <= 8:
                raise OSError("offline")
            worker.stopping.set()

        self.sender.send_message.side_effect = send
        worker.submit({}, self.reading, self.context)
        worker.submit({}, self.reading, self.context)
        with patch.object(worker, "wait_for_retry", return_value=True) as wait:
            with self.assertLogs("utils.sender_worker", "ERROR"):
                worker.run()
        self.assertEqual(
            [call.args[0] for call in wait.call_args_list], [1, 2, 4, 8, 16, 32, 60, 60]
        )
        self.assertEqual(self.reading.to_json.call_count, 2)
        self.assertEqual(self.sender.send_message.call_count, 10)

    def test_batch_grows_during_backoff_up_to_limit(self):
        worker = SenderWorker(
            "test", self.sender, batch={"size": 3, "timeout_seconds": 1}
        )
        translator = Mock(
            side_effect=lambda reading, context: {"id": context.measurement_id}
        )

        def submit(number):
            context = ReadingContext(
                mac="sensor", name="kitchen", measurement_id=str(number)
            )
            worker.submit({}, self.reading, context, translator)

        def wait(delay):
            submit(2)
            submit(3)
            self.assertEqual(self.sender.send_batch.call_count, 1)
            return True

        def send(batch):
            if self.sender.send_batch.call_count == 1:
                raise TimeoutError()
            worker.stopping.set()

        self.sender.send_batch.side_effect = send
        with patch("utils.sender_worker.monotonic", return_value=0):
            submit(0)
            submit(1)
        with patch.object(worker, "wait_for_retry", side_effect=wait) as backoff:
            with self.assertLogs("utils.sender_worker", "ERROR"):
                worker.run()
        backoff.assert_called_once_with(1)
        first, retry, remaining = [
            call.args[0] for call in self.sender.send_batch.call_args_list
        ]
        self.assertEqual([entry[2]["id"] for entry in retry], ["0", "1", "2"])
        self.assertIs(first[0][2], retry[0][2])
        self.assertIs(first[1][2], retry[1][2])
        self.assertEqual(remaining[0][2]["id"], "3")
        self.assertEqual(translator.call_count, 4)

    def test_individual_retry_skips_success_and_permanent_failure(self):
        sender = PrintSender()
        worker = SenderWorker("test", sender, batch={"size": 4})
        for number in range(4):
            worker.submit({"number": number}, self.reading, self.context)

        def deliver(name, settings, payload):
            if settings["number"] == 1:
                raise PermanentDeliveryError()
            if settings["number"] == 2:
                if send.call_count == 3:
                    raise TimeoutError()
                worker.stopping.set()

        with (
            patch.object(sender, "send_message", side_effect=deliver) as send,
            patch.object(worker, "wait_for_retry", return_value=True) as wait,
            self.assertLogs("utils.sender_worker", "ERROR"),
        ):
            worker.run()
        wait.assert_called_once_with(1)
        self.assertEqual(
            [call.args[1]["number"] for call in send.call_args_list], [0, 1, 2, 2, 3]
        )
        self.assertEqual(self.reading.to_json.call_count, 4)

    def test_shutdown_interrupts_retry_wait(self):
        worker = SenderWorker("test", self.sender)
        failed = Event()

        def offline(*args):
            failed.set()
            raise OSError("offline")

        self.sender.send_message.side_effect = offline
        worker.submit({}, self.reading, self.context)
        with self.assertLogs("utils.sender_worker", "ERROR"):
            worker.start()
            try:
                self.assertTrue(failed.wait(2))
            finally:
                worker.stop()
        self.sender.send_message.assert_called_once()

    def test_invalid_batch_settings_fail_before_worker_starts(self):
        invalid = [
            False,
            {"size": 0},
            {"size": True},
            {"timeout_seconds": 0},
            {"timeout_seconds": float("inf")},
            {"timeout_seconds": "30"},
        ]
        for batch in invalid:
            with self.subTest(batch=batch), self.assertRaises(ValueError):
                SenderWorker("test", self.sender, batch=batch)


class BulkSenderTests(unittest.TestCase):
    def test_file_writes_one_block_per_filename_in_arrival_order(self):
        sender = FileSender()
        sender.setup({})
        first, second = Mock(), Mock()
        sender.files = {"a.json": first, "b.json": second}
        sender.send_batch(
            [
                ("kitchen", {"filename": "a.json"}, {"name": "kitchen"}),
                ("office", {"filename": "b.json"}, {"name": "office"}),
                ("hall", {"filename": "a.json"}, {"name": "hall"}),
            ]
        )
        for file, names in [(first, ["kitchen", "hall"]), (second, ["office"])]:
            file.write.assert_called_once()
            text = file.write.call_args.args[0]
            self.assertTrue(text.endswith("\n"))
            self.assertEqual(
                [json.loads(line)["name"] for line in text.splitlines()], names
            )

    @unittest.skipUnless(find_spec("pymongo"), "PyMongo is optional")
    def test_mongodb_inserts_independent_documents_in_one_call(self):
        from senders.mongodb import MongoDBSender

        sender = MongoDBSender()
        sender.collection = Mock()
        shared = {"temperature": 21.5}
        sender.send_batch([("kitchen", {}, shared), ("office", {}, shared)])
        sender.collection.insert_many.assert_called_once_with(
            [shared, shared], ordered=False
        )
        documents = sender.collection.insert_many.call_args.args[0]
        self.assertIsNot(documents[0], documents[1])
        self.assertIsNot(documents[0], shared)

    @unittest.skipUnless(find_spec("influxdb_client"), "InfluxDB client is optional")
    def test_influxdb_writes_valid_points_with_individual_measurements(self):
        from senders.influxdb import InfluxDBSender

        sender = InfluxDBSender()
        sender.write_api = Mock()
        sender.bucket = "sensors"
        typemap = {"name": "tag", "timestamp": "time", "temperature": "field"}
        kitchen = {"name": "kitchen", "timestamp": 123, "temperature": 21.5}
        garden = {**kitchen, "name": "garden"}
        with self.assertLogs("senders._abc", "ERROR"):
            sender.send_batch(
                [
                    ("kitchen", {"measurement": "inside", "typemap": typemap}, kitchen),
                    ("invalid", {}, kitchen),
                    ("garden", {"measurement": "outside", "typemap": typemap}, garden),
                ]
            )
        sender.write_api.write.assert_called_once()
        args = sender.write_api.write.call_args.kwargs
        self.assertEqual(args["bucket"], "sensors")
        self.assertEqual(
            [point.to_line_protocol() for point in args["record"]],
            [
                "inside,name=kitchen temperature=21.5 123",
                "outside,name=garden temperature=21.5 123",
            ],
        )
