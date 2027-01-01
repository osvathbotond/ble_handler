import sys
import unittest
from threading import Event
from unittest.mock import Mock, call, patch

from utils.bluetooth_utils import advertising_fields, parse_advertising_reports, scan


FLAGS = bytes.fromhex("02 01 06")
FIRST = ("06:05:04:03:02:01", 3, FLAGS, -40)
SECOND = ("66:55:44:33:22:11", 0, b"", -80)
EVENT = bytes.fromhex(
    "04 3e 19 02 02"
    " 03 00 01 02 03 04 05 06 03 02 01 06 d8"
    " 00 01 11 22 33 44 55 66 00 b0"
)


class PacketTests(unittest.TestCase):
    def test_multiple_reports_keep_their_own_address_data_and_rssi(self):
        self.assertEqual(parse_advertising_reports(EVENT), [FIRST, SECOND])

    def test_rejects_malformed_events_without_delivering_partial_reports(self):
        for size in range(len(EVENT)):
            self.assertEqual(parse_advertising_reports(EVENT[:size]), [])
        for index, value in [(0, 0), (1, 0), (3, 1), (4, 1), (4, 3), (13, 32)]:
            packet = bytearray(EVENT)
            packet[index] = value
            self.assertEqual(parse_advertising_reports(bytes(packet)), [])
        self.assertEqual(parse_advertising_reports(b"\x04\x3e\x18" + EVENT[3:-1]), [])

    def test_fields_stop_at_padding_or_truncated_data(self):
        for tail in (b"\x00" + FLAGS, b"\x04\x16\x1a"):
            self.assertEqual(list(advertising_fields(FLAGS + tail)), [FLAGS])


class ScanTests(unittest.TestCase):
    def setUp(self):
        self.bluez = Mock()
        self.sock = self.bluez.hci_open_dev.return_value
        self.bluez.hci_filter_new.return_value = b"new"
        self.stop = Event()
        self.handler = Mock()
        modules = {
            "bluetooth": Mock(_bluetooth=self.bluez),
            "bluetooth._bluetooth": self.bluez,
        }
        bluez_patch = patch.dict(sys.modules, modules)
        bluez_patch.start()
        self.addCleanup(bluez_patch.stop)
        select_patch = patch("utils.bluetooth_utils.select")
        self.select = select_patch.start()
        self.addCleanup(select_patch.stop)

    def assert_clean_shutdown(self):
        self.sock.getsockopt.assert_not_called()
        self.sock.setsockopt.assert_called_once_with(
            self.bluez.SOL_HCI, self.bluez.HCI_FILTER, b"new"
        )
        self.bluez.hci_send_cmd.assert_called_with(self.sock, 8, 12, b"\x00\x00")
        self.sock.close.assert_called_once()

    def test_idle_shutdown(self):
        def idle(*args):
            self.stop.set()
            return [], [], []

        self.select.side_effect = idle
        scan(self.handler, self.stop)
        self.sock.recv.assert_not_called()
        self.assert_clean_shutdown()

    def test_read_error_disables_scan_and_closes_socket(self):
        self.sock.recv.side_effect = OSError("adapter disconnected")
        with self.assertRaises(OSError):
            scan(self.handler)
        self.assert_clean_shutdown()

    def test_handler_failure_does_not_skip_next_report(self):
        self.sock.recv.side_effect = [EVENT, KeyboardInterrupt]
        self.handler.side_effect = [ValueError("bad reading"), None]
        with self.assertLogs("utils.bluetooth_utils", "ERROR") as logs:
            with self.assertRaises(KeyboardInterrupt):
                scan(self.handler)
        self.assertIn(FIRST[0], logs.output[0])
        self.assertEqual(self.handler.call_args_list, [call(*FIRST), call(*SECOND)])
        self.assert_clean_shutdown()

    def test_filters_each_report_by_address(self):
        self.sock.recv.side_effect = [EVENT, KeyboardInterrupt]
        with self.assertRaises(KeyboardInterrupt):
            scan(self.handler, mac_addr={SECOND[0]})
        self.handler.assert_called_once_with(*SECOND)
