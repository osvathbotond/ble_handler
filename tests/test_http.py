import json
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch
from uuid import UUID

from main import Main
from senders._abc import Batch, PermanentDeliveryError
from senders.http import HttpSender
from senders.print import PrintSender
from utils.plugin_manager import get_senders


MAC = "A4:C1:38:88:44:D9"
PACKET = bytes.fromhex("12 16 1a 18 d9 44 88 38 c1 a4 2e fb 89 13 b8 0b 3b 01 00")
CONFIG = Path(__file__).resolve().parents[1] / "config.http.json"


class HttpSenderTests(unittest.TestCase):
    def test_gateway_posts_d1_fields_and_reuses_body_on_retry(self):
        retried = Event()

        def scan(handler, stop_event, addresses):
            self.assertEqual(list(addresses), [MAC])
            handler(MAC, 3, PACKET, -53)
            handler(MAC, 3, PACKET, -54)
            self.assertTrue(retried.wait(3))
            handler(MAC, 3, PACKET[:-2] + b"\x02\x00", -53)

        with (
            patch.dict(get_senders(), {"print": PrintSender, "http": HttpSender}),
            patch("main.load_senders"),
            patch("main.scan", scan),
        ):
            gateway = Main(CONFIG)
            with (
                patch.dict("os.environ", BLE_HTTP_TOKEN="test-token"),
                patch("senders._json_post.HTTPSConnection") as connection,
                patch("senders.print.print") as output,
                self.assertLogs("utils.sender_worker", "ERROR"),
            ):
                client = connection.return_value
                response = client.getresponse.return_value.__enter__.return_value
                response.status = 204

                def get_response():
                    if client.getresponse.call_count == 1:
                        raise TimeoutError()
                    retried.set()
                    return client.getresponse.return_value

                client.getresponse.side_effect = get_response
                self.assertEqual(gateway.main(), 0)
                requests = client.request.call_args_list

        self.assertEqual(output.call_count, 2)
        self.assertEqual(output.call_args.args[0]["temperature"], -12.34)
        self.assertEqual(output.call_args.args[0]["humidity"], 50.01)
        self.assertNotIn("id", output.call_args.args[0])
        self.assertNotIn("mac_address", output.call_args.args[0])
        self.assertEqual(len(requests), 3)
        self.assertEqual(client.close.call_count, 3)
        self.assertEqual(requests[0], requests[1])
        method, path, body, headers = requests[0].args
        self.assertEqual((method, path), ("POST", "/measurements"))
        self.assertEqual(headers["Authorization"], "Bearer test-token")
        self.assertEqual(headers["Content-Type"], "application/json")
        payload = json.loads(body)
        first_id = payload.pop("id")
        self.assertEqual(UUID(first_id).version, 4)
        self.assertEqual(
            payload,
            {
                "mac_address": MAC,
                "observed_at": output.call_args_list[0].args[0]["timestamp"],
                "temperature_centi": -1234,
                "humidity_centi": 5001,
                "battery_mv": 3000,
                "battery_percent": 59,
            },
        )
        self.assertNotEqual(first_id, json.loads(requests[2].args[2])["id"])

    def test_batch_retries_the_same_array_including_single_reading_batches(self):
        sender = HttpSender()
        sender.setup({"url": "https://example.com/measurements"})
        kitchen = {"name": "kitchen", "temperature": 21.5}
        office = {"name": "office", "temperature": 19.5}
        batch: Batch = [("kitchen", {}, kitchen), ("office", {}, office)]
        with patch.object(
            sender, "post", side_effect=[TimeoutError(), 204, 200]
        ) as post:
            with self.assertRaises(TimeoutError):
                sender.send_batch(batch)
            post.assert_called_once()
            sender.send_batch(batch)
            sender.send_batch(batch[:1])

        first, retry, partial = [call.args[0] for call in post.call_args_list]
        self.assertEqual(first, retry)
        self.assertEqual(json.loads(first), [kitchen, office])
        self.assertEqual(json.loads(partial), [kitchen])

    def test_transient_statuses_raise_after_one_request(self):
        sender = HttpSender()
        sender.setup({"url": "http://localhost:8000/readings", "retries": 1})
        payload = {"name": "sensor", "temperature": -12.34}
        for status in (408, 429, 503):
            with patch.object(sender, "post", return_value=status) as post:
                with self.assertRaisesRegex(RuntimeError, str(status)):
                    sender.send_message("sensor", {}, payload)
                post.assert_called_once()
                self.assertEqual(json.loads(post.call_args.args[0]), payload)

    def test_does_not_retry_rejected_requests_or_redirects(self):
        sender = HttpSender()
        sender.setup({"url": "https://example.com/measurements"})
        for status in (307, 400, 401, 403):
            with patch.object(sender, "post", return_value=status) as post:
                with self.assertRaisesRegex(PermanentDeliveryError, str(status)):
                    sender.send_message("sensor", {}, {"name": "sensor"})
                post.assert_called_once()

    def test_bearer_token_requires_https_and_a_configured_secret(self):
        sender = HttpSender()
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaisesRegex(ValueError, "BLE_HTTP_TOKEN"):
                sender.setup(
                    {"url": "https://example.com", "token_env": "BLE_HTTP_TOKEN"}
                )
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            sender.setup({"url": "http://localhost", "token_env": "BLE_HTTP_TOKEN"})
