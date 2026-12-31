import logging
from functools import partial
from typing import Callable

from utils.plugin_manager import get_sender
from utils.plugin_manager import submit_message
from utils.plugin_manager import get_receiver
from receivers._abc import Receiver


logger = logging.getLogger(__name__)


class Device:
    def __init__(self, mac: str, config: dict) -> None:
        self.mac: str = mac
        self.receiver: type[Receiver] = get_receiver(config["receiver"])
        self.receiver_name: str = config["receiver"]
        self._last_counter: int | None = None
        self.sender_configs: dict = config["senders"]

        self.senders: list[Callable[[Receiver], None]] = []
        for sender, settings in self.sender_configs.items():
            get_sender(sender)
            self.senders.append(partial(submit_message, sender, config["name"], settings))

    def dispatch(self, reading: Receiver) -> None:
        counter = getattr(reading, "counter", None)
        if counter is not None and counter == self._last_counter:
            logger.debug("Skipping duplicate from %s (counter %d)", self.mac, counter)
            return

        self._last_counter = counter
        for sender in self.senders:
            sender(reading)
