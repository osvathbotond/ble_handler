import unittest
from importlib.util import find_spec
from time import time
from types import ModuleType
from typing import TYPE_CHECKING

from decoders import _pvvx_data_py, pvvx
from translators import ReadingContext
from utils.plugin_manager import get_decoder, get_translator, load_translators

if find_spec("decoders._pvvx_data_cpp") is not None:
    from decoders import _pvvx_data_cpp
else:
    _pvvx_data_cpp = None


PACKET = bytes.fromhex("12 16 1a 18 01 02 03 04 05 06 2e fb 89 13 b8 0b 64 fe 81")


if TYPE_CHECKING:
    DecoderBase = unittest.TestCase
else:
    DecoderBase = object


class DecoderCases(DecoderBase):
    decoder: ModuleType

    def test_decodes_all_fields_and_json(self):
        before = int(time())
        reading = self.decoder.decode(PACKET)
        self.assertLessEqual(before, reading.timestamp)
        self.assertLessEqual(reading.timestamp, int(time()))
        self.assertEqual((reading.size, reading.uid, reading.UUID), (18, 22, 0x181A))
        self.assertEqual(reading.MAC, [1, 2, 3, 4, 5, 6])
        self.assertEqual(reading.temperature, -1234)
        self.assertEqual(reading.humidity, 5001)
        self.assertEqual(reading.battery_mv, 3000)
        self.assertEqual(reading.battery_level, 100)
        self.assertEqual(reading.counter, 254)
        self.assertEqual(pvvx.PVVXDecoder.dedup_key(reading), 254)
        self.assertEqual(reading.flags, 0x81)
        self.assertEqual(
            reading.to_json("kitchen"),
            {
                "name": "kitchen",
                "timestamp": reading.timestamp,
                "temperature_centi": -1234,
                "humidity_centi": 5001,
                "battery_percent": 100,
                "battery_mv": 3000,
                "counter": 254,
                "flags": 0x81,
            },
        )

    def test_minimal_translator_converts_measurements(self):
        load_translators()
        translate = get_translator("pvvx_minimal", "pvvx")
        reading = self.decoder.decode(PACKET)
        context = ReadingContext(
            mac="06:05:04:03:02:01", name="kitchen", measurement_id="id"
        )
        self.assertEqual(
            translate(reading, context),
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
        self.assertEqual(self.decoder.decode(data).flags, 0x81)

    def test_rejects_truncated_packets_and_wrong_headers(self):
        invalid = [PACKET[:size] for size in range(len(PACKET))]
        invalid.extend(
            [
                b"\x11" + PACKET[1:],
                b"\x12\xff" + PACKET[2:],
                b"\x12\x16\x18\x1a" + PACKET[4:],
            ]
        )
        for data in invalid:
            with self.subTest(data=data.hex()):
                self.assertFalse(self.decoder.check_type(data))
                with self.assertRaises(ValueError):
                    self.decoder.decode(data)


class PythonDecoderTests(DecoderCases, unittest.TestCase):
    decoder = _pvvx_data_py


@unittest.skipIf(_pvvx_data_cpp is None, "Build the C++ extension with ./build_cpp.sh")
class NativeDecoderTests(DecoderCases, unittest.TestCase):
    decoder = _pvvx_data_cpp or _pvvx_data_py


class DecoderRegistrationTests(unittest.TestCase):
    def test_registers_preferred_decoder(self):
        preferred = _pvvx_data_cpp or _pvvx_data_py
        decoder = get_decoder("pvvx")
        self.assertIs(decoder, pvvx.PVVXDecoder)
        self.assertIs(pvvx.PVVXData, preferred.PVVXData)
        self.assertTrue(decoder.check_type(PACKET))
        self.assertIsInstance(decoder.decode(PACKET), pvvx.PVVXData)
