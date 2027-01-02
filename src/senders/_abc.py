import logging
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from typing import TypeVar

logger = logging.getLogger(__name__)
Batch = list[tuple[str, dict, dict]]
Record = TypeVar("Record")


def batch_records(
    batch: Batch, convert: Callable[[str, dict, dict], Record]
) -> Iterator[Record]:
    """Keep a malformed reading from preventing the rest of a batch from being sent."""
    for name, settings, payload in batch:
        try:
            yield convert(name, settings, payload)
        except Exception:
            logger.exception("Failed to prepare %s reading for batch", name)


class PermanentDeliveryError(RuntimeError):
    """The sender cannot deliver this payload by retrying it."""


class Sender(ABC):
    @abstractmethod
    def setup(self, config: dict) -> None: ...

    @abstractmethod
    def teardown(self) -> None: ...

    def set_shutdown_deadline(self, deadline: float) -> None:
        """Allow senders with timeouts to cap final requests by the remaining budget."""

    @abstractmethod
    def send_message(self, name: str, settings: dict, payload: dict) -> None: ...

    def send_alert(self, name: str, alert: dict) -> None:
        """Optionally deliver a monitoring event outside the measurement stream."""
        raise PermanentDeliveryError(f"{type(self).__name__} does not support alerts")

    def send_batch(self, batch: Batch) -> None:
        """Deliver each reading independently unless the sender supports bulk writes."""
        for name, settings, payload in batch:
            try:
                self.send_message(name, settings, payload)
            except Exception:
                logger.exception("%s failed to send %s", type(self).__name__, name)
