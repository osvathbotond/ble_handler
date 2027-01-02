import logging
from collections import deque
from dataclasses import dataclass
from itertools import islice
from threading import TIMEOUT_MAX, Condition, Event, Thread
from time import monotonic

from decoders._abc import Reading
from senders._abc import Batch, PermanentDeliveryError, Sender
from translators import ReadingContext, Translator

logger = logging.getLogger(__name__)
QUEUE_LIMIT = 1000


def build_payload(
    reading: Reading, context: ReadingContext, translator: Translator | None = None
) -> dict:
    if translator is None:
        return reading.to_json(context.name)
    return translator(reading, context)


@dataclass(eq=False)
class PendingReading:
    settings: dict
    reading: Reading
    context: ReadingContext
    translator: Translator | None
    queued_at: float
    payload: dict | None = None


class SenderWorker:
    def __init__(self, name: str, sender: Sender, batch: dict | None = None) -> None:
        self.name = name
        self.sender = sender
        self.batch_size = 0
        self.batch_timeout = 0.0
        if batch is not None:
            if not isinstance(batch, dict):
                raise ValueError(f"{name} batch must be an object")
            self.batch_size = batch.get("size", 10)
            self.batch_timeout = batch.get("timeout_seconds", 30)
            if type(self.batch_size) is not int or self.batch_size < 1:
                raise ValueError(f"{name} batch size must be a positive integer")
            if (
                type(self.batch_timeout) not in (int, float)
                or not 0 < self.batch_timeout <= TIMEOUT_MAX
            ):
                raise ValueError(
                    f"{name} batch timeout_seconds must be positive and finite"
                )
        self.queue: deque[PendingReading] = deque()
        self.ready = Condition()
        self.stopping = Event()
        self.individual_batch = (
            getattr(type(sender), "send_batch", None) is Sender.send_batch
        )
        self.thread = Thread(target=self.run, name=f"sender-{name}")

    def start(self) -> None:
        if self.batch_size and self.individual_batch:
            logger.warning(
                "Batching enabled for %s, but it uses the default send_batch(): "
                "readings will be buffered and sent individually",
                self.name,
            )
        self.thread.start()

    def submit(
        self,
        settings: dict,
        reading: Reading,
        context: ReadingContext,
        translator: Translator | None = None,
    ) -> None:
        with self.ready:
            if len(self.queue) >= QUEUE_LIMIT:
                logger.warning(
                    "%s queue full, dropped %s reading", self.name, context.name
                )
                return
            self.queue.append(
                PendingReading(settings, reading, context, translator, monotonic())
            )
            self.ready.notify()

    def next_batch(self) -> list[PendingReading]:
        limit = self.batch_size or 1
        with self.ready:
            while not self.stopping.is_set():
                if not self.queue:
                    self.ready.wait()
                    continue
                remaining = self.queue[0].queued_at + self.batch_timeout - monotonic()
                # A prepared head is ready to retry as soon as backoff ends.
                if (
                    self.queue[0].payload is not None
                    or len(self.queue) >= limit
                    or remaining <= 0
                ):
                    break
                self.ready.wait(remaining)
            return list(islice(self.queue, limit))

    def discard(self, count: int) -> None:
        with self.ready:
            for _ in range(count):
                self.queue.popleft()

    def deliver(self, batch: Batch, *, bulk: bool) -> None:
        if bulk:
            self.sender.send_batch(batch)
        else:
            self.sender.send_message(*batch[0])

    def run(self) -> None:
        delay = 1
        bulk = bool(self.batch_size and not self.individual_batch)
        while pending := self.next_batch():
            batch: Batch = []
            for item in pending:
                try:
                    if item.payload is None:
                        item.payload = build_payload(
                            item.reading, item.context, item.translator
                        )
                except Exception:
                    logger.exception(
                        "%s failed to prepare %s", self.name, item.context.name
                    )
                    with self.ready:
                        self.queue.remove(item)
                    continue
                batch.append((item.context.name, item.settings, item.payload))

            if not batch:
                continue
            deliveries = [batch] if bulk else [[entry] for entry in batch]
            for delivery in deliveries:
                try:
                    self.deliver(delivery, bulk=bulk)
                except PermanentDeliveryError:
                    logger.exception(
                        "%s rejected %d readings", self.name, len(delivery)
                    )
                except Exception:
                    logger.exception(
                        "%s failed to send %d readings, retrying in %ds",
                        self.name,
                        len(delivery),
                        delay,
                    )
                    if not self.stopping.wait(delay):
                        delay = min(delay * 2, 60)
                        break
                    logger.warning(
                        "%s dropped %d readings on shutdown", self.name, len(delivery)
                    )
                self.discard(len(delivery))
                delay = 1

    def stop(self) -> None:
        with self.ready:
            self.stopping.set()
            self.ready.notify()
        self.thread.join()
