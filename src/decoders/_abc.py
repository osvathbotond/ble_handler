from typing import Protocol


class Reading(Protocol):
    def to_json(self, name: str) -> dict: ...


class Decoder(Protocol):
    @staticmethod
    def check_type(message: bytes) -> bool: ...

    @staticmethod
    def decode(message: bytes) -> Reading: ...
