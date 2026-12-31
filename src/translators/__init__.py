from collections.abc import Callable
from dataclasses import dataclass

from decoders._abc import Reading


@dataclass(frozen=True, slots=True)
class ReadingContext:
    mac: str
    name: str
    measurement_id: str


Translator = Callable[[Reading, ReadingContext], dict]
