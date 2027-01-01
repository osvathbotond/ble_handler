from __future__ import annotations

from dataclasses import dataclass
from struct import Struct
from time import time

_PACKET = Struct("<BBH6shHHBBB")


@dataclass
class PVVXData:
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
            "temperature_centi": self.temperature,
            "humidity_centi": self.humidity,
            "battery_percent": self.battery_level,
            "battery_mv": self.battery_mv,
            "counter": self.counter,
            "flags": self.flags,
        }


def check_type(message: bytes) -> bool:
    return len(message) >= _PACKET.size and message.startswith(b"\x12\x16\x1a\x18")


def decode(message: bytes) -> PVVXData:
    if not check_type(message):
        raise ValueError(
            "Expected a complete PVVX service data field (19 bytes, UUID 0x181A)"
        )

    size, uid, uuid, mac, temperature, humidity, voltage, level, counter, flags = (
        _PACKET.unpack_from(message)
    )
    return PVVXData(
        size,
        uid,
        uuid,
        list(mac),
        temperature,
        humidity,
        voltage,
        level,
        counter,
        flags,
        int(time()),
    )
