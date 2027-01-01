import json
import unittest
from importlib.util import find_spec
from threading import Event
from unittest.mock import Mock, patch

from senders._abc import Batch
from senders.file import FileSender
from senders.print import PrintSender
from translators import ReadingContext
from utils.sender_worker import SenderWorker, build_payload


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
        for _ in range(3):
            worker.submit({}, self.reading, self.context)
        worker.queue.put(None)
        with patch("utils.sender_worker.monotonic", side_effect=[0, 5, 10, 11, 12]):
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
        self.sender.send_message.side_effect = [OSError("offline")] * 8 + [None, None]
        worker.submit({}, self.reading, self.context)
        worker.submit({}, self.reading, self.context)
        worker.queue.put(None)
        with patch.object(worker.stopping, "wait", return_value=False) as wait:
            with self.assertLogs("utils.sender_worker", "ERROR"):
                worker.run()
        self.assertEqual(
            [call.args[0] for call in wait.call_args_list], [1, 2, 4, 8, 16, 32, 60, 60]
        )
        self.assertEqual(self.reading.to_json.call_count, 2)
        self.assertEqual(self.sender.send_message.call_count, 10)

    def test_batch_retry_keeps_original_entries(self):
        worker = SenderWorker("test", self.sender, batch={"size": 2})
        self.sender.send_batch.side_effect = [TimeoutError(), None]
        for _ in range(2):
            worker.submit({}, self.reading, self.context)
        worker.queue.put(None)
        with patch.object(worker.stopping, "wait", return_value=False):
            with self.assertLogs("utils.sender_worker", "ERROR"):
                worker.run()
        first, retry = self.sender.send_batch.call_args_list
        self.assertIs(first.args[0], retry.args[0])
        self.assertEqual(self.reading.to_json.call_count, 2)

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
