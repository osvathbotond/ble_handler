import logging
from queue import Full, Queue
from threading import Thread

from receivers._abc import Receiver
from senders._abc import Sender


logger = logging.getLogger(__name__)


class SenderWorker:
    def __init__(self, name: str, sender: Sender):
        self.name = name
        self.sender = sender
        self.queue: Queue[tuple[str, dict, Receiver] | None] = Queue(maxsize=100)
        self.thread = Thread(target=self.run, name=f"sender-{name}")

    def start(self) -> None:
        self.thread.start()

    def submit(self, name: str, settings: dict, reading: Receiver) -> None:
        try:
            self.queue.put_nowait((name, settings, reading))
        except Full:
            logger.warning("%s queue full, dropped reading from %s", self.name, name)

    def run(self) -> None:
        while True:
            message = self.queue.get()
            if message is None:
                return

            try:
                self.sender.send_message(*message)
            except Exception:
                logger.exception("%s failed to send reading from %s", self.name, message[0])

    def stop(self) -> None:
        # The stop signal follows all pending readings in the queue.
        self.queue.put(None)
        self.thread.join()
