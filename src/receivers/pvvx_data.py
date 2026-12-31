from __future__ import annotations

from receivers._abc import Receiver
from utils.plugin_manager import register_receiver

try:
    from receivers._pvvx_data import PVVXData as PVVXData

    register_receiver("pvvx")(PVVXData)

except ImportError:
    from dataclasses import dataclass
    from struct import Struct
    from time import time

    _PACKET = Struct("<BBH6shHHBBB")

    @register_receiver("pvvx")
    @dataclass
    class PVVXData(Receiver):
        size: int
        uid: int
        UUID: int
        MAC: list[int]
        temperature: int
        humidity: int
        battery_mv: int
        battery_level: int
        counter: int
        flags: int
        timestamp: int

        def to_json(self, name: str) -> dict:
            return {
                "name": name,
                "timestamp": self.timestamp,
                "temperature": self.temperature / 100,
                "humidity": self.humidity / 100,
                "battery": self.battery_level,
            }

        @staticmethod
        def check_type(message: bytes) -> bool:
            return len(message) >= _PACKET.size and message.startswith(
                b"\x12\x16\x1a\x18"
            )

        @classmethod
        def from_message(cls, message: bytes) -> PVVXData:
            if not cls.check_type(message):
                raise ValueError(
                    "Expected a complete PVVX service data field (19 bytes, UUID 0x181A)"
                )

            size, uid, uuid, mac, *measurements = _PACKET.unpack_from(message)
            return cls(size, uid, uuid, list(mac), *measurements, int(time()))
