import logging
from abc import ABC
from abc import abstractmethod
from collections.abc import Callable, Iterator
from typing import TypeVar

from decoders._abc import Reading


logger = logging.getLogger(__name__)
Batch = list[tuple[str, dict, Reading]]
Record = TypeVar("Record")


def batch_records(
    batch: Batch, convert: Callable[[str, dict, Reading], Record]
) -> Iterator[Record]:
    """Keep a malformed reading from preventing the rest of a batch from being sent."""
    for name, settings, reading in batch:
        try:
            yield convert(name, settings, reading)
        except Exception:
            logger.exception("Failed to prepare %s reading for batch", name)


class Sender(ABC):
    @abstractmethod
    def setup(self, config: dict) -> None: ...

    @abstractmethod
    def teardown(self) -> None: ...

    @abstractmethod
    def send_message(self, name: str, settings: dict, reading: Reading) -> None: ...

    def send_batch(self, batch: Batch) -> None:
        """Deliver each reading independently unless the sender supports bulk writes."""
        for name, settings, reading in batch:
            try:
                self.send_message(name, settings, reading)
            except Exception:
                logger.exception("%s failed to send %s", type(self).__name__, name)
