import json
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

from main import Discover, Main
from senders.http import HttpSender
from senders.ntfy import NtfySender
from utils import plugin_manager
from utils.device import Device
from translators import ReadingContext


PACKET = bytes.fromhex("12 16 1a 18 01 02 03 04 05 06 2e fb 89 13 b8 0b 64 fe 81")
FLAGS = bytes.fromhex("02 01 06")
MAC = "06:05:04:03:02:01"


def packet_with_counter(counter: int) -> bytes:
    return PACKET[:-2] + bytes([counter, PACKET[-1]])


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.slow = Mock()
        self.fast = Mock()
        senders = patch.dict(
            plugin_manager.get_senders(), slow=lambda: self.slow, fast=lambda: self.fast
        )
        senders.start()
        self.addCleanup(senders.stop)
        config = {
            "devices": {
                MAC: {
                    "name": "kitchen",
                    "decoder": "pvvx",
                    "senders": {"slow": {}, "fast": {"topic": "temperatures"}},
                }
            },
            "senders": {"slow": {}, "fast": {}},
        }
        with TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps(config))
            with patch("main.load_senders"):
                self.gateway = Main(path)

    def test_silence_monitoring_is_independent_of_measurement_delivery(self):
        config = self.gateway.config.config
        config["senders"]["battery"] = {"type": "ntfy", "topic": "battery"}
        config["devices"][MAC]["monitoring"] = {
            "silence": {"sender": "battery", "timeout_seconds": 30}
        }

        def scan(handler, stop_event, addresses, *, check_silence):
            check_silence()
            check_silence()
            check_silence()
            handler(MAC, 3, PACKET, -40)
            handler(MAC, 3, PACKET, -40)
            check_silence()
            check_silence()

        with (
            patch.dict(plugin_manager.get_senders(), ntfy=NtfySender),
            patch("main.scan", scan),
            patch("main.monotonic", side_effect=[0, 30, 60, 99, 100]),
            patch("utils.device.monotonic", side_effect=[60, 70]),
            patch.object(NtfySender, "send_payload") as publish,
        ):
            self.gateway.devices = self.gateway.config.get_devices()
            self.gateway.main()

        self.fast.send_message.assert_called_once()
        self.assertEqual(publish.call_count, 2)
        for call in publish.call_args_list:
            self.assertEqual(call.args[0]["topic"], "battery")
            self.assertIn("kitchen", call.args[0]["title"])

    def test_silence_rejects_measurement_only_sender(self):
        config = self.gateway.config.config
        config["senders"]["fast"] = {"type": "http"}
        config["devices"][MAC]["monitoring"] = {
            "silence": {"sender": "fast", "timeout_seconds": 30}
        }
        with (
            patch.dict(plugin_manager.get_senders(), http=HttpSender),
            self.assertRaisesRegex(ValueError, "fast.*does not support alerts"),
        ):
            self.gateway.config.get_devices()

    def test_named_instances_retry_independently(self):
        delivered = Event()
        self.slow.send_message.side_effect = TimeoutError()
        self.fast.send_message.side_effect = lambda *args: delivered.set()
        factory = Mock(side_effect=[self.slow, self.fast])
        config = self.gateway.config.config
        config["senders"] = {
            "slow": {"type": "database", "address": "first"},
            "fast": {"type": "database", "address": "second"},
        }

        def scan(handler, stop_event, addresses):
            handler(MAC, 3, PACKET, -40)
            self.assertTrue(delivered.wait(3))

        with (
            patch.dict(plugin_manager.get_senders(), database=factory),
            patch("main.scan", scan),
            self.assertLogs("utils.sender_worker", "ERROR"),
        ):
            self.gateway.devices = self.gateway.config.get_devices()
            self.gateway.main()

        self.slow.setup.assert_called_once_with({"address": "first"})
        self.fast.setup.assert_called_once_with({"address": "second"})
        self.fast.send_message.assert_called_once()
        self.slow.teardown.assert_called_once()
        self.fast.teardown.assert_called_once()

    def test_unknown_sender_type_reports_instance(self):
        self.gateway.config.config["senders"]["slow"] = {"type": "missing"}
        with self.assertRaisesRegex(ValueError, "slow.*missing"):
            self.gateway.config.get_devices()

    def test_legacy_receiver_key_reports_migration(self):
        config = {"name": "kitchen", "receiver": "pvvx", "senders": {}}
        with self.assertRaisesRegex(ValueError, "replace 'receiver' with 'decoder'"):
            Device(MAC, config)

    def test_default_config_is_relative_to_entry_point(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config.json").write_text(json.dumps(self.gateway.config.config))
            entry_point = root / "src" / "main.py"
            with patch("main.__file__", entry_point), patch("main.load_senders"):
                gateway = Main()
        self.assertEqual(list(gateway.devices), [MAC])

    def test_discovery_and_delivery_match_complete_fields(self):
        discovery = Discover()
        ignored = [FLAGS, PACKET[:-1], b"\x12\xff" + PACKET[2:]]
        valid = [
            FLAGS + PACKET,
            packet_with_counter(255),
            packet_with_counter(0) + FLAGS,
        ]

        def scan(handler, stop_event, addresses):
            self.assertEqual(list(addresses), [MAC])
            for data in ignored + valid:
                handler(MAC, 3, data, -40)
            raise KeyboardInterrupt

        for data in ignored:
            discovery.le_advertise_packet_handler(MAC, 3, data, -40)
        self.assertEqual(discovery.devices, {})
        for data in valid:
            discovery.devices.clear()
            discovery.le_advertise_packet_handler(MAC, 3, data, -40)
            self.assertEqual(discovery.devices, {MAC: "pvvx"})

        with patch("main.scan", scan):
            self.assertEqual(self.gateway.main(), 0)
        self.assertEqual(self.fast.send_message.call_count, 3)
        for call, counter in zip(self.fast.send_message.call_args_list, [254, 255, 0]):
            name, settings, payload = call.args
            self.assertEqual(name, "kitchen")
            self.assertEqual(settings, {"topic": "temperatures"})
            self.assertEqual(payload["counter"], counter)
        self.slow.teardown.assert_called_once()
        self.fast.teardown.assert_called_once()

    def test_deduplicates_per_device_before_dispatch_and_allows_rollover(self):
        other_mac = "66:55:44:33:22:11"
        self.gateway.devices[other_mac] = Device(
            other_mac, {"name": "office", "decoder": "pvvx", "senders": {"fast": {}}}
        )

        def scan(handler, stop_event, addresses):
            for counter in (0, 0, 255, 255, 0, 0):
                handler(MAC, 3, packet_with_counter(counter), -40)
                handler(other_mac, 3, packet_with_counter(counter), -60)

        with patch("main.scan", scan):
            self.gateway.main()

        received = [
            (call.args[0], call.args[2]["counter"])
            for call in self.fast.send_message.call_args_list
        ]
        self.assertEqual(
            received,
            [
                ("kitchen", 0),
                ("office", 0),
                ("kitchen", 255),
                ("office", 255),
                ("kitchen", 0),
                ("office", 0),
            ],
        )
        self.assertEqual(self.slow.send_message.call_count, 3)

    def test_decoder_without_dedup_key_forwards_every_reading(self):
        config = {"name": "kitchen", "decoder": "other", "senders": {}}
        decoder = Mock(spec=["check_type", "decode"])
        with patch.dict(plugin_manager.get_decoders(), other=decoder):
            device = Device(MAC, config)
        sender = Mock()
        device.senders = [sender]
        reading = Mock(counter=42)
        device.dispatch(reading)
        device.dispatch(reading)
        self.assertEqual(sender.call_count, 2)

    def test_tuple_keys_and_none_are_handled_per_reading(self):
        config = {"name": "kitchen", "decoder": "other", "senders": {}}
        decoder = Mock()
        decoder.dedup_key.side_effect = [(1, 0), (1, 0), (1, 1), None, None, (1, 1)]
        with patch.dict(plugin_manager.get_decoders(), other=decoder):
            device = Device(MAC, config)
        sender = Mock()
        device.senders = [sender]
        readings = [Mock(spec=["to_json"]) for _ in range(6)]
        for reading in readings:
            device.dispatch(reading)
        forwarded = [call.args[0] for call in sender.call_args_list]
        self.assertEqual(forwarded, [readings[i] for i in (0, 2, 3, 4, 5)])

    def test_pvvx_accepts_unchanged_measurements_with_new_counters(self):
        def scan(handler, stop_event, addresses):
            for counter in (254, 254, 255):
                handler(MAC, 3, packet_with_counter(counter), -40)

        with patch("main.scan", scan):
            self.gateway.main()
        temperatures = [
            call.args[2]["temperature_centi"]
            for call in self.fast.send_message.call_args_list
        ]
        self.assertEqual(temperatures, [-1234, -1234])

    def test_translator_is_selected_per_sender(self):
        config = {
            "name": "kitchen",
            "decoder": "pvvx",
            "senders": {"slow": {"translator": "pvvx_d1"}, "fast": {}},
        }
        self.gateway.devices[MAC] = Device(MAC, config)

        def scan(handler, stop_event, addresses):
            handler(MAC, 3, PACKET, -40)

        with patch("main.scan", scan):
            self.gateway.main()
        _, settings, data = self.slow.send_message.call_args.args
        self.assertEqual(settings, {})
        self.assertEqual(data["temperature_centi"], -1234)
        self.assertEqual(data["mac_address"], MAC)
        self.assertIn("id", data)
        original = self.fast.send_message.call_args.args[2]
        self.assertEqual(original["temperature_centi"], -1234)
        self.assertNotIn("id", original)

    def test_failed_translation_does_not_block_other_senders(self):
        config = {
            "name": "kitchen",
            "decoder": "pvvx",
            "senders": {"slow": {"translator": "pvvx_d1"}, "fast": {}},
        }
        translate = Mock(side_effect=ValueError("invalid reading"))
        with patch("utils.device.get_translator", return_value=translate):
            self.gateway.devices[MAC] = Device(MAC, config)

        def scan(handler, stop_event, addresses):
            handler(MAC, 3, PACKET, -40)

        with patch("main.scan", scan), self.assertLogs("utils.sender_worker", "ERROR"):
            self.gateway.main()
        self.slow.send_message.assert_not_called()
        self.fast.send_message.assert_called_once()

    def test_translators_share_one_immutable_context_per_reading(self):
        config = {
            "name": "kitchen",
            "decoder": "pvvx",
            "senders": {
                "slow": {"translator": "pvvx_d1"},
                "fast": {"translator": "pvvx_d1"},
            },
        }
        translate = Mock(wraps=plugin_manager.get_translator("pvvx_d1", "pvvx"))
        with patch("utils.device.get_translator", return_value=translate):
            self.gateway.devices[MAC] = Device(MAC, config)

        def scan(handler, stop_event, addresses):
            # The embedded address differs from the configured advertising address.
            packet = PACKET[:4] + bytes.fromhex("d9 44 88 38 c1 a4") + PACKET[10:]
            handler(MAC, 3, packet, -40)
            handler(MAC, 3, packet, -41)

        with (
            patch("main.scan", scan),
            patch("utils.device.uuid4", return_value="test-id") as uuid,
        ):
            self.gateway.main()
        uuid.assert_called_once()
        self.slow.send_message.assert_called_once()
        self.fast.send_message.assert_called_once()
        self.assertEqual(translate.call_count, 2)
        context = translate.call_args_list[0].args[1]
        self.assertIs(context, translate.call_args_list[1].args[1])
        self.assertEqual(
            context, ReadingContext(mac=MAC, name="kitchen", measurement_id="test-id")
        )
        with self.assertRaises(FrozenInstanceError):
            context.name = "changed"
        for sender in (self.slow, self.fast):
            data = sender.send_message.call_args.args[2]
            self.assertEqual(data["mac_address"], MAC)
            self.assertEqual(data["id"], "test-id")

    def test_invalid_translators_fail_at_device_setup(self):
        config: dict = {
            "name": "kitchen",
            "decoder": "pvvx",
            "senders": {"fast": {"translator": "missing"}},
        }
        with self.assertRaisesRegex(ValueError, "Unknown translator"):
            Device(MAC, config)

        config["senders"]["fast"]["translator"] = "pvvx_d1"
        config["decoder"] = "other"
        with patch.dict(plugin_manager.get_decoders(), other=Mock()):
            with self.assertRaisesRegex(ValueError, 'requires decoder "pvvx"'):
                Device(MAC, config)

    def test_batch_shares_sender_across_devices_and_flushes_on_shutdown(self):
        config = self.gateway.config.config["senders"]
        config["fast"]["batch"] = {"size": 2, "timeout_seconds": 30}
        other_mac = "66:55:44:33:22:11"
        self.gateway.devices[other_mac] = Device(
            other_mac,
            {
                "name": "office",
                "decoder": "pvvx",
                "senders": {"fast": {"topic": "office", "translator": "pvvx_d1"}},
            },
        )

        def scan(handler, stop_event, addresses):
            handler(MAC, 3, PACKET, -40)
            handler(other_mac, 3, PACKET, -50)
            handler(MAC, 3, packet_with_counter(255), -40)
            raise KeyboardInterrupt

        with patch("main.scan", scan):
            self.gateway.main()
        self.fast.setup.assert_called_once_with({})
        self.fast.send_message.assert_not_called()
        first, last = [call.args[0] for call in self.fast.send_batch.call_args_list]
        self.assertEqual(len(first), 2)
        self.assertEqual(len(last), 1)
        self.assertEqual(first[0][:2], ("kitchen", {"topic": "temperatures"}))
        self.assertEqual(first[1][:2], ("office", {"topic": "office"}))
        self.assertEqual(first[1][2]["mac_address"], other_mac)
        self.assertEqual(last[0][2]["counter"], 255)
        self.assertEqual(self.slow.send_message.call_count, 2)

    def test_slow_sender_drops_only_its_newest_reading(self):
        blocked, release, delivered = Event(), Event(), Event()
        first_batch = Event()

        def slow(name, settings, payload):
            if payload["counter"] == 0:
                blocked.set()
                release.wait(5)

        def fast(name, settings, payload):
            if payload["counter"] == 50:
                first_batch.set()
            if payload["counter"] == 101:
                delivered.set()

        def scan(handler, stop_event, addresses):
            try:
                handler(MAC, 3, packet_with_counter(0), -40)
                self.assertTrue(blocked.wait(2))
                for counter in range(1, 102):
                    handler(MAC, 3, packet_with_counter(counter), -40)
                    if counter == 50:
                        self.assertTrue(first_batch.wait(2))
                self.assertTrue(delivered.wait(2))
                self.assertEqual(self.slow.send_message.call_count, 1)
            finally:
                release.set()

        self.slow.send_message.side_effect = slow
        self.fast.send_message.side_effect = fast
        self.gateway.config.config["senders"]["slow"]["queue_limit"] = 101
        with patch("main.scan", scan):
            with self.assertLogs("utils.sender_worker", "WARNING") as logs:
                self.gateway.main()
        self.assertIn("slow queue full", logs.output[0])
        self.slow.setup.assert_called_once_with({})
        self.assertEqual(self.fast.send_message.call_count, 102)
        counters = [
            call.args[2]["counter"] for call in self.slow.send_message.call_args_list
        ]
        self.assertEqual(counters, list(range(101)))

    def test_sender_failures_are_logged_and_cleanup_continues(self):
        self.slow.send_message.side_effect = [OSError("write failed"), None]
        self.slow.teardown.side_effect = OSError("close failed")

        def scan(handler, stop_event, addresses):
            handler(MAC, 3, packet_with_counter(255), -40)
            handler(MAC, 3, PACKET, -40)
            raise OSError("scan failed")

        with patch("main.scan", scan):
            with self.assertLogs("utils", "ERROR") as logs:
                with self.assertRaisesRegex(OSError, "scan failed"):
                    self.gateway.main()
        self.assertEqual(self.slow.send_message.call_count, 2)
        self.assertEqual(self.fast.send_message.call_count, 2)
        self.fast.teardown.assert_called_once()
        self.assertIn("write failed", logs.output[0])
        self.assertIn("close failed", logs.output[1])
