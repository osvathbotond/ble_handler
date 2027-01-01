import logging
from collections.abc import Callable, Hashable
from functools import partial
from uuid import uuid4

from utils.plugin_manager import get_sender
from utils.plugin_manager import submit_message
from utils.plugin_manager import get_decoder
from utils.plugin_manager import get_translator
from decoders._abc import Decoder, Reading
from translators import ReadingContext


logger = logging.getLogger(__name__)


class Device:
    def __init__(self, mac: str, config: dict) -> None:
        self.mac: str = mac
        self.name: str = config["name"]
        if "receiver" in config:
            raise ValueError(f"Device {mac}: replace 'receiver' with 'decoder'")
        if "decoder" not in config:
            raise ValueError(f"Device {mac} requires a 'decoder'")
        self.decoder_name: str = config["decoder"]
        self.decoder: type[Decoder] = get_decoder(self.decoder_name)
        self._dedup_key: Callable[[Reading], Hashable | None] | None = getattr(
            self.decoder, "dedup_key", None
        )
        self._last_key: Hashable | None = None
        self.sender_configs: dict = config["senders"]

        self.senders: list[Callable[[Reading, ReadingContext], None]] = []
        for sender, settings in self.sender_configs.items():
            get_sender(sender)
            options = settings.copy()
            translator = None
            if "translator" in options:
                translator_name = options.pop("translator")
                translator = get_translator(translator_name, self.decoder_name)
            self.senders.append(
                partial(submit_message, sender, options, translator=translator)
            )

    def dispatch(self, reading: Reading) -> None:
        if self._dedup_key is not None:
            key = self._dedup_key(reading)
            if key is not None and key == self._last_key:
                logger.debug("Skipping duplicate from %s (key %r)", self.mac, key)
                return
            self._last_key = key

        context = ReadingContext(mac=self.mac, name=self.name, measurement_id=str(uuid4()))
        for sender in self.senders:
            sender(reading, context)
