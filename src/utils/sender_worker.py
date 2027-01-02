import json
import logging
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import islice
from threading import TIMEOUT_MAX, Condition, Event, Thread
from time import monotonic

from decoders._abc import Reading
from senders._abc import PermanentDeliveryError, Sender
from translators import ReadingContext, Translator
from utils.queue_snapshot import QueueSnapshot

logger = logging.getLogger(__name__)
DEFAULT_QUEUE_LIMIT = 1000
SAVE_RETRY_SECONDS = 5
SHUTDOWN_DELIVERY_SECONDS = 8


def build_payload(
    reading: Reading, context: ReadingContext, translator: Translator | None = None
) -> dict:
    if translator is None:
        return reading.to_json(context.name)
    return translator(reading, context)


@dataclass
class PendingReading:
    name: str
    settings: dict
    payload: dict
    queued_at: float
    kind: str = "reading"

    def to_record(self) -> dict:
        record = {"name": self.name, "settings": self.settings, "payload": self.payload}
        if self.kind == "alert":
            record["kind"] = self.kind
        return record


class SenderWorker:
    def __init__(
        self,
        name: str,
        sender: Sender,
        batch: dict | None = None,
        snapshot: dict | None = None,
        queue_limit: int = DEFAULT_QUEUE_LIMIT,
    ) -> None:
        self.name = name
        self.sender = sender
        if type(queue_limit) is not int or queue_limit < 1:
            raise ValueError(f"{name} queue_limit must be a positive integer")
        self.queue_limit = queue_limit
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
        self.snapshot = (
            QueueSnapshot(name, snapshot, self.queue_limit)
            if snapshot is not None
            else None
        )
        self.next_threshold = self.snapshot.threshold if self.snapshot else 0
        self.has_snapshot = False
        self.save_retry_at = 0.0
        self.restored_count = 0
        self.clear_pending = False
        self.shutdown_deadline: float | None = None
        self.shutdown_error: Exception | None = None
        self.queue: deque[PendingReading] = deque()
        self.ready = Condition()
        self.stopping = Event()
        self.individual_batch = (
            getattr(type(sender), "send_batch", None) is Sender.send_batch
        )
        self.bulk = bool(self.batch_size and not self.individual_batch)
        self.thread = Thread(target=self.run, name=f"sender-{name}")

    def start(self) -> None:
        if self.snapshot:
            records = self.snapshot.load()
            if records:
                with self.ready:
                    if self.queue:
                        raise RuntimeError(
                            "Restore the snapshot before submitting readings"
                        )
                    now = monotonic()
                    self.queue.extend(
                        PendingReading(**record, queued_at=now) for record in records
                    )
                    self.has_snapshot = True
                    self.restored_count = len(records)
                    self.next_threshold = (
                        len(records) // self.snapshot.threshold + 1
                    ) * self.snapshot.threshold
                logger.info("%s restored %d readings", self.name, len(records))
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
        try:
            payload = build_payload(reading, context, translator)
            if not isinstance(payload, dict):
                raise TypeError("Expected a dictionary payload")
        except Exception:
            logger.exception("%s failed to prepare %s", self.name, context.name)
            return
        self.enqueue(context.name, settings, payload)

    def enqueue(
        self, name: str, settings: dict, payload: dict, *, kind: str = "reading"
    ) -> bool:
        pending = PendingReading(name, settings, payload, monotonic(), kind)
        try:
            record = pending.to_record()
            if json.loads(json.dumps(record, allow_nan=False)) != record:
                raise ValueError("Reading changes during JSON round trip")
        except Exception:
            logger.exception("%s failed to prepare %s", self.name, name)
            return False

        with self.ready:
            if self.stopping.is_set():
                logger.warning("%s stopped, dropped %s reading", self.name, name)
                return False
            if len(self.queue) >= self.queue_limit:
                logger.warning("%s queue full, dropped %s reading", self.name, name)
                return False
            self.queue.append(pending)
            self.ready.notify()
            return True

    def checkpoint(self, records: list[dict], *, final: bool = False) -> None:
        if self.snapshot is None:
            return
        try:
            if records:
                self.snapshot.save(records)
                self.has_snapshot = True
                self.next_threshold = (
                    len(records) // self.snapshot.threshold + 1
                ) * self.snapshot.threshold
            else:
                self.snapshot.clear()
                self.has_snapshot = False
                self.clear_pending = False
                self.next_threshold = self.snapshot.threshold
            self.save_retry_at = 0.0
        except (OSError, ValueError, RecursionError) as exc:
            self.save_retry_at = monotonic() + SAVE_RETRY_SECONDS
            logger.error(
                "%s failed to update snapshot %s: %s",
                self.name,
                self.snapshot.path,
                exc,
            )
            if final:
                self.shutdown_error = exc

    def wait_for_work(self, retry_at: float | None = None) -> bool:
        """Wake for checkpoint work without moving the delivery deadline."""
        while True:
            with self.ready:
                if self.stopping.is_set():
                    return False
                now = monotonic()
                size = len(self.queue)
                due = self.snapshot and (
                    size >= self.next_threshold
                    or self.clear_pending
                    or self.save_retry_at
                )
                if due and now >= self.save_retry_at:
                    records = (
                        []
                        if self.clear_pending
                        else [item.to_record() for item in self.queue]
                    )
                else:
                    timeout = None
                    if retry_at is not None:
                        timeout = retry_at - now
                    elif size:
                        if (
                            self.restored_count
                            or size >= (self.batch_size or 1)
                            or any(item.kind == "alert" for item in self.queue)
                        ):
                            return True
                        timeout = self.queue[0].queued_at + self.batch_timeout - now
                    if timeout is not None and timeout <= 0:
                        return True
                    if due:
                        until_save = self.save_retry_at - now
                        timeout = (
                            until_save if timeout is None else min(timeout, until_save)
                        )
                    self.ready.wait(timeout)
                    continue
            self.checkpoint(records)

    def wait_for_retry(self, delay: int) -> bool:
        return self.wait_for_work(monotonic() + delay)

    def discard(self, count: int) -> None:
        with self.ready:
            for _ in range(count):
                self.queue.popleft()
            self.restored_count = max(0, self.restored_count - count)
            if not self.queue and self.snapshot:
                self.clear_pending = self.has_snapshot or bool(self.save_retry_at)
                self.next_threshold = self.snapshot.threshold

    def deliveries(self, *, final: bool = False) -> Iterator[list[PendingReading]]:
        limit = self.batch_size or 1
        with self.ready:
            pending = list(self.queue) if final else list(islice(self.queue, limit))
        batch: list[PendingReading] = []
        for item in pending:
            if item.kind == "alert" or not self.bulk:
                if batch:
                    yield batch
                    batch = []
                yield [item]
                continue
            batch.append(item)
            if len(batch) == limit:
                yield batch
                batch = []
        if batch:
            yield batch

    def deliver(self, batch: list[PendingReading], *, retry_delay: int | None) -> bool:
        first = batch[0]
        try:
            if first.kind == "alert":
                self.sender.send_alert(first.name, first.payload)
            elif self.bulk:
                self.sender.send_batch(
                    [(item.name, item.settings, item.payload) for item in batch]
                )
            else:
                self.sender.send_message(first.name, first.settings, first.payload)
        except PermanentDeliveryError:
            logger.exception("%s rejected %d readings", self.name, len(batch))
        except Exception:
            if retry_delay is None:
                logger.exception(
                    "%s final delivery failed for %d readings", self.name, len(batch)
                )
            else:
                logger.exception(
                    "%s failed to send %d readings, retrying in %ds",
                    self.name,
                    len(batch),
                    retry_delay,
                )
            return False
        self.discard(len(batch))
        return True

    def run(self) -> None:
        delay = 1
        retrying = False
        while not self.stopping.is_set():
            if not retrying and not self.wait_for_work():
                break
            for batch in self.deliveries():
                if self.stopping.is_set():
                    break
                if self.deliver(batch, retry_delay=delay):
                    delay = 1
                    retrying = False
                    continue
                retrying = self.wait_for_retry(delay)
                if retrying:
                    delay = min(delay * 2, 60)
                elif not self.snapshot:
                    self.discard(len(batch))
                break
        self.finish()

    def finish(self) -> None:
        for batch in self.deliveries(final=True):
            if (
                self.shutdown_deadline is not None
                and monotonic() >= self.shutdown_deadline
            ):
                break
            if not self.deliver(batch, retry_delay=None):
                if self.snapshot:
                    break
                self.discard(len(batch))
        if self.snapshot and (self.queue or self.has_snapshot or self.save_retry_at):
            self.checkpoint([item.to_record() for item in self.queue], final=True)
        elif self.queue:
            logger.warning(
                "%s dropped %d readings on shutdown", self.name, len(self.queue)
            )

    def request_stop(self, deadline: float) -> None:
        with self.ready:
            self.shutdown_deadline = deadline
            self.sender.set_shutdown_deadline(deadline)
            self.stopping.set()
            self.ready.notify()

    def join(self) -> None:
        self.thread.join()
        if self.shutdown_error:
            raise OSError(
                f"{self.name} failed to persist queue on shutdown"
            ) from self.shutdown_error

    def stop(self) -> None:
        self.request_stop(monotonic() + SHUTDOWN_DELIVERY_SECONDS)
        self.join()
