import unittest
from importlib.util import find_spec
from time import time

from receivers import _pvvx_data_py, pvvx_data
from utils.plugin_manager import get_receiver

if find_spec("receivers._pvvx_data_cpp") is not None:
    from receivers import _pvvx_data_cpp
else:
    _pvvx_data_cpp = None


PACKET = bytes.fromhex("12 16 1a 18 01 02 03 04 05 06 2e fb 89 13 b8 0b 64 fe 81")


class DecoderCases:
    def test_decodes_all_fields_and_json(self):
        before = int(time())
        reading = self.decoder.from_message(PACKET)
        self.assertLessEqual(before, reading.timestamp)
        self.assertLessEqual(reading.timestamp, int(time()))
        self.assertEqual((reading.size, reading.uid, reading.UUID), (18, 22, 0x181A))
        self.assertEqual(reading.MAC, [1, 2, 3, 4, 5, 6])
        self.assertEqual(reading.temperature, -1234)
        self.assertEqual(reading.humidity, 5001)
        self.assertEqual(reading.battery_mv, 3000)
        self.assertEqual(reading.battery_level, 100)
        self.assertEqual(reading.counter, 254)
        self.assertEqual(reading.flags, 0x81)
        self.assertEqual(
            reading.to_json("kitchen"),
            {
                "name": "kitchen",
                "timestamp": reading.timestamp,
                "temperature": -12.34,
                "humidity": 50.01,
                "battery": 100,
            },
        )

    def test_accepts_trailing_fields(self):
        data = PACKET + bytes.fromhex("02 01 06")
        self.assertTrue(self.decoder.check_type(data))
        self.assertEqual(self.decoder.from_message(data).flags, 0x81)

    def test_rejects_truncated_packets_and_wrong_headers(self):
        invalid = [PACKET[:size] for size in range(len(PACKET))]
        invalid.extend([
            b"\x11" + PACKET[1:],
            b"\x12\xff" + PACKET[2:],
            b"\x12\x16\x18\x1a" + PACKET[4:],
        ])
        for data in invalid:
            with self.subTest(data=data.hex()):
                self.assertFalse(self.decoder.check_type(data))
                with self.assertRaises(ValueError):
                    self.decoder.from_message(data)


class PythonDecoderTests(DecoderCases, unittest.TestCase):
    decoder = _pvvx_data_py.PVVXData


@unittest.skipIf(_pvvx_data_cpp is None, "Build the C++ extension with ./build.sh")
class NativeDecoderTests(DecoderCases, unittest.TestCase):
    decoder = _pvvx_data_cpp.PVVXData if _pvvx_data_cpp else None


class ReceiverRegistrationTests(unittest.TestCase):
    def test_registers_preferred_decoder(self):
        preferred = _pvvx_data_cpp or _pvvx_data_py
        self.assertIs(pvvx_data.PVVXData, preferred.PVVXData)
        self.assertIs(get_receiver("pvvx"), preferred.PVVXData)
