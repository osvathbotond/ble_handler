import logging
from dataclasses import dataclass
from queue import Full, Queue
from threading import Thread

from decoders._abc import Reading
from senders._abc import Sender
from translators import ReadingContext, Translator


logger = logging.getLogger(__name__)


@dataclass
class TranslatedReading:
    payload: dict

    def to_json(self, name: str) -> dict:
        return self.payload


class SenderWorker:
    def __init__(self, name: str, sender: Sender):
        self.name = name
        self.sender = sender
        self.queue: Queue[
            tuple[dict, Reading, ReadingContext, Translator | None] | None
        ] = Queue(maxsize=100)
        self.thread = Thread(target=self.run, name=f"sender-{name}")

    def start(self) -> None:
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

    def run(self) -> None:
        while True:
            message = self.queue.get()
            if message is None:
                return

            settings, reading, context, translator = message
            try:
                payload: Reading = reading
                if translator is not None:
                    payload = TranslatedReading(translator(reading, context))
                self.sender.send_message(context.name, settings, payload)
            except Exception:
                logger.exception("%s failed to send %s reading", self.name, context.name)

    def stop(self) -> None:
        # The stop signal follows all pending readings in the queue.
        self.queue.put(None)
        self.thread.join()
