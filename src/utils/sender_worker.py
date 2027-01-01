import logging
from queue import Empty, Full, Queue
from threading import TIMEOUT_MAX, Event, Thread
from time import monotonic

from decoders._abc import Reading
from senders._abc import Batch, PermanentDeliveryError, Sender
from translators import ReadingContext, Translator

logger = logging.getLogger(__name__)


def build_payload(
    reading: Reading, context: ReadingContext, translator: Translator | None = None
) -> dict:
    if translator is None:
        return reading.to_json(context.name)
    return translator(reading, context)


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
        self.queue: Queue[
            tuple[dict, Reading, ReadingContext, Translator | None] | None
        ] = Queue(maxsize=1000)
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
        try:
            self.queue.put_nowait((settings, reading, context, translator))
        except Full:
            logger.warning("%s queue full, dropped %s reading", self.name, context.name)

    def deliver(self, batch: Batch, *, bulk: bool) -> None:
        delay = 1
        while True:
            try:
                if bulk:
                    self.sender.send_batch(batch)
                else:
                    self.sender.send_message(*batch[0])
                return
            except PermanentDeliveryError:
                logger.exception("%s rejected %d readings", self.name, len(batch))
                return
            except Exception:
                logger.exception(
                    "%s failed to send %d readings, retrying in %ds",
                    self.name,
                    len(batch),
                    delay,
                )
                if self.stopping.wait(delay):
                    logger.warning(
                        "%s dropped %d readings on shutdown", self.name, len(batch)
                    )
                    return
                delay = min(delay * 2, 60)

    def flush(self, batch: Batch) -> None:
        if self.individual_batch:
            for entry in batch:
                self.deliver([entry], bulk=False)
        else:
            self.deliver(batch, bulk=True)

    def run(self) -> None:
        batch: Batch = []
        deadline = 0.0
        while True:
            timeout = None
            if batch:
                timeout = deadline - monotonic()
                if len(batch) >= self.batch_size or timeout <= 0:
                    self.flush(batch)
                    batch = []
                    continue
            try:
                message = self.queue.get(timeout=timeout)
            except Empty:
                continue
            if message is None:
                if batch:
                    self.flush(batch)
                return

            settings, reading, context, translator = message
            try:
                payload = build_payload(reading, context, translator)
            except Exception:
                logger.exception("%s failed to prepare %s", self.name, context.name)
                continue

            entry = (context.name, settings, payload)
            if self.batch_size:
                if not batch:
                    deadline = monotonic() + self.batch_timeout
                batch.append(entry)
            else:
                self.deliver([entry], bulk=False)

    def stop(self) -> None:
        # The stop signal follows all pending readings in the queue.
        self.stopping.set()
        self.queue.put(None)
        self.thread.join()
